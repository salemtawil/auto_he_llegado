"""Las fotos aptas de un video van solas a la reserva; las dudosas, a revision.

Decision 2026-11-20: al subir un video, cada foto que pasa todos los filtros
(cara clara, nitida, buena luz, no movida) entra directa a la reserva. Las
demas -sin cara, cara pequena, borrosa, mala luz, movida- quedan como
candidatas para que una persona decida en "Revision fotos".

Ninguna foto se pierde: si la reserva no las acepta (el SQL 024 aun no esta
aplicado, o falla), las aptas se mandan tambien a revision.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from services.auth_context import AuthSession
from services.video_contribution_service import VideoContributionService
from services.video_frame_extractor import ExtractedFrame, clasificar_fotogramas, motivo_de_duda
from tests.test_video_contribution_service import (
    StubFingerprintService,
    StubReviewService,
    build_settings,
)

UUID_JPG = re.compile(r"^available/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.jpg$")


def _foto(tmp_path: Path, nombre: str, *, cara: float, nitidez: float = 80.0, brillo: float = 120.0) -> ExtractedFrame:
    ruta = tmp_path / "frames" / nombre
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_bytes(nombre.encode())
    return ExtractedFrame(
        path=ruta,
        frame_index=int(re.sub(r"\D", "", nombre) or 0),
        timestamp_seconds=1.0,
        blur_score=nitidez,
        brightness_score=brillo,
        face_score=cara,
        has_face=cara >= 0.07,
    )


# -- la clasificacion --------------------------------------------------------


@pytest.mark.parametrize(
    ("cara", "nitidez", "brillo", "motivo"),
    [
        (0.6, 80.0, 120.0, None),
        (0.0, 80.0, 120.0, "sin_cara"),
        (0.10, 80.0, 120.0, "cara_pequena"),
        (0.6, 20.0, 120.0, "borrosa"),
        (0.6, 80.0, 20.0, "luz"),
        (0.6, 80.0, 245.0, "luz"),
    ],
)
def test_cada_filtro_manda_a_revision(tmp_path, cara, nitidez, brillo, motivo) -> None:
    foto = _foto(tmp_path, "frame_1.jpg", cara=cara, nitidez=nitidez, brillo=brillo)

    assert motivo_de_duda(foto, nitidez_del_video=80.0) == motivo


def test_una_foto_movida_respecto_a_su_video_es_dudosa(tmp_path) -> None:
    nitidas = [_foto(tmp_path, f"frame_{i}.jpg", cara=0.6, nitidez=200.0) for i in range(4)]
    movida = _foto(tmp_path, "frame_9.jpg", cara=0.6, nitidez=60.0)

    resultado = clasificar_fotogramas([*nitidas, movida])

    assert resultado.aptas == nitidas
    assert resultado.dudosas == [movida]
    assert resultado.motivos == {"frame_9.jpg": "movida"}


def test_ninguna_foto_se_tira_al_clasificar(tmp_path) -> None:
    fotos = [
        _foto(tmp_path, "frame_1.jpg", cara=0.6),
        _foto(tmp_path, "frame_2.jpg", cara=0.0),
        _foto(tmp_path, "frame_3.jpg", cara=0.1),
    ]

    resultado = clasificar_fotogramas(fotos)

    assert len(resultado.aptas) + len(resultado.dudosas) == len(fotos)


# -- la subida ---------------------------------------------------------------


class ExtractorFijo:
    def __init__(self, fotos: list[ExtractedFrame]) -> None:
        self.fotos = fotos

    def extract(self, video_path, output_dir, **kwargs):
        return list(self.fotos)


class ReservaQueAcepta(StubReviewService):
    def __init__(self) -> None:
        super().__init__()
        self.registradas: list[tuple[str, list[dict]]] = []

    def registrar_fotos_de_video(self, batch_id, fotos):
        self.registradas.append((batch_id, list(fotos)))
        return len(fotos)


class ReservaSinSQL(StubReviewService):
    """Como esta Supabase hasta que se aplique el SQL 024."""

    def upload_candidate_binary(self, *, storage_path, content):
        if storage_path.startswith("available/"):
            raise RuntimeError("new row violates row-level security policy")
        super().upload_candidate_binary(storage_path=storage_path, content=content)

    def registrar_fotos_de_video(self, batch_id, fotos):  # pragma: no cover - no se llega
        raise AssertionError("sin poder subir, no se registra nada")


class ReservaSinFuncion(ReservaQueAcepta):
    """Subir a available/ si se puede, pero la funcion del servidor falla."""

    def registrar_fotos_de_video(self, batch_id, fotos):
        raise RuntimeError("Could not find the function public.registrar_fotos_de_video")


def _sesion() -> AuthSession:
    return AuthSession(
        user_id="user-1",
        email="agente@example.com",
        access_token="a",
        refresh_token="r",
        approved=True,
    )


def _subir(tmp_path: Path, revision, fotos):
    video = tmp_path / "semana.mp4"
    video.write_bytes(b"video")
    servicio = VideoContributionService(
        review_service=revision,
        extractor=ExtractorFijo(fotos),
        fingerprint_service=StubFingerprintService(),
        settings=build_settings(tmp_path),
    )
    progreso = []
    resultado = servicio.submit_video(video, session=_sesion(), progress_callback=progreso.append)
    return resultado, progreso


def _tres_fotos(tmp_path):
    return [
        _foto(tmp_path, "frame_1.jpg", cara=0.6),
        _foto(tmp_path, "frame_2.jpg", cara=0.5),
        _foto(tmp_path, "frame_3.jpg", cara=0.1),  # cara pequena: dudosa
    ]


def test_las_aptas_van_a_la_reserva_y_las_dudosas_a_revision(tmp_path) -> None:
    revision = ReservaQueAcepta()

    resultado, progreso = _subir(tmp_path, revision, _tres_fotos(tmp_path))

    a_la_reserva = [ruta for ruta, _ in revision.uploads if ruta.startswith("available/")]
    a_revision = [ruta for ruta, _ in revision.uploads if ruta.startswith("candidates/")]
    assert len(a_la_reserva) == 2 and all(UUID_JPG.match(r) for r in a_la_reserva)
    assert a_revision == ["candidates/user-1/batch-1/frame_3.jpg"]
    # Se registran justo las que se subieron, en el lote del agente.
    ((lote, fichas),) = revision.registradas
    assert lote == "batch-1"
    assert sorted(f"available/{f['id']}.jpg" for f in fichas) == sorted(a_la_reserva)
    assert [c["storage_path"] for c in revision.candidates] == a_revision
    assert (resultado.a_la_reserva, resultado.a_revision, resultado.candidates_uploaded) == (2, 1, 3)
    final = progreso[-1].message
    assert "2 lista(s) para usar" in final and "1 en revision" in final


def test_sin_el_sql_aplicado_todo_va_a_revision_como_antes(tmp_path) -> None:
    revision = ReservaSinSQL()

    resultado, _ = _subir(tmp_path, revision, _tres_fotos(tmp_path))

    assert all(ruta.startswith("candidates/") for ruta, _ in revision.uploads)
    assert len(revision.candidates) == 3
    assert (resultado.a_la_reserva, resultado.a_revision) == (0, 3)


def test_si_la_funcion_del_servidor_falla_ninguna_se_pierde(tmp_path) -> None:
    revision = ReservaSinFuncion()

    resultado, progreso = _subir(tmp_path, revision, _tres_fotos(tmp_path))

    assert len(revision.candidates) == 3, "las aptas tienen que volver por revision"
    assert (resultado.a_la_reserva, resultado.a_revision) == (0, 3)
    assert any(p.phase == "reserve_unavailable" for p in progreso)


def test_el_lote_se_cierra_igual_para_la_puerta_de_acceso(tmp_path) -> None:
    """El contrato con la puerta de acceso no cambia: el lote nace pending_review."""

    revision = ReservaQueAcepta()

    _subir(tmp_path, revision, _tres_fotos(tmp_path))

    assert revision.finished[-1][3]["status"] == "pending_review"


@pytest.mark.parametrize(
    ("reserva", "revision", "esperado"),
    [
        (2, 1, "Video procesado. 2 fotos listas para usar y 1 en revision."),
        (3, 0, "Video procesado. 3 fotos listas para usar."),
        (0, 4, "Video procesado. 4 fotos en revision."),
        (0, 0, "Video enviado a Drive. Admin notificado por Telegram."),
    ],
)
def test_lo_que_ve_el_agente_al_terminar(reserva, revision, esperado) -> None:
    from types import SimpleNamespace

    from services.video_contribution_service import mensaje_de_video_procesado

    resultado = SimpleNamespace(
        candidates_uploaded=reserva + revision, a_la_reserva=reserva, a_revision=revision
    )
    assert mensaje_de_video_procesado(resultado) == esperado


# -- 2026-11-21: OpenCV 5 y cortes de red -----------------------------------


class ExtractorSinDetector(ExtractorFijo):
    """Como con OpenCV 5: no hay clasificadores de cara."""

    detector_de_caras_disponible = False
    version_opencv = "5.0.0"


def test_sin_detector_de_caras_se_avisa_en_vez_de_callar(tmp_path) -> None:
    video = tmp_path / "semana.mp4"
    video.write_bytes(b"video")
    fotos = [_foto(tmp_path, f"frame_{i}.jpg", cara=0.0) for i in range(3)]
    servicio = VideoContributionService(
        review_service=ReservaQueAcepta(),
        extractor=ExtractorSinDetector(fotos),
        fingerprint_service=StubFingerprintService(),
        settings=build_settings(tmp_path),
    )
    progreso = []

    resultado = servicio.submit_video(video, session=_sesion(), progress_callback=progreso.append)

    avisos = [p.message for p in progreso if p.phase == "face_detector_unavailable"]
    assert avisos and "5.0.0" in avisos[0]
    assert (resultado.a_la_reserva, resultado.a_revision) == (0, 3)


def test_el_extractor_real_dice_si_tiene_detector() -> None:
    from services.video_frame_extractor import VideoFrameExtractor

    cv2 = pytest.importorskip("cv2")
    extractor = VideoFrameExtractor()
    assert extractor.detector_de_caras_disponible is True, "antes de intentarlo no se sabe: no avisar"
    extractor._cargar_detectores(cv2)  # noqa: SLF001
    # requirements.txt fija OpenCV < 5: en el entorno del proyecto TIENE que haber detector.
    assert extractor.detector_de_caras_disponible is True, f"OpenCV {cv2.__version__} sin detector de caras"


@pytest.mark.parametrize(
    "mensaje",
    [
        "Failed to upload file (x.jpg): [WinError 10035] No se puede completar de forma inmediata una operación de desbloqueo de socket",
        "[WinError 10054] Se ha forzado la interrupción de una conexión existente",
        "Server disconnected without sending a response.",
    ],
)
def test_un_corte_de_red_de_un_instante_se_reintenta(mensaje) -> None:
    assert VideoContributionService._is_retryable_supabase_error(RuntimeError(mensaje))  # noqa: SLF001


def test_un_permiso_denegado_no_se_reintenta() -> None:
    error = RuntimeError("new row violates row-level security policy")
    assert not VideoContributionService._is_retryable_supabase_error(error)  # noqa: SLF001


class ReservaConTope(ReservaQueAcepta):
    """Como el servidor real: mas de 200 por llamada, fuera."""

    def registrar_fotos_de_video(self, batch_id, fotos):
        if len(fotos) > 200:
            raise RuntimeError("registrar_fotos_de_video: lista de fotos invalida")
        return super().registrar_fotos_de_video(batch_id, fotos)


def test_un_video_con_cientos_de_aptas_se_registra_por_tandas(tmp_path) -> None:
    """El video real de 2026-11-21 dio 847 aptas: de una vez, el servidor las rechazaria todas."""

    revision = ReservaConTope()
    fotos = [_foto(tmp_path, f"frame_{i}.jpg", cara=0.6) for i in range(250)]

    resultado, _ = _subir(tmp_path, revision, fotos)

    assert (resultado.a_la_reserva, resultado.a_revision) == (250, 0)
    assert [len(f) for _, f in revision.registradas] == [100, 100, 50]


class ReservaQueFallaUnaTanda(ReservaQueAcepta):
    def __init__(self) -> None:
        super().__init__()
        self.llamadas = 0

    def registrar_fotos_de_video(self, batch_id, fotos):
        self.llamadas += 1
        if self.llamadas == 2:
            raise RuntimeError("timeout")
        return super().registrar_fotos_de_video(batch_id, fotos)


def test_si_falla_una_tanda_solo_esa_va_a_revision(tmp_path) -> None:
    revision = ReservaQueFallaUnaTanda()
    fotos = [_foto(tmp_path, f"frame_{i}.jpg", cara=0.6) for i in range(250)]

    resultado, _ = _subir(tmp_path, revision, fotos)

    assert (resultado.a_la_reserva, resultado.a_revision) == (150, 100)
    assert len(revision.candidates) == 100


def test_un_video_repetido_no_manda_a_revisar_la_conexion() -> None:
    """2026-11-21: "Revisa tu conexion" delante de "Este video parece repetido"."""

    from core.errors import ErrorParaElAgente
    from ui.shared.errors import mensaje_de_error_de_video

    repetido = mensaje_de_error_de_video(ErrorParaElAgente("Este video parece repetido. Similitud visual: 100%."))
    assert "conexi" not in repetido.lower()
    assert "parece repetido" in repetido

    red = mensaje_de_error_de_video(RuntimeError("[WinError 10054] conexion cortada"))
    assert "Revisa tu conexión" in red
