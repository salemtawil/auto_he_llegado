"""Regresiones de Paripe: fotos sin fugas, resultados honestos y esperas cortas."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

import automation.paripe_site as paripe_mod
from automation.paripe_site import BackgroundPhotoPreparation, ParipeFlowError, ParipeSite
from automation.v2.paripe_site_v2 import ParipeSiteV2
from core.models import LocalConfig, ProcessExecutionRequest
from services.diagnostic_recorder import DiagnosticRecorder


class _Fotos:
    def __init__(self) -> None:
        self.reservadas: list[str] = []
        self.liberadas: list[str] = []
        self.consumidas: list[str] = []
        self.puerta = threading.Event()
        self.puerta.set()
        self.bloquear_la_primera = False

    def validate_atomic_reservation_support(self) -> None:
        return None

    def reserve_photo(self, **_kwargs):
        nombre = f"foto-{len(self.reservadas) + 1}"
        self.reservadas.append(nombre)
        if self.bloquear_la_primera and len(self.reservadas) == 1:
            self.puerta.wait(5)
        return SimpleNamespace(photo_id=nombre, original_filename=f"{nombre}.jpg", local_path=nombre)

    def release_photo(self, photo_id) -> None:
        self.liberadas.append(photo_id)

    def consume_photo(self, photo_id) -> None:
        self.consumidas.append(photo_id)

    def delete_local_copy(self, _path) -> None:
        return None


class _Pagina:
    url = "https://paripe.io/app?token=secreto"

    def wait_for_timeout(self, _ms) -> None:
        return None

    def locator(self, _selector):
        return SimpleNamespace(first=object())


def _sitio(clase=ParipeSite):
    sitio = clase()
    sitio._reset_process_debug_state()
    sitio._photo_service = _Fotos()
    sitio._observe_flow_state = lambda *_a, **_k: None  # type: ignore[method-assign]
    sitio._set_active_flow_context = lambda *_a, **_k: None  # type: ignore[method-assign]
    sitio._complete_pre_selfie_account_step = lambda d, **_k: d  # type: ignore[method-assign]
    sitio._complete_owner_verification_selfie_step = lambda d, **_k: d  # type: ignore[method-assign]
    sitio._upload_photo = lambda *_a, **_k: None  # type: ignore[method-assign]
    sitio._upload_photo_file = lambda *_a, **_k: None  # type: ignore[method-assign]
    sitio._click_continue = lambda *_a, **_k: None  # type: ignore[method-assign]
    sitio._find_photo_phase_dialog = lambda _p: None  # type: ignore[method-assign]
    return sitio


def _siempre_de_vuelta_a_la_selfie(sitio) -> None:
    def esperar(*_a, **_k):
        raise ParipeFlowError("photo_upload", "otra foto", final_status="selfie_retry")

    sitio._wait_for_details_dialog = esperar  # type: ignore[method-assign]


def _completar(sitio, **extra):
    opciones = dict(
        selfie_dialog=object(),
        progress_callback=None,
        action_timeout_ms=10,
        block_wait_ms=10,
        max_selfie_retries=2,
    )
    opciones.update(extra)
    return sitio._complete_selfie_until_block(_Pagina(), **opciones)


def test_con_selfie_del_titular_no_se_reserva_ninguna_foto(tmp_path) -> None:
    sitio = _sitio()
    _siempre_de_vuelta_a_la_selfie(sitio)
    selfie = tmp_path / "titular.jpg"
    selfie.write_bytes(b"x")

    with pytest.raises(ParipeFlowError):
        _completar(sitio, owner_selfie_path=selfie)

    assert sitio._photo_service.reservadas == []


def test_un_fallo_antes_de_subir_en_el_reintento_libera_la_foto_preparada() -> None:
    sitio = _sitio()
    _siempre_de_vuelta_a_la_selfie(sitio)
    llamadas = []

    def paso(dialog, **_kwargs):
        llamadas.append(1)
        if len(llamadas) == 2:
            raise RuntimeError("se cayo el dialogo")
        return dialog

    sitio._complete_pre_selfie_account_step = paso  # type: ignore[method-assign]

    with pytest.raises(RuntimeError):
        _completar(sitio)

    assert sitio._photo_service.consumidas == ["foto-1"]
    assert sitio._photo_service.liberadas == ["foto-2"]


@pytest.mark.parametrize("clase", [ParipeSite, ParipeSiteV2])
def test_la_preparacion_abandonada_libera_su_foto_al_terminar(clase, monkeypatch) -> None:
    sitio = _sitio(clase)
    fotos = sitio._photo_service
    fotos.bloquear_la_primera = True
    fotos.puerta.clear()
    sitio.BACKGROUND_PHOTO_WAIT_TIMEOUT_S = 0.05
    hilos = []
    original = threading.Thread

    def hilo(*args, **kwargs):
        hilos.append(original(*args, **kwargs))
        return hilos[-1]

    monkeypatch.setattr(paripe_mod.threading, "Thread", hilo)
    preparacion = sitio._start_background_photo_preparation(process_id="p", progress_callback=None)

    if clase is ParipeSiteV2:
        foto, _ = sitio._await_background_photo(preparacion, progress_callback=None, process_id="p")
        assert foto.photo_id == "foto-2"
    else:
        with pytest.raises(ParipeFlowError):
            sitio._await_background_photo(preparacion, progress_callback=None, process_id="p")
    fotos.puerta.set()
    hilos[0].join(5)

    assert fotos.liberadas == ["foto-1"]


# -- pipeline ---------------------------------------------------------------


def _correr(sitio, completar):
    sesion = SimpleNamespace(page=_Pagina(), clear_auth_state=lambda **_k: {}, close=lambda: None, record_engine_phase_usage=lambda *_a, **_k: None)
    sitio._browser_manager = SimpleNamespace(open_clean_session=lambda **_k: sesion)
    for nombre in ("_open_login", "_perform_login", "_asegurar_cuenta_prestada", "_click_initial_action", "_emit_timing_summary"):
        setattr(sitio, nombre, lambda *_a, **_k: None)
    sitio._wait_for_photo_phase = lambda *_a, **_k: object()  # type: ignore[method-assign]
    sitio._start_background_photo_preparation = lambda **_k: None  # type: ignore[method-assign]
    if completar is not None:
        sitio._complete_selfie_until_block = completar  # type: ignore[method-assign]
    return sitio._execute_pipeline(
        ProcessExecutionRequest(
            page_name="Paripe", action_name="He llegado", phone_number="8095551234",
            password="x", agent_name="A", execution_mode="traditional",
        ),
        local_config=LocalConfig(agent_name="A", max_selfie_retries=2, keep_browser_open=False),
    )


def _fallar(sitio, error, *, con_clic: bool):
    def completar(*_a, **_k):
        if con_clic:
            sitio._mark_final_submit_clicked()
        raise error

    return completar


@pytest.mark.parametrize(
    "error",
    [RuntimeError("Target page has been closed"), ParipeFlowError("final_submit", "no hay boton")],
)
def test_una_pagina_rota_tras_el_clic_queda_sin_confirmar(error) -> None:
    sitio = _sitio()

    resultado = _correr(sitio, _fallar(sitio, error, con_clic=True))

    assert (resultado.final_status, resultado.phase) == ("unconfirmed", "final_result")
    assert "PUEDE haberse tomado" in resultado.message


def test_el_error_declarado_por_el_sitio_tras_el_clic_sigue_siendo_fallo() -> None:
    sitio = _sitio()
    error = ParipeFlowError("final_result", "el sitio devolvio un error", explicito_del_sitio=True)

    resultado = _correr(sitio, _fallar(sitio, error, con_clic=True))

    assert resultado.final_status == "failed"


def _cancelar(sitio) -> None:
    evento = threading.Event()
    evento.set()
    sitio._process_run_context = SimpleNamespace(
        cancel_event=evento, run_stats=SimpleNamespace(record=lambda *_a: None), process_id="p"
    )


def test_cancelar_antes_del_clic_relanza_para_que_quede_cancelled() -> None:
    sitio = _sitio()
    _cancelar(sitio)

    with pytest.raises(RuntimeError, match="cancelado"):
        _correr(sitio, _fallar(sitio, RuntimeError("Proceso cancelado por cancel_event."), con_clic=False))


def test_cancelar_despues_del_clic_queda_sin_confirmar() -> None:
    sitio = _sitio()
    _cancelar(sitio)

    resultado = _correr(sitio, _fallar(sitio, RuntimeError("Proceso cancelado por cancel_event."), con_clic=True))

    assert resultado.final_status == "unconfirmed"


def test_agotar_las_selfies_conserva_los_reintentos_y_la_marca() -> None:
    sitio = _sitio()
    _siempre_de_vuelta_a_la_selfie(sitio)
    real = sitio._complete_selfie_until_block
    sitio._await_background_photo = lambda *_a, **_k: (sitio._photo_service.reserve_photo(), False)  # type: ignore[method-assign]

    resultado = _correr(sitio, real)

    assert resultado.final_status == "timeout", resultado.message
    assert resultado.selfie_retry_count > 0
    assert resultado.selfie_retry_count == len(sitio._photo_service.reservadas) - 1
    assert resultado.deepfakescore_activated is True


# -- resultado final, selfie, video, textos ---------------------------------


@pytest.mark.parametrize(
    ("lecturas", "esperado"),
    [(["error", "ok"], "unconfirmed"), (["error", "error"], "failed")],
)
def test_tras_el_clic_el_fallo_exige_dos_lecturas_seguidas(monkeypatch, lecturas, esperado) -> None:
    reloj = [0.0]
    monkeypatch.setattr(paripe_mod, "monotonic", lambda: reloj[0])
    sitio = _sitio()
    sitio._mark_final_submit_clicked()
    sitio._result_signature = lambda *_a: "x"  # type: ignore[method-assign]
    sitio._count_success_messages = lambda *_a: 0  # type: ignore[method-assign]
    pendientes = list(lecturas)
    sitio._safe_normalized_text = lambda _l: pendientes.pop(0) if pendientes else "ok"  # type: ignore[method-assign]
    pagina = _Pagina()
    pagina.wait_for_timeout = lambda _ms: reloj.__setitem__(0, reloj[0] + 1)  # type: ignore[method-assign]

    with pytest.raises(ParipeFlowError) as error:
        sitio._detect_final_result(
            object(), pagina, timeout_ms=4_000, station_name="e", block_price="p", block_time="t",
            block_duration="d", selfie_retry_count=0, deepfakescore_activated=False,
            reserved_photo_id=None, progress_callback=None,
        )

    assert error.value.final_status == esperado


@pytest.mark.parametrize(
    ("texto", "habilitado", "creible"),
    [("subiendo foto...", True, False), ("toma una selfie", False, False), ("toma una selfie", True, True)],
)
def test_el_rechazo_de_selfie_exige_no_estar_procesando(texto, habilitado, creible) -> None:
    sitio = ParipeSite()
    sitio._safe_normalized_text = lambda _c: texto  # type: ignore[method-assign]
    sitio._find_button_by_labels = lambda *_a: SimpleNamespace(is_enabled=lambda: habilitado)  # type: ignore[method-assign]

    assert sitio._rechazo_de_selfie_creible(object()) is creible


@pytest.mark.parametrize(
    ("texto", "falla"),
    [("ocurrio un error al verificar el video", True), ("verificando video...", False)],
)
def test_un_error_en_el_video_corta_la_espera(monkeypatch, texto, falla) -> None:
    reloj = [0.0]
    monkeypatch.setattr(paripe_mod, "monotonic", lambda: reloj[0])
    sitio = ParipeSite()
    sitio._reset_process_debug_state()
    sitio._dialog_has_file_input = lambda _d: False  # type: ignore[method-assign]
    sitio._count_main_page_file_inputs = lambda _p: 0  # type: ignore[method-assign]
    sitio._safe_normalized_text = lambda _d: "verificacion del propietario de la cuenta " + texto  # type: ignore[method-assign]
    sitio._looks_like_body_context = lambda _d: False  # type: ignore[method-assign]
    sitio._capturar = lambda *_a, **_k: None  # type: ignore[method-assign]
    sitio._intentar_verificacion_por_video = lambda *_a, **_k: True  # type: ignore[method-assign]
    sitio._resolve_pre_selfie_transition_dialog = lambda _p, d: d  # type: ignore[method-assign]
    sitio._mientras_verifica_el_video = lambda *_a, **_k: 0.0  # type: ignore[method-assign]
    sitio._omitir_verificacion_del_propietario = lambda *_a, **_k: "ausente"  # type: ignore[method-assign]
    pagina = _Pagina()
    pagina.wait_for_timeout = lambda _ms: reloj.__setitem__(0, reloj[0] + 10)  # type: ignore[method-assign]

    with pytest.raises(ParipeFlowError) as error:
        sitio._complete_owner_verification_selfie_step(object(), page=pagina, progress_callback=None, timeout_ms=10)

    assert ("fallo en paripe.io" in error.value.message) is falla
    assert (reloj[0] < 60) is falla


def test_los_textos_de_login_y_el_apostrofo_curvo() -> None:
    sitio = ParipeSite()

    for texto in ("Incorrect password", "Invalid credentials", "Senha incorreta", "Credenciais inválidas"):
        assert sitio._contiene_marcador(sitio._normalize_text(texto), sitio._selectors.login_failure_texts)
    assert sitio._normalize_text("I\u2019m here") == sitio._normalize_text("I'm here")


def test_el_export_no_lleva_el_token_de_la_url() -> None:
    sitio = _sitio()
    sitio._record_timeline_event("x", url=_Pagina.url)
    sitio._mark_phase_timing("y", url=_Pagina.url)
    sitio._flow_state_detector_debug["snapshots"] = [{"text_preview": _Pagina.url}]

    exportado = repr(
        (sitio._process_timeline, sitio._phase_timings, sitio._build_flow_state_detector_export())
    )

    assert "secreto" not in exportado


def test_el_diagnostico_quita_la_query_de_url_contexto_y_fallos() -> None:
    class _Raiz:
        def evaluate(self, *_a):
            return {"url": _Pagina.url, "html": "", "texto_visible": []}

    class _Rota:
        def evaluate(self, *_a):
            raise RuntimeError(f"fallo en {_Pagina.url}")

    grabadora = DiagnosticRecorder()
    grabadora.capturar(_Raiz(), "a", destino=_Pagina.url)
    grabadora.capturar(_Rota(), "b")

    assert "secreto" not in repr(grabadora.exportar())


# -- en un navegador de verdad ----------------------------------------------


@pytest.fixture(scope="module")
def pagina_real():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as playwright:
        try:
            navegador = playwright.chromium.launch(headless=True, channel="chrome")
        except sync_api.Error:
            pytest.skip("hace falta Google Chrome local para estas pruebas")
        yield navegador.new_page()
        navegador.close()


@pytest.mark.parametrize(
    "texto",
    ["", "Verificando video…", "Procesando…", "Validando…", "Loading…", "Aguarde", "Estação Kent. Duração. Valor. Bloco."],
)
def test_los_dialogos_del_flujo_no_se_cierran(pagina_real, texto) -> None:
    pagina_real.set_content(
        f'<div role="dialog" style="width:200px;height:100px">{texto}<button aria-label="close"></button></div>'
    )

    assert ParipeSite()._cerrar_dialogos_ajenos(pagina_real, momento="t") == 0


def test_un_aviso_con_contacto_se_sigue_cerrando(pagina_real) -> None:
    pagina_real.set_content(
        '<div role="dialog" style="width:200px;height:100px">Contacto y valoraciones<button>Cerrar</button></div>'
    )

    assert ParipeSite()._cerrar_dialogos_ajenos(pagina_real, momento="t") == 1


def test_el_html_del_diagnostico_no_lleva_secretos_y_la_pagina_no_cambia(pagina_real) -> None:
    pagina_real.set_content(
        '<div role="dialog"><input type="password" value="clave-secreta">'
        '<input type="tel" value="8095551234">'
        '<a href="https://paripe.io/x?token=secreto#f">ir</a></div>'
    )
    grabadora = DiagnosticRecorder()

    grabadora.capturar(pagina_real, "t")
    html = grabadora.exportar()["capturas"][0]["html"]

    assert "clave-secreta" not in html and "8095551234" not in html and "secreto#" not in html
    assert "token=" not in html
    assert pagina_real.locator("input[type=password]").get_attribute("value") == "clave-secreta"
