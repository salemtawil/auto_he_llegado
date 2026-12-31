"""La ventana no se queda congelada ni se recoloca en cada paso del raton."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

import ui.repintado as repintado
from ui.main_app.window import MainAppWindow

HWND = 77


class _ApiFalsa:
    def __init__(self, visible: bool = True) -> None:
        self.visible = visible
        self.llamadas: list = []

    def GetParent(self, _hwnd):
        return HWND

    def IsWindowVisible(self, _hwnd):
        return self.visible

    def SendMessageW(self, _hwnd, _mensaje, activo, _l):
        self.llamadas.append(("repintar", activo))

    def RedrawWindow(self, *_args):
        self.llamadas.append("todo")


def _widget():
    widget = SimpleNamespace(winfo_id=lambda: 1, update_idletasks=lambda: None)
    widget.winfo_toplevel = lambda: widget
    return widget


@pytest.fixture
def api(monkeypatch):
    falsa = _ApiFalsa()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(repintado, "_user32", lambda: falsa)
    return falsa


def test_se_descongela_aunque_falle(api) -> None:
    with pytest.raises(ValueError):
        with repintado.sin_repintar(_widget()):
            raise ValueError
    assert api.llamadas == [("repintar", 0), ("repintar", 1), "todo"]
    assert not repintado._congeladas


def test_anidado_repinta_una_sola_vez(api) -> None:
    with repintado.sin_repintar(_widget()):
        with repintado.sin_repintar(_widget()):
            pass
    assert api.llamadas == [("repintar", 0), ("repintar", 1), "todo"]


def test_una_ventana_oculta_no_se_toca(api) -> None:
    api.visible = False
    with repintado.sin_repintar(_widget()):
        pass
    assert api.llamadas == []


def test_estirar_programa_un_solo_ajuste() -> None:
    window = MainAppWindow.__new__(MainAppWindow)
    window._is_closing = False
    vivos: dict[int, object] = {}
    ids = iter(range(1, 100))

    def after(_ms, funcion):
        ident = next(ids)
        vivos[ident] = funcion
        return ident

    window.after = after
    window.after_cancel = vivos.pop
    for ancho in (1200, 1190, 1180, 1180):
        window._handle_window_resize(SimpleNamespace(widget=window, width=ancho, height=700))
    assert len(vivos) == 1
    assert next(ids) == 4, "mover la ventana sin cambiar su tamano no reprograma"
