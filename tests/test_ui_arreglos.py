"""Regresiones de la tanda de arreglos de interfaz.

La ventana principal real es la unica raiz de Tk del archivo (crear varias falla
a veces en Windows); el resto de paneles cuelgan de ella. Los hilos se capturan:
nada toca la red ni llama a Tk desde fuera del hilo principal.
"""

from __future__ import annotations

import time
from datetime import date, datetime, timezone
from tkinter import TclError
from types import SimpleNamespace

import pytest

from core.models import LocalConfig
from services.access_service import AccessSnapshot
from services.auth_context import AuthSession, set_current_session
from ui.main_app.window import MainAppWindow


def _sesion(role: str = "member") -> AuthSession:
    return AuthSession(
        user_id="u1", email="u", access_token="a", refresh_token="r",
        role=role, approved=True, disabled=False,
    )


class _Falla:
    def __init__(self, *args, **kwargs) -> None:
        pass

    def __getattr__(self, name):
        def fallar(*_args, **_kwargs):
            raise RuntimeError("sin red")

        return fallar


class _HiloQueNoArranca:
    def __init__(self, *args, **kwargs) -> None:
        pass

    def start(self) -> None:
        pass


@pytest.fixture(scope="module")
def ventana():
    set_current_session(_sesion())
    original = MainAppWindow._safe_after
    MainAppWindow._safe_after = lambda *args, **kwargs: None
    try:
        # Tras otros archivos con Tk, Windows falla a veces al crear la raiz: se reintenta.
        for intento in range(5):
            try:
                window = MainAppWindow(
                    photo_pool_service=_Falla(), process_service=_Falla(), access_service=_Falla()
                )
                break
            except TclError as exc:
                if intento == 4:
                    pytest.skip(f"sin Tk: {exc}")
                time.sleep(0.5)
    finally:
        MainAppWindow._safe_after = original
    window._process_service = SimpleNamespace(is_cancel_requested=lambda _slot: False)
    window._apply_responsive_layout(1280)
    window.update()
    yield window
    set_current_session(None)
    window.destroy()


def _ventana_suelta(role: str = "member") -> MainAppWindow:
    """Ventana sin Tk: solo la logica de acceso."""

    window = MainAppWindow.__new__(MainAppWindow)
    window._is_closing = False
    window._auth_session = _sesion(role)
    window._access_snapshot = None
    window._process_access_block_reason = ""
    window.temporizadores = {}
    window.avisos = []

    def after(delay, _callback):
        ident = f"t{len(window.temporizadores) + 1}"
        window.temporizadores[ident] = delay
        return ident

    window.after = after
    window.after_cancel = lambda ident: window.temporizadores.pop(ident, None)
    window._sync_run_button_state = lambda: None
    window._refresh_header_summary = lambda: None
    window._pintar_aviso_de_video = lambda: None
    window._broadcast_status_message = lambda message, **_kw: window.avisos.append(message)
    return window


def _acceso(puede: bool, razon: str = "") -> AccessSnapshot:
    return AccessSnapshot(puede, not puede, razon, date(2026, 12, 28), {}, None, None)


# -- 1. acceso por video --------------------------------------------------------


def test_un_error_se_reintenta_solo_con_un_unico_temporizador() -> None:
    window = _ventana_suelta()

    window._apply_process_access_error(RuntimeError("sin red"))
    assert list(window.temporizadores.values()) == [window.ACCESS_FIRST_RETRY_MS]
    window._apply_process_access_error(RuntimeError("sin red"))
    assert list(window.temporizadores.values()) == [window.ACCESS_RETRY_MS]
    assert len(window.avisos) == 1, "el mismo aviso no se repite en cada reintento"

    window._apply_process_access_snapshot(_acceso(True))
    assert list(window.temporizadores.values()) == [window.ACCESS_REVALIDATE_MS]


def test_un_fallo_de_red_no_quita_un_acceso_vigente(monkeypatch) -> None:
    import ui.main_app.window as modulo

    monkeypatch.setattr(modulo.threading, "Thread", _HiloQueNoArranca)
    window = _ventana_suelta()
    window._apply_process_access_snapshot(_acceso(True))

    window.refresh_process_access_state()
    assert window._process_access_block_reason == "", "consultar no apaga el boton"
    window._apply_process_access_error(RuntimeError("sin red"))
    assert window._access_snapshot.can_use_app is True


def test_revalidar_no_pisa_el_acceso_temporal_de_una_subida() -> None:
    window = _ventana_suelta()
    window._video_upload_running = True
    window._grant_temporary_video_access(window._auth_session, reason="Video recibido")

    window._apply_process_access_snapshot(_acceso(False, "Sube tu video"))

    assert window._access_snapshot.can_use_app is True


def test_nada_se_programa_tras_cerrar() -> None:
    window = _ventana_suelta()
    window._is_closing = True
    window._apply_process_access_error(RuntimeError("sin red"))
    assert window.temporizadores == {}


def test_refrescar_de_la_cabecera_revalida_el_acceso() -> None:
    window = _ventana_suelta()
    llamadas = []
    window.refresh_pool_count = lambda: llamadas.append("pool")
    window.refresh_process_access_state = lambda: llamadas.append("acceso")

    window._handle_refresh_button()

    assert llamadas == ["pool", "acceso"]


# -- 2, 5, 6, 8, 13. ventana real -----------------------------------------------


def test_la_barra_aparece_cuando_los_paneles_no_caben(ventana) -> None:
    barra = ventana.slots_scroll._scrollbar
    ventana.geometry("900x560")
    ventana.update()
    ventana._sync_slots_scrollbar()
    ventana.update()
    assert barra.winfo_manager(), "cuatro paneles no caben en 560 px"

    canvas = ventana.slots_scroll._parent_canvas
    alto = ventana.main_column.winfo_reqheight
    ventana.main_column.winfo_reqheight = lambda: canvas.winfo_height() - 10
    try:
        ventana._sync_slots_scrollbar()
        ventana.update_idletasks()
        assert not barra.winfo_manager()
    finally:
        ventana.main_column.winfo_reqheight = alto


def test_recolocar_sin_cambios_no_toca_los_paneles(ventana) -> None:
    panel = ventana._slots["slot_1"].panel
    ventana._layout_slots("fixed")
    llamadas = []
    original = panel.grid_forget
    panel.grid_forget = lambda: llamadas.append(1)
    try:
        ventana._layout_slots("fixed")
    finally:
        panel.grid_forget = original
    assert llamadas == []


def test_con_una_corrida_no_se_pueden_borrar_los_datos_del_titular(ventana) -> None:
    slot = ventana._slots["slot_1"]
    formulario = slot.panel.form_panel
    formulario.set_owner_selfie_state(enabled=True, path="C:/x/foto.jpg")
    slot.thread = object()
    try:
        ventana._sync_run_button_state()
        for boton in (slot.panel.clear_button, formulario.owner_selfie_button, formulario.owner_selfie_remove_button):
            assert boton.cget("state") == "disabled"
        ventana._handle_owner_selfie_remove("slot_1")
        ventana.clear_form("slot_1")
        assert formulario.get_owner_selfie_data()["owner_selfie_path"] == "C:/x/foto.jpg"
    finally:
        slot.thread = None
        ventana._sync_run_button_state()
    assert slot.panel.clear_button.cget("state") == "normal"
    assert formulario.owner_selfie_remove_button.cget("state") == "normal"


def test_la_cabecera_no_superpone_resumen_estado_y_barra(ventana, monkeypatch) -> None:
    import ui.main_app.window as modulo

    monkeypatch.setattr(
        modulo,
        "get_video_status",
        lambda: SimpleNamespace(
            phase="upload", message="Subiendo", is_error=False, is_complete=False,
            is_running=True, total=2, fraction=0.5,
        ),
    )
    ventana._safe_after = lambda *args, **kwargs: None
    try:
        ventana.refresh_background_video_status()
    finally:
        del ventana._safe_after
    filas = [
        int(widget.grid_info()["row"])
        for widget in (ventana.header_meta_label, ventana.header_status_label, ventana.header_video_progress)
    ]
    assert len(set(filas)) == 3


def test_el_contador_del_pool_no_se_queda_actualizando(ventana) -> None:
    ventana.pool_badge.set_loading()
    ventana._apply_pool_error("sin red")
    assert ventana.pool_badge.count_label.cget("text") == "--"
    assert ventana.pool_badge.level_chip.cget("text") == "Error"


# -- 3. cierre con trabajos en marcha -------------------------------------------


def test_cerrar_avisa_de_la_subida_y_de_los_trabajos_de_admin(monkeypatch) -> None:
    import ui.main_app.window as modulo

    preguntas = []
    monkeypatch.setattr(modulo.messagebox, "askyesno", lambda _t, texto, **_k: preguntas.append(texto) or False)
    window = _ventana_suelta()
    window._close_prompt_open = False
    window._video_upload_running = True
    window._active_process_count = lambda: 0
    window._admin_uploader_dialog = SimpleNamespace(
        winfo_exists=lambda: True, running_jobs=lambda: ["una carga de fotos"]
    )

    window._handle_app_close()

    assert "subida de un video" in preguntas[0] and "carga de fotos" in preguntas[0]
    assert window._is_closing is False


def test_cerrar_admin_con_trabajo_pregunta_y_por_defecto_no(monkeypatch) -> None:
    import ui.main_app.admin_dialogs as modulo

    opciones = []
    monkeypatch.setattr(modulo.messagebox, "askyesno", lambda *_a, **k: opciones.append(k) or False)
    dialogo = SimpleNamespace(running_jobs=lambda: ["una carga de fotos"], destroy=lambda: pytest.fail("cerro"))

    modulo.AdminUploaderDialog._handle_close(dialogo)

    assert opciones[0]["default"] == modulo.messagebox.NO


# -- 7, 12. revision de fotos ---------------------------------------------------


@pytest.fixture
def revision(ventana, monkeypatch):
    import ui.main_app.photo_review_panel as modulo

    hilos = []

    class _Hilo(_HiloQueNoArranca):
        def __init__(self, *args, **kwargs) -> None:
            hilos.append(kwargs)

    monkeypatch.setattr(modulo.threading, "Thread", _Hilo)
    panel = modulo.PhotoReviewPanel(ventana, review_service=_Falla())
    panel._is_loading = False
    panel.hilos = hilos
    yield panel
    panel.destroy()


def _foto():
    return SimpleNamespace(
        id="f1", status="pending", original_name="a.jpg", frame_index=1,
        timestamp_seconds=1.0, blur_score=1.0, brightness_score=1.0,
    )


def test_doble_clic_en_aprobar_lanza_una_sola_accion(revision) -> None:
    foto = _foto()
    tarjeta = revision._candidate_card(foto)
    antes = len(revision.hilos)

    revision._run_action("approve", foto)
    revision._run_action("approve", foto)

    assert len(revision.hilos) == antes + 1
    assert all(boton.cget("state") == "disabled" for boton in revision._card_controls["f1"])
    revision._finish_action("f1", "No se pudo aprobar la foto.", RuntimeError("x"))
    assert all(boton.cget("state") == "normal" for boton in revision._card_controls["f1"])
    assert tarjeta.winfo_exists(), "un fallo no vacia la lista"
    assert revision.action_error_label.cget("text").startswith("No se pudo aprobar la foto.")


def test_una_accion_masiva_bloquea_refrescar(revision) -> None:
    revision._set_bulk_running(True)
    antes = len(revision.hilos)
    revision.refresh()
    assert len(revision.hilos) == antes
    assert revision.refresh_button.cget("state") == "disabled"
    revision._finish_bulk_action("No se pudo aprobar el video.", RuntimeError("x"))
    assert revision.refresh_button.cget("state") == "normal"


# -- 12, 16, 19. usuarios -------------------------------------------------------


def test_hacer_admin_pide_confirmacion(monkeypatch) -> None:
    import ui.main_app.user_access_panel as modulo

    pedidas = []
    monkeypatch.setattr(modulo, "confirm_destructive_action", lambda **k: pedidas.append(k) or False)
    panel = SimpleNamespace(_CONFIRMATIONS=modulo.UserAccessPanel._CONFIRMATIONS)

    modulo.UserAccessPanel._run_action(panel, "make_admin", SimpleNamespace(login_id="ana", email="", id="1"))

    assert pedidas[0]["title"] == "Hacer administrador"


def test_si_falla_una_accion_el_mensaje_habla_de_esa_accion() -> None:
    from ui.main_app.user_access_panel import UserAccessPanel

    textos = []
    panel = SimpleNamespace(
        _ERRORES_DE_ACCION=UserAccessPanel._ERRORES_DE_ACCION,
        status_label=SimpleNamespace(configure=lambda **k: textos.append(k["text"])),
    )

    UserAccessPanel._show_action_error(panel, "delete", RuntimeError("x"))

    assert textos[0].startswith("No se pudo borrar al usuario.")


def test_una_subida_fallida_no_cuenta_como_video() -> None:
    from ui.main_app.user_access_panel import COLOR_VENCIDO, texto_de_vencimiento

    usuario = SimpleNamespace(
        disabled=False, video_exempt=False, role="member",
        weekly_video=SimpleNamespace(
            status="Falló la subida",
            video_duration_seconds=30,
            created_at=datetime.now(timezone.utc).isoformat(),
        ),
    )

    texto, color = texto_de_vencimiento(usuario, None)

    assert "falló la subida" in texto and "le quedan" not in texto
    assert color == COLOR_VENCIDO


# -- 9, 10, 11. ajustes ---------------------------------------------------------


@pytest.fixture
def ajustes(ventana):
    from ui.main_app.settings_dialog import SettingsDialog

    dialogo = SettingsDialog(ventana, config=LocalConfig(), on_save=lambda _d: None)
    yield dialogo
    dialogo.destroy()


def test_cambiar_solo_los_paneles_visibles_activa_guardar(ajustes) -> None:
    assert ajustes.save_button.cget("state") == "disabled"
    ajustes.visible_slots_menu._dropdown_callback("2")
    assert ajustes.save_button.cget("state") == "normal"


def test_un_valor_invalido_se_explica_en_el_dialogo(ventana, ajustes) -> None:
    ventana._settings_dialog = ajustes
    datos = ajustes._collect_form_data() | {"page_timeout_seconds": "abc"}
    try:
        ventana.save_local_config(datos)
        assert ajustes.winfo_exists()
        assert "Timeout general de página" in ajustes.error_label.cget("text")
    finally:
        ventana._settings_dialog = None


def test_guardar_conserva_el_filtro_de_ultimo_resultado(ventana, ajustes) -> None:
    previa = ventana._current_config
    ventana._current_config = previa.model_copy(update={"last_result_filter": "success_only"})
    try:
        assert not hasattr(ajustes, "last_result_filter_menu")
        config = ventana._extract_local_config(ajustes._collect_form_data())
        assert config.last_result_filter == "success_only"
    finally:
        ventana._current_config = previa


# -- 14. diagnostico ------------------------------------------------------------


def test_el_diagnostico_lee_el_formulario_antes_de_lanzar_el_hilo(monkeypatch) -> None:
    import ui.main_app.admin_dialogs as modulo

    orden = []

    class _Hilo(_HiloQueNoArranca):
        def start(self) -> None:
            orden.append("hilo")

    monkeypatch.setattr(modulo.threading, "Thread", _Hilo)
    mudo = SimpleNamespace(configure=lambda **_k: None)
    dialogo = SimpleNamespace(
        _built_tabs={"Diagnostico"}, _diagnostics_loading=False,
        _diagnostics_provider=lambda _datos: {}, _form_data_reader=lambda: orden.append("leer") or {},
        refresh_diag_button=mudo, summary_label=mudo,
    )

    modulo.AdminUploaderDialog.refresh_diagnostics(dialogo)

    assert orden == ["leer", "hilo"]


# -- 15. uploader ---------------------------------------------------------------


def test_si_fallan_los_pools_se_puede_reintentar(ventana, monkeypatch) -> None:
    import ui.uploader.panel as modulo

    monkeypatch.setattr(modulo.threading, "Thread", _HiloQueNoArranca)
    panel = modulo.UploaderPanel(ventana, uploader_service=_Falla(), pool_policy_service=_Falla())
    try:
        panel._fetch_pool_options()
        panel._stop_pool_poller()
        panel._poll_pool_options()
        assert panel.retry_pools_button.winfo_manager() == "grid"
        panel.retry_pools_button.invoke()
        assert panel.retry_pools_button.winfo_manager() == ""
        assert panel.pool_menu.get() == panel._POOL_LOADING
    finally:
        panel.destroy()


# -- 17. tamano inicial ---------------------------------------------------------


@pytest.mark.parametrize("escala", [1.0, 1.25, 1.5])
def test_la_ventana_inicial_cabe_en_el_area_de_trabajo(escala: float) -> None:
    ancho, alto = MainAppWindow.fit_window_size((1366, 728), escala)

    assert (ancho + 16) * escala <= 1366
    assert (alto + 40) * escala <= 728


def test_en_una_pantalla_grande_no_cambia_el_tamano() -> None:
    assert MainAppWindow.fit_window_size((1920, 1032), 1.0) == (1280, 760)
