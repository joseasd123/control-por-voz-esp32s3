"""Envío de teclas al sistema operativo.

Se usa pynput y no pyautogui: pyautogui es ASCII-only en la práctica y falla en
ventanas elevadas. Para texto arbitrario ni siquiera se tipea — se pega desde el
portapapeles, que es instantáneo y a prueba de distribución de teclado (mandar
"ñ" o "@" como scancodes depende del layout del PC y sale mal).
"""

from __future__ import annotations

import time

from pynput.keyboard import Controller, Key

_teclado = Controller()

MODIFICADORES = {
    "ctrl": Key.ctrl,
    "control": Key.ctrl,
    "shift": Key.shift,
    "alt": Key.alt,
    "altgr": Key.alt_gr,
    "win": Key.cmd,
    "cmd": Key.cmd,
    "super": Key.cmd,
}

ESPECIALES = {
    "enter": Key.enter,
    "intro": Key.enter,
    "tab": Key.tab,
    "esc": Key.esc,
    "escape": Key.esc,
    "espacio": Key.space,
    "space": Key.space,
    "backspace": Key.backspace,
    "supr": Key.delete,
    "delete": Key.delete,
    "arriba": Key.up,
    "abajo": Key.down,
    "izquierda": Key.left,
    "derecha": Key.right,
    "inicio": Key.home,
    "fin": Key.end,
    "pagearriba": Key.page_up,
    "pageabajo": Key.page_down,
    **{f"f{i}": getattr(Key, f"f{i}") for i in range(1, 13)},
}

MULTIMEDIA = {
    "subir_volumen": Key.media_volume_up,
    "bajar_volumen": Key.media_volume_down,
    "silenciar": Key.media_volume_mute,
    "play_pausa": Key.media_play_pause,
    "siguiente": Key.media_next,
    "anterior": Key.media_previous,
}

# Códigos del consumer page HID, para cuando la tecla la manda el ESP en vez del
# PC (sirve incluso con el agente cerrado).
MULTIMEDIA_HID = {
    "subir_volumen": 0x00E9,
    "bajar_volumen": 0x00EA,
    "silenciar": 0x00E2,
    "play_pausa": 0x00CD,
    "siguiente": 0x00B5,
    "anterior": 0x00B6,
}


# --- Tablas HID -------------------------------------------------------------
# Para cuando el combo lo manda el ESP como teclado USB real. Son los usage IDs
# del Keyboard/Keypad page (HUT 1.12 §10), que es lo que espera el descriptor.
#
# Ojo: HID manda POSICIÓN de tecla, no carácter. Para atajos da igual (Ctrl+V es
# la misma posición en todos los layouts) pero para texto no, por eso el texto
# sigue yendo por portapapeles.

HID_MOD = {
    "ctrl": 0x01, "control": 0x01,
    "shift": 0x02,
    "alt": 0x04,
    "win": 0x08, "cmd": 0x08, "super": 0x08,
    "altgr": 0x40,
}

HID_TECLAS = {
    **{chr(c): 0x04 + c - ord("a") for c in range(ord("a"), ord("z") + 1)},
    **{str(d): 0x1E + d - 1 for d in range(1, 10)},
    "0": 0x27,
    "enter": 0x28, "intro": 0x28,
    "esc": 0x29, "escape": 0x29,
    "backspace": 0x2A,
    "tab": 0x2B,
    "espacio": 0x2C, "space": 0x2C,
    "supr": 0x4C, "delete": 0x4C,
    "inicio": 0x4A, "fin": 0x4D,
    "pagearriba": 0x4B, "pageabajo": 0x4E,
    "derecha": 0x4F, "izquierda": 0x50, "abajo": 0x51, "arriba": 0x52,
    **{f"f{i}": 0x3A + i - 1 for i in range(1, 13)},
}


def combo_a_hid(combo: str) -> tuple[int, list[int]]:
    """'ctrl+shift+s' -> (bitmask de modificadores, [keycodes])."""
    partes = [p.strip().lower() for p in combo.split("+") if p.strip()]
    if not partes:
        raise ValueError("combo vacío")

    mod = 0
    for p in partes[:-1]:
        if p not in HID_MOD:
            raise ValueError(f"modificador desconocido en {combo!r}: {p!r}")
        mod |= HID_MOD[p]

    tecla = HID_TECLAS.get(partes[-1])
    if tecla is None:
        raise ValueError(f"tecla sin código HID: {partes[-1]!r}")
    return mod, [tecla]


def _resolver(nombre: str):
    n = nombre.strip().lower()
    if n in ESPECIALES:
        return ESPECIALES[n]
    if len(n) == 1:
        return n
    raise ValueError(f"tecla desconocida: {nombre!r}")


def enviar_combo(combo: str) -> None:
    """Ejecuta algo como 'ctrl+shift+s' o 'win+d'."""
    partes = [p for p in combo.split("+") if p.strip()]
    if not partes:
        return

    mods = [MODIFICADORES[p.lower()] for p in partes[:-1] if p.lower() in MODIFICADORES]
    desconocidos = [p for p in partes[:-1] if p.lower() not in MODIFICADORES]
    if desconocidos:
        raise ValueError(f"modificador desconocido en {combo!r}: {desconocidos}")

    tecla = _resolver(partes[-1])

    for m in mods:
        _teclado.press(m)
    try:
        _teclado.press(tecla)
        _teclado.release(tecla)
    finally:
        # En orden inverso, y en un finally: si algo falla acá y queda un
        # modificador apretado, el PC se vuelve inusable hasta reiniciar.
        for m in reversed(mods):
            _teclado.release(m)


def enviar_multimedia(nombre: str, repetir: int = 1) -> None:
    tecla = MULTIMEDIA.get(nombre)
    if tecla is None:
        raise ValueError(f"tecla multimedia desconocida: {nombre!r}")
    for _ in range(max(1, int(repetir))):
        _teclado.press(tecla)
        _teclado.release(tecla)
        time.sleep(0.03)


def pegar() -> None:
    enviar_combo("ctrl+v")


def enter() -> None:
    _teclado.press(Key.enter)
    _teclado.release(Key.enter)
