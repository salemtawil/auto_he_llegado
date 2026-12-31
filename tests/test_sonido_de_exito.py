"""Un proceso exitoso suena con el sonido elegido; uno fallido no.

Y el sonido nunca rompe nada: si el equipo no puede sonar, el proceso no se
entera.
"""

from __future__ import annotations

import sys
import types
import wave

import pytest

from core.models import LocalConfig
from ui.shared import sonido


def _winsound_falso(llamadas: list, *, roto: bool = False):
    def play(nombre, flags):
        if roto:
            raise RuntimeError("sin audio")
        llamadas.append(("play", nombre, flags))

    def beep(tipo):
        if roto:
            raise RuntimeError("sin audio")
        llamadas.append(("beep", tipo))

    return types.SimpleNamespace(
        SND_FILENAME=1, SND_ASYNC=2, SND_NODEFAULT=4, MB_ICONASTERISK=64,
        PlaySound=play, MessageBeep=beep,
    )


@pytest.fixture(scope="module")
def raiz():
    """Una sola raiz de Tk para todo el archivo: crear una segunda en el mismo
    proceso falla a veces en Windows (`tcl_findLibrary`) y la prueba se saltaba."""

    ctk = pytest.importorskip("customtkinter")
    try:
        r = ctk.CTk()
    except Exception as exc:  # noqa: BLE001 - sin pantalla no se puede abrir
        pytest.skip(f"sin Tk: {exc}")
    yield r
    r.destroy()


@pytest.fixture
def carpeta(tmp_path, monkeypatch):
    monkeypatch.setattr(sonido, "CARPETA_DE_SONIDOS", tmp_path)
    return tmp_path


@pytest.fixture
def windows(monkeypatch):
    llamadas: list = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "winsound", _winsound_falso(llamadas))
    return llamadas


# -- que suena ----------------------------------------------------------------


def test_exitosocha_es_el_predeterminado() -> None:
    assert LocalConfig().success_sound == "exitosocha"
    assert sonido.normalizar_sonido(None) == "exitosocha"
    assert sonido.normalizar_sonido("algo-raro") == "exitosocha"


def test_suena_el_elegido(carpeta, windows) -> None:
    (carpeta / "marimba.wav").write_bytes(b"RIFF")

    sonido.sonar_exito("marimba")

    assert windows[0][:2] == ("play", str(carpeta / "marimba.wav"))
    assert windows[0][2] & 2, "SND_ASYNC: no puede congelar la interfaz"


def test_sin_el_archivo_de_exitosocha_suena_la_campanita(carpeta, windows) -> None:
    """Las compilaciones publicas no llevan exitosocha: esta en .gitignore."""

    (carpeta / "campanita.wav").write_bytes(b"RIFF")

    sonido.sonar_exito("exitosocha")

    assert windows[0][1] == str(carpeta / "campanita.wav")


def test_sin_sonido_no_suena_nada(carpeta, windows) -> None:
    (carpeta / "campanita.wav").write_bytes(b"RIFF")

    sonido.sonar_exito("ninguno")

    assert windows == []


def test_sin_ningun_archivo_usa_el_aviso_del_sistema(carpeta, windows) -> None:
    sonido.sonar_exito("cristal")

    assert windows == [("beep", 64)]


def test_en_mac_usa_afplay_sin_shell(monkeypatch, carpeta) -> None:
    lanzados: list = []
    (carpeta / "cristal.wav").write_bytes(b"RIFF")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sonido.subprocess, "Popen", lambda args, **kw: lanzados.append((args, kw)))

    sonido.sonar_exito("cristal")

    assert lanzados[0][0] == ["/usr/bin/afplay", "-v", "1.00", str(carpeta / "cristal.wav")]
    assert not lanzados[0][1].get("shell")


def test_si_no_puede_sonar_no_lanza(monkeypatch, carpeta) -> None:
    (carpeta / "campanita.wav").write_bytes(b"RIFF")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "winsound", _winsound_falso([], roto=True))

    sonido.sonar_exito("campanita")  # no lanza


def test_ajustes_guarda_la_clave_y_muestra_el_nombre() -> None:
    for clave in sonido.OPCIONES_DE_SONIDO:
        assert sonido.clave_de_sonido(sonido.nombre_de_sonido(clave)) == clave
    assert "Exitosocha" in sonido.nombres_de_sonido()
    assert "Sin sonido" in sonido.nombres_de_sonido()


# -- los archivos del repositorio ----------------------------------------------


@pytest.mark.parametrize("clave", ["campanita", "marimba", "cristal"])
def test_los_sonidos_propios_estan_y_son_wav_cortos(clave) -> None:
    ruta = sonido.CARPETA_DE_SONIDOS / str(sonido.OPCIONES_DE_SONIDO[clave][1])
    assert ruta.is_file(), f"falta {ruta}"
    with wave.open(str(ruta)) as w:
        assert w.getnframes() / w.getframerate() < 3, "un aviso, no una cancion"


def test_el_respaldo_es_un_sonido_del_repositorio() -> None:
    archivo = sonido.OPCIONES_DE_SONIDO[sonido.SONIDO_DE_RESPALDO][1]
    assert archivo and (sonido.CARPETA_DE_SONIDOS / archivo).is_file()


# -- la ventana ---------------------------------------------------------------


@pytest.mark.parametrize(("exito", "suena"), [(True, True), (False, False)])
def test_solo_suena_el_exito_y_con_el_sonido_elegido(monkeypatch, exito, suena) -> None:
    from ui.main_app import window

    sonidos: list = []
    monkeypatch.setattr(window, "sonar_exito", lambda clave, volumen: sonidos.append((clave, volumen)))
    falsa = types.SimpleNamespace(
        _current_config=LocalConfig(success_sound="marimba", success_sound_volume=40),
        _registrar_huella_de_tk=lambda: None,
        _finalize_process_tracking=lambda *_a: 3.0,
        _is_closing=False,
        _get_slot=lambda _s: types.SimpleNamespace(
            panel=types.SimpleNamespace(
                current_result_panel=types.SimpleNamespace(set_result=lambda *a, **k: None)
            )
        ),
        _process_service=types.SimpleNamespace(get_process_debug_export=lambda *a, **k: {}),
        _build_status_timing_summary=lambda _p: "",
        _format_elapsed_time=lambda _s: "0:03",
        _set_slot_status=lambda *a, **k: None,
        _slot_process_count_label=lambda: "",
        _ofrecer_guardar_diagnostico=lambda _s: None,
        _refresh_admin_diagnostics_if_open=lambda: None,
        refresh_extension_status=lambda: None,
    )
    resultado = types.SimpleNamespace(success=exito, message="ok")

    window.MainAppWindow._finish_process(falsa, "slot_1", "p1", resultado)

    assert sonidos == ([("marimba", 40)] if suena else [])


def _formulario(**extra) -> dict[str, str]:
    datos = {
        "agent_name": "Agente",
        "automation_version": "v1 (estable)",
        "keep_browser_open": "no",
        "browser_window": "1440x960",
        "browser_zoom": "100%",
        "page_timeout_seconds": "180",
        "action_timeout_seconds": "180",
        "max_selfie_retries": "10",
        "visible_process_slots": "4",
        "last_result_filter": "general",
        "theme_mode": "dark",
    }
    datos.update(extra)
    return datos


@pytest.mark.parametrize(
    ("formulario", "guardado"),
    [
        ({"success_sound": "Marimba"}, "marimba"),
        ({"success_sound": "Sin sonido"}, "ninguno"),
        ({}, "cristal"),  # un formulario sin el campo no pisa lo guardado
    ],
)
def test_guardar_ajustes_conserva_el_sonido(formulario, guardado) -> None:
    from ui.main_app.window import MainAppWindow

    ventana = MainAppWindow.__new__(MainAppWindow)
    ventana._current_config = LocalConfig(success_sound="cristal")  # noqa: SLF001

    config = ventana._extract_local_config(_formulario(**formulario))  # noqa: SLF001

    assert config.success_sound == guardado


def test_ajustes_recien_abierto_no_tiene_cambios_y_elegir_sonido_si(raiz) -> None:
    from ui.main_app.settings_dialog import SettingsDialog

    dialogo = SettingsDialog(raiz, config=LocalConfig(success_sound="cristal"), on_save=lambda _d: None)
    try:
        assert dialogo.success_sound_menu.get() == "Cristal"
        assert not dialogo.has_unsaved_changes()
        dialogo.success_sound_menu.set("Marimba")
        assert dialogo.has_unsaved_changes()
        assert dialogo._collect_form_data()["success_sound"] == "Marimba"  # noqa: SLF001
    finally:
        dialogo.destroy()


# -- volumen ------------------------------------------------------------------


def _wav(ruta, muestras: list[int]) -> None:
    import array

    with wave.open(str(ruta), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(array.array("h", muestras).tobytes())


def _leer(ruta) -> list[int]:
    import array

    with wave.open(str(ruta)) as w:
        return list(array.array("h", w.readframes(w.getnframes())))


@pytest.mark.parametrize(("entrada", "salida"), [(55, 55), ("80", 80), (-5, 0), (250, 100), (None, 100), ("x", 100)])
def test_el_volumen_siempre_queda_entre_0_y_100(entrada, salida) -> None:
    assert sonido.normalizar_volumen(entrada) == salida


def test_el_volumen_baja_las_muestras_y_se_reutiliza(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(sonido, "CARPETA_DE_COPIAS", tmp_path / "copias")
    original = tmp_path / "a.wav"
    _wav(original, [10000, -10000, 20000])

    copia = sonido._con_volumen(original, 50)  # noqa: SLF001

    assert copia != original
    assert _leer(copia) == [2500, -2500, 5000], "curva cuadratica: 50% -> x0.25"
    assert _leer(original) == [10000, -10000, 20000], "el original no se toca"
    assert sonido._con_volumen(original, 50) == copia  # noqa: SLF001
    assert sonido._con_volumen(original, 100) == original  # noqa: SLF001


def test_en_windows_suena_la_copia_con_volumen(carpeta, windows, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(sonido, "CARPETA_DE_COPIAS", tmp_path / "copias")
    _wav(carpeta / "marimba.wav", [1000, 2000])

    sonido.sonar_exito("marimba", 30)

    assert windows[0][1].startswith(str(tmp_path / "copias"))


def test_volumen_cero_no_suena(carpeta, windows) -> None:
    _wav(carpeta / "campanita.wav", [1000])

    sonido.sonar_exito("campanita", 0)

    assert windows == []


def test_en_mac_el_volumen_va_a_afplay(monkeypatch, carpeta) -> None:
    lanzados: list = []
    (carpeta / "cristal.wav").write_bytes(b"RIFF")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sonido.subprocess, "Popen", lambda args, **kw: lanzados.append(args))

    sonido.sonar_exito("cristal", 50)

    assert lanzados[0][1:3] == ["-v", "0.25"]


@pytest.mark.parametrize(("formulario", "guardado"), [({"success_sound_volume": "35"}, 35), ({}, 60)])
def test_guardar_ajustes_conserva_el_volumen(formulario, guardado) -> None:
    from ui.main_app.window import MainAppWindow

    ventana = MainAppWindow.__new__(MainAppWindow)
    ventana._current_config = LocalConfig(success_sound_volume=60)  # noqa: SLF001

    assert ventana._extract_local_config(_formulario(**formulario)).success_sound_volume == guardado  # noqa: SLF001


def test_ajustes_muestra_y_recoge_el_volumen(raiz) -> None:
    from ui.main_app.settings_dialog import SettingsDialog

    dialogo = SettingsDialog(raiz, config=LocalConfig(success_sound_volume=70), on_save=lambda _d: None)
    try:
        assert dialogo.success_sound_volume_label.cget("text") == "70 %"
        assert not dialogo.has_unsaved_changes()
        dialogo.success_sound_volume_slider.set(0)
        dialogo._handle_volume_change()  # noqa: SLF001
        assert dialogo.success_sound_volume_label.cget("text") == "mudo"
        assert dialogo._collect_form_data()["success_sound_volume"] == "0"  # noqa: SLF001
        assert dialogo.has_unsaved_changes()
    finally:
        dialogo.destroy()
