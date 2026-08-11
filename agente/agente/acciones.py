"""Ejecución de intenciones. Acá no hay nada de IA: solo mecánica.

Cada acción devuelve un texto corto describiendo qué hizo, que se muestra en
consola. Si algo falla, lanza excepción y el bucle principal lo marca como error
(LED rojo en el ESP) en vez de fingir que funcionó.
"""

from __future__ import annotations

import re
import subprocess
import time
import urllib.parse
import webbrowser
from typing import Callable

import pyperclip

from . import ventanas
from .config import Config
from .nlu import Intencion
# Import explícito: el método de la acción se llama `teclas`, así que importar el
# módulo con ese nombre se leería como un choque aunque Python lo resuelva bien.
from .teclas import MULTIMEDIA_HID, combo_a_hid, enter, enviar_combo, enviar_multimedia, pegar


class ErrorAccion(Exception):
    pass


# "slash compact" -> "/compact". La barra no sobrevive la normalización (es un
# signo, se convierte en espacio) y aunque sobreviviera, Whisper casi nunca la
# escribe: uno dice el símbolo, no lo dibuja.
#
# La coma opcional es porque Whisper puntúa lo que oye: "Slash, compact." es una
# transcripción perfectamente normal de lo mismo.
_DICTADO_BARRA = re.compile(r"^(?:slash|barra|diagonal)[\s,:.]+(?=\w)", re.IGNORECASE)


def comando_slash(texto: str) -> str:
    """Convierte un comando dictado en uno literal, listo para escribir.

    Además del símbolo hay que deshacer lo que Whisper le agrega por su cuenta:
    la mayúscula de inicio de frase y el punto final. "/Compact." no es un
    comando válido, y ese detalle no se ve hasta que falla.
    """
    m = _DICTADO_BARRA.match(texto)
    if not m:
        return texto
    resto = texto[m.end() :].strip().rstrip(".,;:!?")
    if not resto:
        return texto
    partes = resto.split(None, 1)
    partes[0] = partes[0].lower()
    return "/" + " ".join(partes)


class Ejecutor:
    def __init__(self, cfg: Config, confirmar: Callable[[str], bool], simular: bool = False,
                 enlace=None) -> None:
        self.cfg = cfg
        self.confirmar = confirmar
        self.simular = simular
        # El enlace con el ESP, para mandar teclas como teclado USB de verdad.
        # None cuando la fuente es el micrófono del PC.
        self.enlace = enlace
        esperas = cfg.comportamiento.get("esperas", {})
        self.espera_navegador = esperas.get("navegador_s", 3.0)
        self.espera_ui = esperas.get("ui_s", 1.2)

        # 'esp' manda los atajos por HID. Sirve donde las teclas sintéticas de
        # pynput están bloqueadas: ventanas elevadas (UAC, instaladores) y
        # juegos, que ignoran todo lo que no venga de un teclado físico.
        self.teclado = cfg.comportamiento.get("teclado", "pc")
        claude = cfg.comportamiento.get("claude", {}) or {}
        self.claude_destino = claude.get("destino", "web")
        self.claude_ventana = claude.get("ventana", "Claude")
        self.claude_clic_y = int(claude.get("clic_desde_abajo", 70))
        self.scroll_cantidad = int(cfg.comportamiento.get("scroll_cantidad", 5))

    # --- helpers ------------------------------------------------------------

    def _pegar_texto(self, texto: str) -> None:
        """Pega por portapapeles en vez de tipear.

        Tipear carácter por carácter con HID depende del layout del teclado del
        PC; el portapapeles no. Además es instantáneo con textos largos.
        """
        anterior = ""
        try:
            anterior = pyperclip.paste()
        except Exception:
            pass
        pyperclip.copy(texto)
        time.sleep(0.15)
        pegar()
        time.sleep(0.15)
        if anterior:
            # Devolver el portapapeles como estaba: si el usuario tenía algo
            # copiado, no se lo pisamos en silencio.
            try:
                pyperclip.copy(anterior)
            except Exception:
                pass

    def _abrir_url(self, url: str, navegador: str | None = None) -> None:
        navegador = navegador or self.cfg.comportamiento.get("navegador_por_defecto")
        if navegador:
            app = self.cfg.resolver_app(navegador)
            if app:
                _, appcfg = app
                try:
                    subprocess.Popen(list(appcfg["comando"]) + [url], shell=False)
                    return
                except FileNotFoundError:
                    # El ejecutable no está en el PATH: caemos al navegador por
                    # defecto del sistema en vez de fallar.
                    pass
        webbrowser.open(url)

    # --- acciones -----------------------------------------------------------

    def abrir_app(self, p: dict) -> str:
        nombre = (p.get("app") or "").strip()
        if not nombre:
            raise ErrorAccion("no entendí qué programa abrir")

        # "abre firefox y entra al aula" a veces cae acá si el patrón de sitio no
        # matcheó; si el nombre contiene un sitio conocido, lo tratamos como tal.
        sitio = self.cfg.resolver_sitio(nombre)
        app = self.cfg.resolver_app(nombre)
        if sitio and not app:
            return self.abrir_sitio({"sitio": nombre})

        if not app:
            raise ErrorAccion(
                f"no conozco la app {nombre!r} — agrégala en config.yaml, sección apps"
            )
        clave, appcfg = app
        if self.simular:
            return f"[simulado] abriría {clave}"
        try:
            subprocess.Popen(list(appcfg["comando"]), shell=False)
        except FileNotFoundError as e:
            raise ErrorAccion(
                f"no encontré el ejecutable de {clave!r}: {appcfg['comando'][0]!r}. "
                "Pon la ruta completa en config.yaml"
            ) from e
        return f"abrí {clave}"

    def abrir_sitio(self, p: dict) -> str:
        nombre = (p.get("sitio") or "").strip()
        navegador = p.get("navegador")
        if not nombre:
            raise ErrorAccion("no entendí a qué sitio ir")

        sitio = self.cfg.resolver_sitio(nombre)
        if not sitio:
            # No es un sitio conocido: puede que en realidad sea una app.
            if self.cfg.resolver_app(nombre):
                return self.abrir_app({"app": nombre})
            raise ErrorAccion(
                f"no conozco el sitio {nombre!r} — agrégalo en config.yaml, sección sitios"
            )
        clave, cfg = sitio
        url = cfg["url"]
        if self.simular:
            return f"[simulado] abriría {clave} ({url})"
        self._abrir_url(url, navegador)
        return f"abrí {clave}"

    def buscar_web(self, p: dict) -> str:
        consulta = (p.get("consulta") or "").strip()
        if not consulta:
            raise ErrorAccion("no entendí qué buscar")
        url = "https://www.google.com/search?q=" + urllib.parse.quote_plus(consulta)
        if self.simular:
            return f"[simulado] buscaría {consulta!r}"
        self._abrir_url(url)
        return f"busqué {consulta!r}"

    def buscar_youtube(self, p: dict) -> str:
        consulta = (p.get("consulta") or "").strip()
        if not consulta:
            raise ErrorAccion("no entendí qué buscar en YouTube")
        url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(consulta)
        if self.simular:
            return f"[simulado] buscaría en YouTube {consulta!r}"
        self._abrir_url(url)
        return f"busqué en YouTube {consulta!r}"

    def preguntar_claude(self, p: dict) -> str:
        # Por defecto va a la app de escritorio (Claude Code), que es donde está
        # el contexto del trabajo. La web es una conversación nueva y vacía.
        if self.claude_destino == "code" and not p.get("web"):
            return self.claude_code(p)
        return self.claude_web(p)

    def claude_code(self, p: dict) -> str:
        """Pega el texto en la ventana de Claude Code y lo envía."""
        texto = comando_slash((p.get("texto") or "").strip())
        if not texto:
            raise ErrorAccion("no entendí qué decirle a Claude")
        if self.simular:
            return f"[simulado] le diría a Claude Code: {texto!r}"

        hwnd = ventanas.buscar(self.claude_ventana)
        if hwnd is None:
            raise ErrorAccion(
                f"no encuentro la ventana {self.claude_ventana!r}. Ábrela, o cambia "
                "comportamiento.claude.ventana en config.yaml"
            )
        if not ventanas.enfocar(hwnd):
            # Sin foco confirmado no se pega: el texto acabaría en la ventana
            # que estuviera adelante, y con un Enter detrás.
            raise ErrorAccion("no pude traer la ventana de Claude al frente")

        # Y un clic en el cuadro de texto: la ventana al frente no basta, el
        # campo de escritura de una app web solo toma el cursor con un clic.
        izq, _arr, der, aba = ventanas.rect(hwnd)
        ventanas.clic((izq + der) // 2, aba - self.claude_clic_y)

        time.sleep(self.espera_ui)
        self._pegar_texto(texto)
        time.sleep(0.2)
        enter()

        if texto.startswith("/"):
            # Al escribir "/" se abre el menú de comandos, y ese primer Enter se
            # lo puede llevar la lista para elegir la opción en vez de enviar.
            # El segundo Enter envía. Si el primero ya envió, este cae en un
            # cuadro vacío y no hace nada — así funciona en los dos casos.
            time.sleep(0.4)
            enter()
        return f"le dije a Claude Code: {texto!r}"

    def claude_web(self, p: dict) -> str:
        texto = (p.get("texto") or "").strip()
        if not texto:
            raise ErrorAccion("no entendí qué preguntarle a Claude")
        sitio = self.cfg.resolver_sitio("claude")
        if not sitio:
            raise ErrorAccion("falta el sitio 'claude' en config.yaml")
        if self.simular:
            return f"[simulado] le preguntaría a Claude: {texto!r}"

        self._abrir_url(sitio[1]["url"])
        time.sleep(self.espera_navegador)
        # Claude pone el foco en el cuadro de texto al cargar /new.
        self._pegar_texto(texto)
        time.sleep(0.2)
        enter()
        return f"le pregunté a Claude: {texto!r}"

    def whatsapp_mensaje(self, p: dict) -> str:
        contacto_dicho = (p.get("contacto") or "").strip()
        mensaje = (p.get("mensaje") or "").strip()
        if not contacto_dicho or not mensaje:
            raise ErrorAccion("me falta el contacto o el mensaje")

        contacto = self.cfg.resolver_contacto(contacto_dicho)
        if not contacto:
            raise ErrorAccion(
                f"no tengo a {contacto_dicho!r} en contactos — agrégalo en config.yaml"
            )

        if self.simular:
            return f"[simulado] le mandaría a {contacto}: {mensaje!r}"

        sitio = self.cfg.resolver_sitio("whatsapp")
        self._abrir_url(sitio[1]["url"])
        time.sleep(self.espera_navegador)

        enviar_combo("ctrl+alt+/")   # buscar en WhatsApp Web
        time.sleep(self.espera_ui)
        self._pegar_texto(contacto)
        time.sleep(self.espera_ui)
        enter()                       # abrir el chat
        time.sleep(self.espera_ui)
        self._pegar_texto(mensaje)
        time.sleep(0.3)

        # El mensaje está escrito pero SIN enviar. Un reconocimiento malo mandando
        # cualquier cosa a un contacto no tiene vuelta atrás, así que el Enter
        # final siempre lo autoriza el usuario.
        if self.cfg.comportamiento.get("confirmar_envios", True):
            if not self.confirmar(f"enviar a {contacto}: «{mensaje}»"):
                # Dejar el texto escrito para que lo pueda corregir a mano.
                return f"cancelado — el texto quedó escrito en el chat de {contacto}"

        enter()
        return f"enviado a {contacto}: {mensaje!r}"

    def escribir_texto(self, p: dict) -> str:
        texto = (p.get("texto") or "").strip()
        if not texto:
            raise ErrorAccion("no entendí qué escribir")
        if self.simular:
            return f"[simulado] escribiría {texto!r}"
        self._pegar_texto(texto)
        return f"escribí {texto!r}"

    def scroll(self, p: dict) -> str:
        """Gira la rueda del mouse. 'sube' y 'baja' entran por acá.

        Va por rueda y no por Page Down a propósito: la rueda mueve un trozo y
        deja el contexto a la vista, mientras que Page Down salta una pantalla
        entera y te hace perder el renglón que venías leyendo.
        """
        direccion = (p.get("direccion") or "abajo").strip().lower()
        if direccion not in ("arriba", "abajo"):
            raise ErrorAccion(f"dirección de scroll desconocida: {direccion!r}")
        cantidad = int(p.get("cantidad", self.scroll_cantidad))
        pasos = cantidad if direccion == "arriba" else -cantidad

        if self.simular:
            return f"[simulado] scroll {direccion} x{cantidad}"

        hwnd = ventanas.primer_plano()
        movido = bool(hwnd) and ventanas.apuntar_cursor_a(hwnd)
        ventanas.rueda(pasos)
        return f"scroll {direccion} x{cantidad}" + (" (moví el cursor)" if movido else "")

    def _por_esp(self) -> bool:
        return self.teclado == "esp" and self.enlace is not None

    def teclas(self, p: dict) -> str:
        combo = (p.get("combo") or "").strip()
        if not combo:
            raise ErrorAccion("no entendí qué teclas mandar")
        via = "esp" if self._por_esp() else "pc"
        if self.simular:
            return f"[simulado] mandaría {combo} (por {via})"

        if self._por_esp():
            try:
                mod, keys = combo_a_hid(combo)
            except ValueError as e:
                # Una tecla sin código HID no es motivo para no hacer nada: se
                # manda por el PC, que es peor pero funciona.
                print(f"  [hid] {e}, lo mando por el PC")
                enviar_combo(combo)
                return f"mandé {combo} (por pc)"
            self.enlace.hid_teclas(mod, keys)
        else:
            enviar_combo(combo)
        return f"mandé {combo} (por {via})"

    def multimedia(self, p: dict) -> str:
        tecla = (p.get("tecla") or "").strip()
        repetir = int(p.get("repetir", 1))
        via = "esp" if self._por_esp() else "pc"
        if self.simular:
            return f"[simulado] mandaría {tecla} x{repetir} (por {via})"

        if self._por_esp():
            usage = MULTIMEDIA_HID.get(tecla)
            if usage is None:
                raise ErrorAccion(f"tecla multimedia desconocida: {tecla!r}")
            for _ in range(max(1, repetir)):
                self.enlace.hid_multimedia(usage)
                time.sleep(0.05)
        else:
            enviar_multimedia(tecla, repetir)
        return f"{tecla} x{repetir} (por {via})"

    def nada(self, p: dict) -> str:
        return "ok, nada"

    def desconocido(self, p: dict) -> str:
        raise ErrorAccion(f"no supe qué hacer con: {p.get('texto', '')!r}")

    # --- despacho -----------------------------------------------------------

    def ejecutar(self, intencion: Intencion) -> str:
        metodo = getattr(self, intencion.accion, None)
        if metodo is None or intencion.accion.startswith("_"):
            raise ErrorAccion(f"acción no implementada: {intencion.accion!r}")
        return metodo(intencion.params)
