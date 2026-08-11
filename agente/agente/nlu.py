"""De texto transcrito a intención ejecutable.

Estrategia en tres pasos, del más barato al más caro:

1. Regex sobre los `patrones` del config — instantáneo y determinista.
2. Fuzzy contra las `frases` de cada intent — tolera "abre la pestana nueva".
3. LLM en Groq con JSON forzado y lista blanca de acciones — solo si lo anterior
   no dio nada.

El orden importa: si el LLM entrara siempre, cada "sube el volumen" costaría una
llamada de red y podría alucinar una acción distinta.
"""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass, field
from typing import Any

import requests

from .config import Config, cortar_wake, normalizar, normalizar_mapa

URL_CHAT = "https://api.groq.com/openai/v1/chat/completions"


@dataclass
class Intencion:
    accion: str
    params: dict[str, Any] = field(default_factory=dict)
    origen: str = "regex"      # regex | fuzzy | llm | ninguno
    confianza: float = 1.0
    texto: str = ""

    def __str__(self) -> str:
        p = ", ".join(f"{k}={v!r}" for k, v in self.params.items())
        return f"{self.accion}({p}) [{self.origen} {self.confianza:.2f}]"


class NLU:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.intents = cfg.get("intents", [])
        self.permitidas = set(cfg.get("acciones_permitidas", []))
        self.umbral = cfg.comportamiento.get("umbral_fuzzy", 0.72)
        self.usar_llm = cfg.comportamiento.get("usar_llm_si_no_hay_match", True)

        # Compilar una vez: esto corre en el camino crítico de cada comando.
        self._compilados: list[tuple[dict, list[re.Pattern]]] = []
        for it in self.intents:
            pats = [re.compile(p) for p in it.get("patrones", [])]
            self._compilados.append((it, pats))

    def interpretar(self, texto_crudo: str) -> Intencion:
        # Se normaliza guardando de dónde vino cada carácter. Los patrones
        # necesitan el texto plano, pero el parámetro que se acaba pegando en
        # Claude o en WhatsApp tiene que salir del original: si no, "mañana" se
        # manda como "manana" y los signos de pregunta desaparecen.
        norm, mapa = normalizar_mapa(texto_crudo)
        _hay, corte = cortar_wake(norm, self.cfg.get("wake_palabras", []))
        texto = norm[corte:]
        if not texto:
            return Intencion("nada", origen="ninguno", confianza=0.0, texto=texto_crudo)

        def original(desde: int, hasta: int) -> str:
            """Trozo del texto de entrada que corresponde a norm[desde:hasta]."""
            a, b = corte + desde, corte + hasta
            if not (0 <= a < b <= len(mapa)):
                return ""
            # Si el grupo llega hasta el final, se toma todo el resto del
            # original: así no se pierde el signo de cierre de "¿te parece?",
            # que en el normalizado no existe.
            if hasta >= len(texto):
                return texto_crudo[mapa[a] :].strip()
            return texto_crudo[mapa[a] : mapa[b - 1] + 1].strip()

        for it, pats in self._compilados:
            for pat in pats:
                m = pat.search(texto)
                if not m:
                    continue
                params = dict(it.get("params", {}))
                for k, v in m.groupdict().items():
                    if not v:
                        continue
                    params[k] = original(*m.span(k)) or v.strip()
                return Intencion(it["accion"], params, "regex", 1.0, texto)

        mejor, puntaje = self._fuzzy(texto)
        if mejor and puntaje >= self.umbral:
            return Intencion(
                mejor["accion"], dict(mejor.get("params", {})), "fuzzy", puntaje, texto
            )

        if self.usar_llm:
            # Al LLM se le manda el texto original: entiende bastante mejor con
            # tildes y puntuación que con todo aplastado.
            intencion = self._llm(original(0, len(texto)) or texto)
            if intencion:
                return intencion

        return Intencion("desconocido", {"texto": texto}, "ninguno", 0.0, texto)

    def _fuzzy(self, texto: str) -> tuple[dict | None, float]:
        mejor, puntaje = None, 0.0
        for it in self.intents:
            for frase in it.get("frases", []):
                r = difflib.SequenceMatcher(None, texto, normalizar(frase)).ratio()
                if r > puntaje:
                    mejor, puntaje = it, r
        return mejor, puntaje

    # --- LLM ---------------------------------------------------------------

    def _catalogo(self) -> str:
        apps = ", ".join(self.cfg.get("apps", {}).keys())
        sitios = ", ".join(self.cfg.get("sitios", {}).keys())
        contactos = ", ".join(self.cfg.get("contactos", {}).keys())
        return (
            f"Apps disponibles: {apps}\n"
            f"Sitios disponibles: {sitios}\n"
            f"Contactos disponibles: {contactos}\n"
        )

    def _prompt_sistema(self) -> str:
        return (
            "Convierte una orden hablada en español a UNA acción en JSON.\n"
            "Responde SOLO con JSON, sin explicaciones.\n\n"
            'Formato: {"accion": "<nombre>", "params": {...}}\n\n'
            "Acciones y sus params:\n"
            '- abrir_app: {"app": "<nombre de la lista de apps>"}\n'
            '- abrir_sitio: {"sitio": "<nombre de la lista de sitios>", "navegador": "<opcional>"}\n'
            '- buscar_web: {"consulta": "<texto>"}\n'
            '- preguntar_claude: {"texto": "<la pregunta>"}\n'
            '- whatsapp_mensaje: {"contacto": "<nombre de la lista>", "mensaje": "<texto>"}\n'
            '- escribir_texto: {"texto": "<texto a tipear>"}\n'
            '- teclas: {"combo": "ctrl+t"}\n'
            '- scroll: {"direccion": "arriba|abajo", "cantidad": <vueltas de rueda, opcional>}\n'
            '- multimedia: {"tecla": "subir_volumen|bajar_volumen|silenciar|play_pausa|siguiente|anterior"}\n'
            '- nada: {}\n\n'
            + self._catalogo()
            + "\nSi la orden no calza con ninguna acción o no la entiendes, "
            'responde {"accion": "nada", "params": {}}. '
            "Nunca inventes nombres de apps, sitios ni contactos que no estén en las listas."
        )

    def _llm(self, texto: str) -> Intencion | None:
        if not self.cfg.api_key:
            return None
        try:
            resp = requests.post(
                URL_CHAT,
                headers={
                    "Authorization": f"Bearer {self.cfg.api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.cfg.groq.get("modelo_llm"),
                    "temperature": 0,
                    "max_tokens": 300,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": self._prompt_sistema()},
                        {"role": "user", "content": texto},
                    ],
                },
                timeout=20,
            )
            if resp.status_code != 200:
                print(f"  [llm] {resp.status_code}: {resp.text[:200]}")
                return None
            contenido = resp.json()["choices"][0]["message"]["content"]
            datos = json.loads(contenido)
        except (requests.RequestException, ValueError, KeyError) as e:
            print(f"  [llm] falló: {e}")
            return None

        accion = datos.get("accion")
        # Lista blanca: el modelo no ejecuta nada, solo propone. Lo que no esté
        # autorizado explícitamente se descarta.
        if accion not in self.permitidas:
            print(f"  [llm] acción no permitida: {accion!r}, la descarto")
            return None

        params = datos.get("params") or {}
        if not isinstance(params, dict):
            return None
        return Intencion(accion, params, "llm", 0.8, texto)
