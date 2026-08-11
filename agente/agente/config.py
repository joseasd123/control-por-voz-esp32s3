"""Carga de configuración y utilidades de texto compartidas."""

from __future__ import annotations

import difflib
import os
import re
import unicodedata
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent


class Config:
    def __init__(self, ruta: Path | None = None) -> None:
        load_dotenv(RAIZ / ".env")
        self.ruta = ruta or (RAIZ / "config.yaml")
        with open(self.ruta, encoding="utf-8") as f:
            self.datos: dict[str, Any] = yaml.safe_load(f)

        self.api_key = os.environ.get("GROQ_API_KEY", "").strip()

    def __getitem__(self, clave: str) -> Any:
        return self.datos[clave]

    def get(self, clave: str, defecto: Any = None) -> Any:
        return self.datos.get(clave, defecto)

    @property
    def groq(self) -> dict:
        return self.datos["groq"]

    @property
    def comportamiento(self) -> dict:
        return self.datos.get("comportamiento", {})

    def _resolver(self, seccion: str, nombre: str) -> tuple[str, dict] | None:
        """Busca una entrada por su clave o por cualquiera de sus alias."""
        n = normalizar(nombre)
        if not n:
            return None
        tabla = self.datos.get(seccion, {}) or {}

        # Exacto primero: no tiene falsos positivos.
        for clave, cfg in tabla.items():
            candidatos = [clave] + list(cfg.get("alias", []))
            if any(n == normalizar(c) for c in candidatos):
                return clave, cfg

        # Parcial, en ambas direcciones: "abre el spotify ese" -> spotify, y
        # también "navegador" -> alias "el navegador" (los patrones se comen el
        # artículo, así que el alias puede quedar más largo que lo que se dijo).
        # El mínimo de 4 caracteres evita que "la" o "el" enganchen cualquier cosa.
        for clave, cfg in tabla.items():
            for c in [clave] + list(cfg.get("alias", [])):
                cn = normalizar(c)
                corto, largo = (cn, n) if len(cn) <= len(n) else (n, cn)
                if len(corto) >= 4 and corto in largo:
                    return clave, cfg

        # Por parecido, último recurso. Whisper deforma los nombres propios más
        # que ninguna otra palabra ("firingfox", "crhome", "wasap"): sin esto, un
        # comando bien entendido falla por una letra.
        if len(n) < 4:
            return None
        puntajes = []
        for clave, cfg in tabla.items():
            r = max(
                difflib.SequenceMatcher(None, n, normalizar(c)).ratio()
                for c in [clave] + list(cfg.get("alias", []))
            )
            puntajes.append((r, clave, cfg))
        puntajes.sort(key=lambda x: x[0], reverse=True)

        mejor = puntajes[0]
        if mejor[0] < UMBRAL_NOMBRE:
            return None
        # Si dos entradas se parecen casi igual, no hay match: adivinar entre dos
        # es peor que decir "no conozco eso" y que lo repita.
        if len(puntajes) > 1 and mejor[0] - puntajes[1][0] < MARGEN_NOMBRE:
            return None
        return mejor[1], mejor[2]

    def resolver_app(self, nombre: str) -> tuple[str, dict] | None:
        return self._resolver("apps", nombre)

    def resolver_sitio(self, nombre: str) -> tuple[str, dict] | None:
        return self._resolver("sitios", nombre)

    def resolver_contacto(self, nombre: str) -> str | None:
        n = normalizar(nombre)
        for clave, valor in self.datos.get("contactos", {}).items():
            if normalizar(clave) == n:
                return valor
        return None


_SIGNOS = re.compile(r"[^\w\s]", re.UNICODE)
_ESPACIOS = re.compile(r"\s+")


def normalizar(texto: str) -> str:
    """Minúsculas, sin tildes, sin signos, espacios colapsados.

    Todo el matching de intents trabaja sobre esta forma: así "¿Abre Fírefox?" y
    "abre firefox" son la misma cosa.
    """
    t = unicodedata.normalize("NFD", texto.lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    t = _SIGNOS.sub(" ", t)
    return _ESPACIOS.sub(" ", t).strip()


def normalizar_mapa(texto: str) -> tuple[str, list[int]]:
    """Igual que normalizar(), pero además dice de dónde salió cada carácter.

    `mapa[i]` es la posición en el texto ORIGINAL del carácter `i` del
    normalizado. Sirve para recortar el parámetro sobre el texto de verdad: los
    patrones tienen que trabajar sin tildes ni signos, pero lo que se pega en
    WhatsApp o en Claude debe conservar "mañana" y no "manana".
    """
    salida: list[str] = []
    mapa: list[int] = []
    espacio_pendiente = False

    for i, ch in enumerate(texto):
        d = unicodedata.normalize("NFD", ch.lower())
        d = "".join(c for c in d if unicodedata.category(c) != "Mn")
        if not d:
            continue  # era solo una tilde suelta
        for c in d:
            if _SIGNOS.match(c) or c.isspace():
                # Los espacios se colapsan: se anota uno solo, y recién cuando
                # llega algo que no lo es.
                espacio_pendiente = bool(salida)
                continue
            if espacio_pendiente:
                salida.append(" ")
                mapa.append(i)
                espacio_pendiente = False
            salida.append(c)
            mapa.append(i)

    return "".join(salida), mapa


# Dos umbrales, porque son dos trabajos distintos.
#
# Recortar la wake word del principio es barato de equivocar: si se pasa, se come
# una palabra de más; si se queda corto, el NLU igual suele entender. 0.6 va bien.
#
# Decidir si te estaban hablando A TI es otra cosa: ahí un falso positivo abre
# programas solo mientras conversas. Medido sobre frases reales con "oye grok",
# los aciertos dan 0.88-1.00 y las frases sueltas no pasan de 0.74 ("oye,
# grábalo") — 0.80 queda justo en medio: 9/9 aciertos, 0/28 falsos positivos.
UMBRAL_WAKE = 0.6
UMBRAL_WAKE_GATE = 0.80

# Parecido mínimo para dar por buena una app o un sitio mal transcrito, y cuánto
# tiene que ganarle al segundo candidato para que no sea una adivinanza.
UMBRAL_NOMBRE = 0.70
MARGEN_NOMBRE = 0.08


def es_palabra_libre(texto: str, palabras: list[str]) -> bool:
    """¿La captura entera es una de las palabras que no necesitan wake word?

    La regla es que el texto COMPLETO sea la palabra, no que la contenga. Con
    "contiene" disparan "ya bajo", "baja la temperatura" y "el precio bajó"; con
    "es igual a", ninguna — decir una sola palabra suelta no es algo que pase
    conversando.

    El match es exacto a propósito, aunque el resto del archivo use parecido.
    Medido sobre la transcripción ya normalizada: los aciertos dan 1.00 (la
    normalización ya se come "¡Baja!", "Sube," y las mayúsculas) y las
    confusiones acústicas plausibles de Whisper sobre media palabra —"supe",
    "sabe", "bajo", "caja", "paja"— se quedan todas en 0.75. Un umbral difuso
    funcionaría, pero no compra nada y deja un margen de 0.25 donde hoy hay uno
    perfecto.

    Por eso mismo esta lista es solo para acciones REVERSIBLES: si se equivoca,
    la palabra contraria deshace el daño.
    """
    n = normalizar(texto)
    return bool(n) and any(n == normalizar(p) for p in palabras)


def quitar_wake(texto: str, wake_palabras: list[str]) -> str:
    return separar_wake(texto, wake_palabras)[1]


def separar_wake(
    texto: str, wake_palabras: list[str], umbral: float = UMBRAL_WAKE
) -> tuple[bool, str]:
    """Saca la wake word del principio, tolerando que venga mal transcrita.

    El ESP manda también el pre-roll, así que la wake word viene incluida en la
    transcripción. Y Whisper casi nunca la escribe igual dos veces: "oye esp"
    sale como "Oye, Sb", "Oye ESP", "Oyes P"... Un match exacto falla la mitad
    de las veces, por eso además se compara por parecido.

    Devuelve (la encontró, texto sin ella). El primer valor es lo que permite
    funcionar sin botón: en manos libres el ESP manda todo lo que suene a voz, y
    lo único que separa un comando de una conversación cualquiera es que empiece
    con la wake word.
    """
    n = normalizar(texto)
    hay, i = cortar_wake(n, wake_palabras, umbral)
    return hay, n[i:]


def cortar_wake(
    n: str, wake_palabras: list[str], umbral: float = UMBRAL_WAKE
) -> tuple[bool, int]:
    """Igual que separar_wake pero sobre texto YA normalizado, y devuelve el
    índice donde empieza el comando en vez del texto recortado.

    Ese índice es lo que permite después recuperar el original con tildes:
    recortar strings sueltos pierde la correspondencia con el texto de entrada.
    """
    if not n:
        return False, 0

    wakes = [normalizar(w) for w in wake_palabras]

    # Primero exacto: es lo más común y no tiene falsos positivos.
    for wn in sorted(wakes, key=len, reverse=True):
        if wn and n.startswith(wn):
            return True, _saltar_separadores(n, len(wn))

    # Después por parecido, mirando solo las primeras 2-3 palabras. Limitarlo al
    # principio evita comerse parte del comando: "escribele a esperanza" no debe
    # perder "a esperanza" por parecerse a "oye esp".
    # k=1 incluido: Whisper suele fundir la wake word en una sola palabra
    # ("OJSB", "OISB"), y sin ese caso el manos libres ignora justo las capturas
    # donde peor la transcribe.
    palabras = n.split()
    mejor_corte, mejor_puntaje = 0, 0.0
    for k in (3, 2, 1):
        if len(palabras) < k:
            continue
        prefijo = " ".join(palabras[:k])
        for wn in wakes:
            r = difflib.SequenceMatcher(None, prefijo, wn).ratio()
            if r > mejor_puntaje:
                mejor_puntaje, mejor_corte = r, k

    if mejor_puntaje >= umbral:
        # Índice del inicio de la palabra `mejor_corte`, contando los espacios
        # simples que ya dejó la normalización.
        i = len(" ".join(palabras[:mejor_corte]))
        return True, _saltar_separadores(n, i)
    return False, 0


def _saltar_separadores(n: str, i: int) -> int:
    while i < len(n) and n[i] == " ":
        i += 1
    return i
