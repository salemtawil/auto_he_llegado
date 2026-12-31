"""Las fotos de video con los ojos cerrados van a revision, no a la reserva.

Decision 2026-11-21. El detector de ojos de OpenCV (Haar) no sirve: en un video
real marco 37 fotos y solo 7 tenian los ojos cerrados; con ojos rasgados no
encuentra el ojo aunque este abierto. MediaPipe da una puntuacion de parpadeo
por ojo que si separa: en dos videos reales los cerrados dieron 0.37-0.62 y
los abiertos no pasaron de 0.33.

Es opcional: sin MediaPipe o sin su modelo, el filtro no corre y todo sigue
como antes. Nunca tumba un video ni tira una foto.

Las fotos reales con que se calibro NO estan aqui: son de agentes, y el
repositorio es publico.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

from services.video_contribution_service import VideoContributionService
from services.video_frame_extractor import (
    OJOS_CERRADOS,
    VideoFrameExtractor,
    clasificar_fotogramas,
    motivo_de_duda,
)
from tests.test_fotos_de_video_directas import (
    ExtractorFijo,
    ReservaQueAcepta,
    _foto,
    _sesion,
)
from tests.test_video_contribution_service import StubFingerprintService, build_settings


def _con_ojos(tmp_path: Path, nombre: str, ojos: float | None, *, cara: float = 0.6):
    from dataclasses import replace

    return replace(_foto(tmp_path, nombre, cara=cara), ojos_cerrados=ojos)


# -- la regla ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("ojos", "motivo"),
    [
        (0.62, "ojos_cerrados"),
        (0.37, "ojos_cerrados"),  # el parpadeo real mas suave que se midio
        (OJOS_CERRADOS, "ojos_cerrados"),
        (0.33, None),  # ojos rasgados abiertos: no es un parpadeo
        (0.05, None),
        (None, None),  # no se pudo medir: no se castiga
    ],
)
def test_ojos_cerrados_mandan_a_revision(tmp_path, ojos, motivo) -> None:
    assert motivo_de_duda(_con_ojos(tmp_path, "f.jpg", ojos), nitidez_del_video=80.0) == motivo


def test_sin_cara_pesa_mas_que_los_ojos(tmp_path) -> None:
    foto = _con_ojos(tmp_path, "f.jpg", 0.9, cara=0.0)
    assert motivo_de_duda(foto, nitidez_del_video=80.0) == "sin_cara"


def test_la_foto_con_ojos_cerrados_queda_dudosa_y_no_se_tira(tmp_path) -> None:
    fotos = [
        _con_ojos(tmp_path, "frame_1.jpg", 0.05),
        _con_ojos(tmp_path, "frame_2.jpg", 0.55),
    ]

    resultado = clasificar_fotogramas(fotos)

    assert [f.path.name for f in resultado.aptas] == ["frame_1.jpg"]
    assert [f.path.name for f in resultado.dudosas] == ["frame_2.jpg"]
    assert resultado.motivos == {"frame_2.jpg": "ojos_cerrados"}


def test_al_subir_la_de_ojos_cerrados_va_a_revision(tmp_path) -> None:
    video = tmp_path / "semana.mp4"
    video.write_bytes(b"video")
    fotos = [
        _con_ojos(tmp_path, "frame_1.jpg", 0.05),
        _con_ojos(tmp_path, "frame_2.jpg", 0.50),
    ]
    servicio = VideoContributionService(
        review_service=ReservaQueAcepta(),
        extractor=ExtractorFijo(fotos),
        fingerprint_service=StubFingerprintService(),
        settings=build_settings(tmp_path),
    )

    resultado = servicio.submit_video(video, session=_sesion(), progress_callback=lambda _p: None)

    assert (resultado.a_la_reserva, resultado.a_revision) == (1, 1)


# -- opcional: sin MediaPipe se sigue ----------------------------------------


def test_sin_modelo_no_se_mide_y_no_falla(tmp_path, monkeypatch) -> None:
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    monkeypatch.setattr(VideoFrameExtractor, "MODELO_DE_OJOS", tmp_path / "no_existe.task")
    extractor = VideoFrameExtractor()

    assert extractor._ojos_cerrados(cv2, np.zeros((64, 64, 3), np.uint8)) is None  # noqa: SLF001
    assert extractor.detector_de_ojos_disponible is False


def test_sin_mediapipe_no_se_mide_y_no_falla(monkeypatch) -> None:
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    # Un None en sys.modules hace que el import lance ImportError.
    monkeypatch.setitem(sys.modules, "mediapipe.tasks.python", None)
    extractor = VideoFrameExtractor()

    assert extractor._ojos_cerrados(cv2, np.zeros((64, 64, 3), np.uint8)) is None  # noqa: SLF001
    assert extractor.detector_de_ojos_disponible is False


class ExtractorSinOjos(ExtractorFijo):
    detector_de_ojos_disponible = False


def test_sin_detector_de_ojos_queda_en_el_registro_y_no_molesta_al_agente(tmp_path, caplog) -> None:
    video = tmp_path / "semana.mp4"
    video.write_bytes(b"video")
    servicio = VideoContributionService(
        review_service=ReservaQueAcepta(),
        extractor=ExtractorSinOjos([_foto(tmp_path, "frame_1.jpg", cara=0.6)]),
        fingerprint_service=StubFingerprintService(),
        settings=build_settings(tmp_path),
    )
    progreso = []

    with caplog.at_level(logging.WARNING):
        resultado = servicio.submit_video(video, session=_sesion(), progress_callback=progreso.append)

    assert "MediaPipe" in caplog.text
    assert not [p for p in progreso if "ojos" in p.message.lower()]
    assert resultado.a_la_reserva == 1


# -- el entorno del proyecto -------------------------------------------------


def test_el_modelo_esta_en_el_repositorio() -> None:
    modelo = VideoFrameExtractor.MODELO_DE_OJOS
    assert modelo.is_file(), f"falta {modelo}: sin el no hay filtro de ojos cerrados"
    assert modelo.stat().st_size > 1_000_000


def test_el_detector_real_carga_y_una_imagen_sin_cara_no_se_mide() -> None:
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    pytest.importorskip("mediapipe")
    extractor = VideoFrameExtractor()

    try:
        assert extractor._ojos_cerrados(cv2, np.full((480, 640, 3), 200, np.uint8)) is None  # noqa: SLF001
        assert extractor.detector_de_ojos_disponible is True
    finally:
        extractor._cerrar_detector_de_ojos()  # noqa: SLF001


def test_el_detector_se_cierra_al_acabar_cada_video(tmp_path) -> None:
    """Si lo cierra el recolector de basura, puede colgar la subida.

    El `__del__` de MediaPipe espera a un hilo; si salta dentro de un
    `ThreadPoolExecutor.submit`, los dos se esperan para siempre.
    """

    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    pytest.importorskip("mediapipe")
    video = tmp_path / "v.avi"
    escritor = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 120))
    for i in range(10):
        escritor.write(np.full((120, 160, 3), 60 + i * 10, np.uint8))
    escritor.release()
    extractor = VideoFrameExtractor()

    extractor.extract(video, tmp_path / "out", interval_seconds=0, max_frames=3, jpeg_quality=80)

    assert extractor._detector_de_ojos is None, "quedo abierto: lo cerraria el recolector"  # noqa: SLF001
    assert extractor.detector_de_ojos_disponible is True


def test_cada_foto_guardada_lleva_su_medida_de_ojos(tmp_path, monkeypatch) -> None:
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    video = tmp_path / "v.avi"
    escritor = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 120))
    for i in range(30):
        cuadro = np.full((120, 160, 3), 40 + i * 5, np.uint8)
        cv2.putText(cuadro, str(i), (40, 80), cv2.FONT_HERSHEY_SIMPLEX, 2, (255, 255, 255), 3)
        escritor.write(cuadro)
    escritor.release()
    monkeypatch.setattr(VideoFrameExtractor, "_ojos_cerrados", lambda self, cv2, frame: 0.8)

    fotos = VideoFrameExtractor().extract(
        video, tmp_path / "out", interval_seconds=0, max_frames=5, jpeg_quality=80
    )

    assert fotos and all(f.ojos_cerrados == 0.8 for f in fotos)
