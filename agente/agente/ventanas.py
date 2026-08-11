"""Enfocar ventanas de Windows por título.

Se hace con ctypes y no con una librería: pygetwindow arrastra pyautogui entero,
y de esto solo necesitamos tres llamadas.
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

_u32 = ctypes.WinDLL("user32", use_last_error=True)

SW_RESTORE = 9
VK_MENU = 0x12          # ALT
KEYEVENTF_KEYUP = 0x0002
_CB = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

# Sin argtypes, ctypes trata los HWND como int de 32 bits y en Windows de 64
# los trunca. Con handles chicos parece funcionar y con otros falla sin decir
# por qué, que es la peor clase de bug.
_u32.GetForegroundWindow.restype = wintypes.HWND
_u32.SetForegroundWindow.argtypes = [wintypes.HWND]
_u32.SetForegroundWindow.restype = wintypes.BOOL
_u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_u32.IsWindowVisible.argtypes = [wintypes.HWND]
_u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_u32.EnumWindows.argtypes = [_CB, wintypes.LPARAM]
_u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]


def listar() -> list[tuple[int, str]]:
    """(hwnd, título) de las ventanas visibles con título."""
    salida: list[tuple[int, str]] = []

    def cb(hwnd, _lparam):
        if _u32.IsWindowVisible(hwnd):
            largo = _u32.GetWindowTextLengthW(hwnd)
            if largo:
                buf = ctypes.create_unicode_buffer(largo + 1)
                _u32.GetWindowTextW(hwnd, buf, largo + 1)
                salida.append((hwnd, buf.value))
        return True

    _u32.EnumWindows(_CB(cb), 0)
    return salida


def buscar(titulo: str) -> int | None:
    """Busca por título. Prioriza la coincidencia exacta sobre la parcial.

    Sin esa prioridad, buscar "Claude" agarra antes una pestaña del navegador
    que se llame "Claude - Mozilla Firefox" que la app de escritorio.
    """
    t = titulo.strip().lower()
    if not t:
        return None
    ventanas = listar()
    for hwnd, nombre in ventanas:
        if nombre.strip().lower() == t:
            return hwnd
    for hwnd, nombre in ventanas:
        if t in nombre.lower():
            return hwnd
    return None


def rect(hwnd: int) -> tuple[int, int, int, int]:
    """(izquierda, arriba, derecha, abajo) en píxeles de pantalla."""
    r = wintypes.RECT()
    _u32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def primer_plano() -> int:
    return _u32.GetForegroundWindow()


def cursor() -> tuple[int, int]:
    p = wintypes.POINT()
    _u32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def apuntar_cursor_a(hwnd: int, margen_arriba: int = 120, margen: int = 8) -> bool:
    """Deja el cursor sobre el CONTENIDO de la ventana. True si lo tuvo que mover.

    Windows manda la rueda del mouse a la ventana que está BAJO EL CURSOR, no a
    la que tiene el foco. Sin esto, hacer scroll con el puntero olvidado sobre la
    barra de tareas no mueve nada y parece que el comando falló.

    Y no basta con "está dentro de la ventana": medido sobre Firefox en
    (0, 0, 780, 824), el cursor en (2, 2) cae dentro del rect pero encima de la
    barra de título, donde la rueda tampoco hace nada. Por eso se descuenta el
    borde y, sobre todo, la franja de arriba — en un navegador son las pestañas
    y la barra de direcciones, que no scrollean.

    Si el cursor ya está sobre el contenido no se toca: puede estar apuntando a
    propósito a un panel concreto de la página.
    """
    from pynput.mouse import Controller

    izq, arr, der, aba = rect(hwnd)
    centro = ((izq + der) // 2, (arr + aba) // 2)

    x1, y1, x2, y2 = izq + margen, arr + margen_arriba, der - margen, aba - margen
    if x2 - x1 < 40 or y2 - y1 < 40:
        # Ventana muy chica para descontarle márgenes: al centro y listo.
        x1, y1, x2, y2 = izq, arr, der, aba

    x, y = cursor()
    if x1 <= x < x2 and y1 <= y < y2:
        return False
    Controller().position = centro
    time.sleep(0.05)
    return True


def rueda(cantidad: int) -> None:
    """Gira la rueda: positivo sube, negativo baja."""
    from pynput.mouse import Controller

    raton = Controller()
    paso = 1 if cantidad > 0 else -1
    for _ in range(abs(cantidad)):
        raton.scroll(0, paso)
        # Sin pausa, las apps que animan el scroll (Firefox, Chrome) se comen
        # varios pasos y el movimiento sale mucho más corto de lo pedido.
        time.sleep(0.02)


def clic(x: int, y: int, restaurar: bool = True) -> None:
    """Clic izquierdo en un punto, devolviendo el cursor a donde estaba.

    Enfocar la ventana no le da el foco al cuadro de texto de adentro: para una
    app web (Electron) la ventana es un lienzo, y el campo de escritura solo
    toma el cursor si le llega un clic. Sin esto, el Ctrl+V se pierde.
    """
    from pynput.mouse import Button, Controller

    raton = Controller()
    antes = raton.position
    raton.position = (x, y)
    time.sleep(0.08)
    raton.click(Button.left)
    time.sleep(0.08)
    if restaurar:
        raton.position = antes


def enfocar(hwnd: int, espera_s: float = 0.6) -> bool:
    """Trae la ventana al frente y confirma que llegó.

    Windows bloquea SetForegroundWindow cuando la llama un proceso que no tiene
    el foco. Probé las alternativas conocidas en este PC:

        SetForegroundWindow solo          no
        BringWindowToTop                  no
        SwitchToThisWindow                no
        AttachThreadInput + SetForeground no
        pulsar ALT + SetForeground        FUNCIONA

    El bloqueo se levanta cuando el proceso "acaba de recibir input del usuario".
    Un ALT que se presiona y suelta al instante cumple esa condición sin efecto
    visible. AttachThreadInput es la receta que sale en todos lados y acá
    simplemente no sirve — por eso queda medido y no supuesto.
    """
    if _u32.GetForegroundWindow() == hwnd:
        return True

    _u32.keybd_event(VK_MENU, 0, 0, 0)
    _u32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
    _u32.ShowWindow(hwnd, SW_RESTORE)
    _u32.SetForegroundWindow(hwnd)

    # Verificar de verdad: si el foco no llegó, pegar el texto lo mandaría a la
    # ventana equivocada, que es bastante peor que no hacer nada.
    limite = time.monotonic() + espera_s
    while time.monotonic() < limite:
        if _u32.GetForegroundWindow() == hwnd:
            return True
        time.sleep(0.03)
    return False
