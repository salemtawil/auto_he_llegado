"""Recolocar muchos widgets de golpe, sin que se vea pieza a pieza.

En Windows cada widget de Tk es una ventana nativa. La principal pasa de 400, y
moverlas estando a la vista obliga al sistema a repintar tras cada una: medido,
varios segundos por cada cambio de tamaño en un equipo cargado. `sin_repintar`
apaga el repintado de la ventana, deja que todo se coloque y repinta una vez.

Fuera de Windows no hace nada: alli Tk ya agrupa el repintado.
"""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Iterator

import customtkinter as ctk

_WM_SETREDRAW = 0x000B
# RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN | RDW_FRAME
_REPINTAR_TODO = 0x0001 | 0x0004 | 0x0080 | 0x0400

_congeladas: set[int] = set()


def _user32():
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.RedrawWindow.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.HANDLE, wintypes.UINT]
    return user32


@contextlib.contextmanager
def sin_repintar(widget) -> Iterator[None]:
    """Congela el repintado de la ventana que contiene a `widget`.

    Al salir termina la colocacion pendiente y repinta una sola vez, tambien si
    el bloque falla: una ventana congelada no se ve. Anidar es inocuo. Una
    ventana oculta no se toca, porque reactivar el repintado la mostraria.
    """

    user32 = hwnd = None
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            api = _user32()
            manija = api.GetParent(widget.winfo_toplevel().winfo_id())
            if manija and manija not in _congeladas and api.IsWindowVisible(manija):
                user32, hwnd = api, manija
    if hwnd is None:
        yield
        return
    _congeladas.add(hwnd)
    user32.SendMessageW(hwnd, _WM_SETREDRAW, 0, 0)
    try:
        yield
        with contextlib.suppress(Exception):
            widget.update_idletasks()
    finally:
        _congeladas.discard(hwnd)
        user32.SendMessageW(hwnd, _WM_SETREDRAW, 1, 0)
        user32.RedrawWindow(hwnd, None, None, _REPINTAR_TODO)


class VentanaEmergente(ctk.CTkToplevel):
    """Ventana secundaria que aparece ya colocada, no pieza a pieza."""

    def deiconify(self) -> None:
        super().deiconify()
        with sin_repintar(self):
            pass


def pintar_barra_de_titulo(ventana, *, oscura: bool) -> bool:
    """Color de la barra de titulo sin ocultar la ventana.

    CustomTkinter la oculta y la vuelve a mostrar en cada cambio de tema: se ve
    un parpadeo y obliga a repintarla entera. Devuelve False si no se pudo.
    """

    try:
        import ctypes

        hwnd = _user32().GetParent(ventana.winfo_id())
        valor = ctypes.c_int(1 if oscura else 0)
        # DWMWA_USE_IMMERSIVE_DARK_MODE: 20, y 19 en los Windows 10 antiguos.
        for atributo in (20, 19):
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd), atributo, ctypes.byref(valor), ctypes.sizeof(valor)
            ) == 0:
                return True
    except Exception:  # noqa: BLE001 - es solo un color
        pass
    return False
