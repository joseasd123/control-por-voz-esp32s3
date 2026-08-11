"""Confirmación por consola con tiempo límite.

Se usa antes de cualquier acción que salga hacia afuera (mandar un mensaje).
Nunca asume que sí: si se acaba el tiempo, la respuesta es no.
"""

from __future__ import annotations

import sys
import time

try:
    import msvcrt  # Windows
except ImportError:
    msvcrt = None


def _leer_linea_con_timeout(segundos: float) -> str | None:
    """Lee una línea sin bloquear para siempre. None si se acabó el tiempo."""
    if msvcrt is None:
        # Fuera de Windows no vale la pena complicarse: bloquea y ya.
        try:
            return input()
        except EOFError:
            return None

    limite = time.monotonic() + segundos
    buffer = ""
    while time.monotonic() < limite:
        if msvcrt.kbhit():
            ch = msvcrt.getwche()
            if ch in ("\r", "\n"):
                print()
                return buffer
            if ch == "\x08":  # backspace
                buffer = buffer[:-1]
            elif ch == "\x1b":  # esc = cancelar
                print()
                return "n"
            else:
                buffer += ch
        time.sleep(0.03)
    return None


def pedir(descripcion: str, segundos: float = 20.0) -> bool:
    print(f"\n  ⚠  CONFIRMAR: {descripcion}")
    print(f"     Enter o 's' = sí · cualquier otra cosa = no · {segundos:.0f}s para decidir")
    sys.stdout.write("     > ")
    sys.stdout.flush()

    respuesta = _leer_linea_con_timeout(segundos)
    if respuesta is None:
        print("\n     sin respuesta, cancelo")
        return False
    r = respuesta.strip().lower()
    ok = r in ("", "s", "si", "sí", "y", "yes", "dale", "ya")
    print("     " + ("confirmado" if ok else "cancelado"))
    return ok
