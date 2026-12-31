"""Antes de dar el clic final por hecho se comprueba que se puede pulsar."""

from __future__ import annotations

import pytest

from automation.compinche_site import CompincheSite
from automation.paripe_site import ParipeFlowError, ParipeSite
from automation.sitio_de_bloques import ErrorDeFlujo


class _Boton:
    """`click(trial=True)` falla las primeras `fallos` veces y nunca pulsa."""

    def __init__(self, fallos: int = 0) -> None:
        self.fallos = fallos
        self.clicks = 0

    def click(self, *, trial: bool = False, timeout: int = 0) -> None:
        if trial:
            if self.fallos:
                self.fallos -= 1
                raise TimeoutError("deshabilitado")
            return
        self.clicks += 1

    def wait_for(self, **_kwargs) -> None:
        return None

    def evaluate(self, _js):
        return None


class _Pagina:
    url = "https://paripe.io/app"

    def wait_for_timeout(self, _ms) -> None:
        return None

    def evaluate(self, *_args):
        return []


class _Contexto:
    def locator(self, *_args):
        return None


def _paripe(boton: _Boton, *, atajo: bool = False) -> ParipeSite:
    sitio = ParipeSite()
    sitio._looks_like_body_context = lambda _c: False  # type: ignore[method-assign]
    sitio._context_has_block_details = lambda _c: True  # type: ignore[method-assign]
    sitio._capture_block_snapshot_text = lambda *_a: "bloque"  # type: ignore[method-assign]
    sitio._set_active_flow_context = lambda *_a, **_k: None  # type: ignore[method-assign]
    sitio._remember_final_button_candidate = lambda **_k: None  # type: ignore[method-assign]
    sitio._find_block_context_snapshot = lambda _p: _Contexto() if atajo else None  # type: ignore[method-assign]
    sitio._find_button_by_labels = lambda *_a: boton  # type: ignore[method-assign]
    sitio._find_final_submit_button = lambda *_a, **_k: boton  # type: ignore[method-assign]
    return sitio


def _pulsar(sitio: ParipeSite, ruta: str) -> None:
    if ruta == "rapida":
        sitio._try_fast_click_final_from_flow_context(_Pagina(), _Contexto(), None, source="t")
    else:
        sitio._submit_final(_Contexto(), _Pagina(), timeout_ms=10)


RUTAS = ["rapida", "atajo", "normal"]


@pytest.mark.parametrize("ruta", RUTAS)
def test_si_no_se_puede_pulsar_no_se_marca_ni_se_pulsa(ruta) -> None:
    boton = _Boton(fallos=10_000)
    sitio = _paripe(boton, atajo=ruta == "atajo")
    sitio.FINAL_CLICK_CLICKABLE_TIMEOUT_S = 0

    with pytest.raises(ParipeFlowError) as error:
        _pulsar(sitio, ruta)

    assert error.value.phase == "final_submit"
    assert "no se pulsó" in error.value.message
    assert boton.clicks == 0
    assert sitio._final_submit_resolved() is False


@pytest.mark.parametrize("ruta", RUTAS)
def test_en_cuanto_se_puede_se_pulsa_una_sola_vez(ruta) -> None:
    boton = _Boton(fallos=2)
    sitio = _paripe(boton, atajo=ruta == "atajo")

    _pulsar(sitio, ruta)

    assert boton.clicks == 1
    assert sitio._final_submit_resolved() is True


def test_los_sitios_de_bloques_reciben_su_propio_error_de_flujo() -> None:
    sitio = CompincheSite()
    sitio.FINAL_CLICK_CLICKABLE_TIMEOUT_S = 0

    with pytest.raises(ErrorDeFlujo) as error:
        sitio._esperar_boton_pulsable(_Boton(fallos=10_000), page=_Pagina())

    assert error.value.phase == "final_submit"


@pytest.mark.parametrize(("fallos", "clicks"), [(10_000, 0), (2, 1)])
def test_la_ruta_normal_de_los_sitios_de_bloques_tambien_ensaya(fallos, clicks) -> None:
    boton = _Boton(fallos=fallos)
    sitio = CompincheSite()
    if not clicks:
        sitio.FINAL_CLICK_CLICKABLE_TIMEOUT_S = 0
    raiz = _Contexto()
    sitio._resolve_block_context = lambda *_a: raiz  # type: ignore[method-assign]
    sitio._count_final_submit_buttons = lambda _r: 1  # type: ignore[method-assign]
    sitio._find_final_submit_button = lambda *_a, **_k: boton  # type: ignore[method-assign]
    sitio._is_visible = lambda _b: True  # type: ignore[method-assign]
    sitio._locator_is_enabled = lambda _b: True  # type: ignore[method-assign]
    sitio._wait_for_enabled = lambda *_a, **_k: None  # type: ignore[method-assign]
    sitio._resolve_iframe_final_context = lambda *_a: raiz  # type: ignore[method-assign]
    sitio._result_signature = lambda *_a: "x"  # type: ignore[method-assign]
    sitio._observe_final_submit_reaction = lambda *_a, **_k: raiz  # type: ignore[method-assign]

    if clicks:
        sitio._submit_final(raiz, page=_Pagina(), progress_callback=None)
    else:
        with pytest.raises(ErrorDeFlujo):
            sitio._submit_final(raiz, page=_Pagina(), progress_callback=None)

    assert boton.clicks == clicks
    assert sitio._final_submit_resolved() is bool(clicks)


def test_el_detector_que_pulsa_al_resolver_no_acaba_en_error() -> None:
    sitio = _paripe(_Boton())
    sitio._find_final_submit_button = lambda *_a, **_k: None  # type: ignore[method-assign]

    def resolver(*_args):
        sitio._mark_final_submit_clicked(by_detector=True)
        return None

    sitio._resolve_block_context = resolver  # type: ignore[method-assign]

    sitio._submit_final(_Contexto(), _Pagina(), timeout_ms=10)

    assert sitio._final_submit_resolved() is True
