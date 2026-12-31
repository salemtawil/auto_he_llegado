"""Regresiones del flujo compartido de Compinche y Ready4Drive.

Sin navegador y con reloj simulado: ninguna prueba espera de verdad.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import automation.browser_manager as bm
import automation.sitio_de_bloques as bloques
from automation.browser_manager import BrowserManager
from automation.compinche_site import CompincheSite
from core.models import ReservedPhoto, SiteExecutionResult
from services.process_run_context import ProcessRunContext


@pytest.fixture
def reloj(monkeypatch):
    estado = SimpleNamespace(t=0.0)
    monkeypatch.setattr(bloques, "monotonic", lambda: estado.t)
    return estado


def _con_reloj(site, reloj) -> None:
    def esperar(_root, milisegundos: int) -> None:
        reloj.t += milisegundos / 1000

    site._wait_interval = esperar  # type: ignore[method-assign]


def _contexto(site) -> ProcessRunContext:
    contexto = ProcessRunContext(
        process_id="proc-1",
        page_name="Compinche",
        action_name="He llegado",
        phone_number="8095551234",
        execution_mode="traditional",
        log_service=object(),
    )
    site.attach_run_context(contexto)
    return contexto


class _Fotos:
    def __init__(self) -> None:
        self.reservadas = 0
        self.liberadas: list[str] = []
        self.consumidas: list[str] = []

    def reserve_photo(self, process_id=None) -> ReservedPhoto:
        self.reservadas += 1
        photo_id = f"foto-{self.reservadas}"
        return ReservedPhoto(photo_id=photo_id, storage_path=photo_id, local_path=photo_id, original_filename=f"{photo_id}.jpg")

    def release_photo(self, photo_id: str) -> None:
        self.liberadas.append(photo_id)

    def consume_photo(self, photo_id: str) -> None:
        self.consumidas.append(photo_id)

    def delete_local_copy(self, _path: str) -> None:
        pass


class _Frame:
    def __init__(self, *, url: str = "", text: str = "", detached: bool = False) -> None:
        self.url = url
        self.text = text
        self.detached = detached

    def is_detached(self) -> bool:
        return self.detached

    def frame_element(self):
        raise RuntimeError("sin titulo")


# 1. Login


@pytest.mark.parametrize(("exito_en_s", "esperado"), [(5.0, "success"), (None, "no_response")])
def test_el_login_no_se_da_por_muerto_antes_del_plazo(reloj, exito_en_s, esperado) -> None:
    site = CompincheSite()
    _con_reloj(site, reloj)
    site._has_any_text_now = lambda *_a: False
    site._has_any_action_card_now = lambda _page: exito_en_s is not None and reloj.t >= exito_en_s
    site._is_login_form_ready = lambda _page: True
    site._is_login_submit_available = lambda _page: True

    assert site._wait_for_login_outcome(object(), timeout_ms=45_000) == esperado
    if esperado == "no_response":
        assert 20.0 <= reloj.t < 21.0


# 2. Input de selfie


def test_el_input_de_selfie_se_espera_mas_de_cuatro_segundos(reloj) -> None:
    site = CompincheSite()
    _con_reloj(site, reloj)
    site._has_any_text_now = lambda *_a: False

    class _Locator:
        @property
        def first(self):
            return self

        def wait_for(self, **_kwargs):
            if reloj.t < 10:
                raise RuntimeError("aun no")

    root = SimpleNamespace(locator=lambda _selector: _Locator())

    assert site._require_photo_input(root, timeout_ms=45_000) is not None
    assert reloj.t >= 10


def test_la_espera_del_input_corta_con_no_hay_bloque(reloj) -> None:
    site = CompincheSite()
    _con_reloj(site, reloj)
    site._has_any_text_now = lambda _root, textos: textos == site._selectors.no_block_texts

    def sin_input(_selector):
        raise RuntimeError("no hay input")

    root = SimpleNamespace(locator=lambda _s: SimpleNamespace(first=SimpleNamespace(wait_for=sin_input)))

    with pytest.raises(bloques.ErrorDeFlujo) as error:
        site._require_photo_input(root, timeout_ms=45_000, page=object())

    assert (error.value.final_status, error.value.phase) == ("no_block", "block_check")
    assert reloj.t < 1


# 3. "No hay bloque" dentro del iframe


@pytest.mark.parametrize(("con_input", "hay_aviso"), [(False, True), (True, False)])
def test_no_hay_bloque_en_el_iframe_gana_al_numero_de_frames(reloj, con_input, hay_aviso) -> None:
    site = CompincheSite()
    _con_reloj(site, reloj)
    iframe = _Frame(url="https://paripe.io/imhere-light?token=x", text="no hay bloque disponible")
    principal = _Frame()
    page = SimpleNamespace(main_frame=principal, frames=[principal, iframe])
    site._normalized_root_text = lambda root: getattr(root, "text", "")
    site._has_any_selector_now = lambda root, _s: con_input and root is iframe
    site._has_strong_block_signal = lambda _root: False

    aviso = site._detect_no_block(iframe, page=page, timeout_ms=1_500, baseline_frame_count=1)

    assert (aviso is not None) is hay_aviso


# 4 y 9. Cancelar o perder la pagina


def _flujo_que_rompe(*, clic: bool, cancelado: bool, error: Exception):
    fotos = _Fotos()
    site = CompincheSite(photo_service=fotos)
    contexto = _contexto(site)

    def romper(*_a, **_k):
        if clic:
            site._mark_final_submit_clicked()
        if cancelado:
            contexto.cancel_event.set()
        raise error

    site._complete_selfie_until_block = romper
    return site


def _correr(site) -> SiteExecutionResult:
    return site._execute_iframe_flow(
        page=object(),
        flow_root="iframe-root",
        progress_callback=None,
        action_timeout_ms=1_000,
        block_wait_ms=1_000,
        max_selfie_retries=1,
    )


@pytest.mark.parametrize("cancelado", [True, False])
@pytest.mark.parametrize("error", [RuntimeError("pagina cerrada"), bloques.ErrorDeFlujo("block_read", "se perdio")])
def test_tras_el_clic_final_queda_no_confirmado(cancelado, error) -> None:
    result = _correr(_flujo_que_rompe(clic=True, cancelado=cancelado, error=error))

    assert result.success is False
    assert (result.final_status, result.phase) == ("unconfirmed", "final_result")
    assert "PUEDE haberse tomado" in result.message


def test_el_error_declarado_por_el_sitio_tras_el_clic_sigue_siendo_fallo() -> None:
    error = bloques.ErrorDeFlujo("final_result", "el sitio devolvio un error")

    assert _correr(_flujo_que_rompe(clic=True, cancelado=False, error=error)).final_status == "failed"


def test_cancelar_antes_del_clic_no_se_informa_como_fallo() -> None:
    site = _flujo_que_rompe(clic=False, cancelado=True, error=RuntimeError("Proceso cancelado por cancel_event."))

    with pytest.raises(RuntimeError, match="cancelado"):
        _correr(site)


# 5. Iframe retirado


def test_un_iframe_retirado_no_cuenta_como_vivo() -> None:
    site = CompincheSite()

    assert site._context_is_live(_Frame(detached=True)) is False
    assert site._context_is_live(_Frame()) is True


@pytest.mark.parametrize(
    ("previos", "texto_pagina", "estado"),
    [
        (set(), "bloque tomado", "success"),
        ({"bloque tomado"}, "bloque tomado", "unconfirmed"),
        (set(), "completado", "unconfirmed"),
    ],
)
def test_exito_en_la_pagina_principal_si_el_iframe_desaparece(reloj, previos, texto_pagina, estado) -> None:
    site = CompincheSite()
    _con_reloj(site, reloj)
    iframe = _Frame(url="https://paripe.io/imhere-light", detached=True)
    page = SimpleNamespace(text=texto_pagina, main_frame=None, frames=[])
    site._normalized_root_text = lambda root: getattr(root, "text", "")
    site._collect_final_iframe_state = lambda *_a, **_k: {
        "button_present": False, "button_enabled": False, "modal_still_open": False, "signature_changed": False, "signal": None,
    }
    site._exitos_previos_en_pagina = previos
    argumentos = dict(
        page=page, timeout_ms=1_000, station_name="e", block_price="p", block_time="h", block_duration="d",
        selfie_retry_count=0, deepfakescore_activated=False, reserved_photo=None, progress_callback=None,
    )

    if estado == "success":
        assert site._detect_final_result(iframe, **argumentos).final_status == "success"
    else:
        with pytest.raises(bloques.ErrorDeFlujo) as error:
            site._detect_final_result(iframe, **argumentos)
        assert error.value.final_status == estado


# 6. Fotos reservadas


def _sitio_para_selfie(fotos: _Fotos) -> CompincheSite:
    site = CompincheSite(photo_service=fotos)
    site._resolve_selfie_retry_root = lambda _page, root: root
    site._complete_pre_selfie_account_step = lambda root, **_k: root
    site._complete_owner_verification_selfie_step = lambda root, **_k: root
    site._require_photo_input = lambda *_a, **_k: object()
    site._upload_photo = lambda *_a, **_k: None
    site._upload_photo_file = lambda *_a, **_k: None
    site._require_continue_button = lambda _root: object()
    site._continue_from_modal = lambda *_a, **_k: None
    site._observe_flow_state = lambda *_a, **_k: None
    return site


def _selfie(site, **extra):
    return site._complete_selfie_until_block(
        "root",
        page=SimpleNamespace(url="https://compinche.io/app"),
        progress_callback=None,
        action_timeout_ms=1_000,
        block_wait_ms=1_000,
        max_selfie_retries=3,
        **extra,
    )


def _rebota_una_vez():
    vueltas: list[int] = []

    def esperar_bloque(*_a, **_k):
        vueltas.append(1)
        if len(vueltas) == 1:
            raise bloques.ErrorDeFlujo("photo_upload", "rebote", final_status="selfie_retry")
        return "bloque"

    return esperar_bloque


def test_con_selfie_del_titular_el_rebote_no_reserva_fotos(tmp_path: Path) -> None:
    fotos = _Fotos()
    site = _sitio_para_selfie(fotos)
    site._wait_for_block_context = _rebota_una_vez()

    _selfie(site, owner_selfie_path=tmp_path / "titular.jpg")

    assert fotos.reservadas == 0


def test_un_fallo_antes_de_la_selfie_del_reintento_libera_la_foto() -> None:
    fotos = _Fotos()
    site = _sitio_para_selfie(fotos)
    site._wait_for_block_context = _rebota_una_vez()
    pasos: list[int] = []

    def paso_previo(root, **_k):
        pasos.append(1)
        if len(pasos) == 2:
            raise RuntimeError("Proceso cancelado por cancel_event.")
        return root

    site._complete_pre_selfie_account_step = paso_previo

    with pytest.raises(RuntimeError):
        _selfie(site)

    assert fotos.consumidas == ["foto-1"]
    assert fotos.liberadas == ["foto-2"]


# 7. Token en mensajes


def test_las_url_salen_sin_token() -> None:
    site = CompincheSite()
    iframe = _Frame(url="https://paripe.io/imhere-light?token=SECRETO#x")
    envoltorio = SimpleNamespace(url="https://js.stripe.com/v3/c.html#url=https://paripe.io/imhere-light?token=SECRETO")

    for texto in (
        site._describe_frame(iframe),
        site._describe_live_flow_context(iframe),
        site._safe_page_url(envoltorio),
        site._sin_token('navigating to "https://a.io/b?token=SECRETO", waiting'),
    ):
        assert "SECRETO" not in texto


# 8. Rebote mientras el sitio valida


@pytest.mark.parametrize(("validando", "desde_s", "hasta_s"), [(True, 12.0, 13.0), (False, 1.2, 2.0)])
def test_el_rebote_exige_estabilidad(reloj, validando, desde_s, hasta_s) -> None:
    site = CompincheSite()
    _con_reloj(site, reloj)
    site._cerrar_dialogos_ajenos = lambda *_a, **_k: None
    site._resolve_current_flow_context = lambda _page, root: root
    site._resolve_block_context = lambda _page, root: root
    site._normalized_root_text = lambda _root: "selfie"
    site._describe_live_flow_context = lambda _root: "iframe"
    site._collect_selfie_return_signals = lambda _root: dict.fromkeys(
        ("file_input", "user_avatar", "continue_button", "selfie_text", "account_options", "selfie_form"), True
    )
    site._collect_block_signals = lambda _root: {}
    site._collect_processing_signals = lambda _root: {"processing_ui": validando}
    site._selfie_signal_diagnostics = lambda _root: {"file_inputs": 1, "user_avatar": True, "continue_buttons": 1}
    site._detect_no_block = lambda *_a, **_k: None
    site._root_looks_like_block = lambda *_a: False
    site._has_strong_block_signal = lambda _root: False
    site._processing_phase_visible = lambda _root: False

    with pytest.raises(bloques.ErrorDeFlujo) as error:
        site._wait_for_block_context("root", page=object(), timeout_ms=60_000, progress_callback=None)

    assert error.value.final_status == "selfie_retry"
    assert desde_s <= reloj.t < hasta_s


# 10. Navegador


def test_una_ruta_de_chrome_invalida_no_arranca_el_driver(monkeypatch) -> None:
    sync_api = pytest.importorskip("playwright.sync_api")
    arranques: list[int] = []
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: arranques.append(1))
    manager = BrowserManager.__new__(BrowserManager)

    def ruta_invalida():
        raise RuntimeError("ruta de Chrome invalida")

    manager.current_run_id = lambda: "run"
    manager._get_optional_real_chrome_executable_path = ruta_invalida

    with pytest.raises(RuntimeError, match="ruta de Chrome invalida"):
        manager.open_clean_session()

    assert arranques == []


def test_el_cierre_manual_conserva_lo_que_no_pudo_cerrar(monkeypatch) -> None:
    sesion = SimpleNamespace(kill_driver=lambda: False, is_closed=False)
    monkeypatch.setattr(bm.BrowserManager, "_sessions", [sesion])

    assert BrowserManager.close_all_browsers() == (0, 0)
    assert BrowserManager._sessions == [sesion]
