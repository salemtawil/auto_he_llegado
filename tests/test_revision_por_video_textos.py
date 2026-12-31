"""Lo que dice la tarjeta de cada video. Funciones puras: corren en Windows."""

from __future__ import annotations

import pytest

pytest.importorskip("customtkinter")

from services.photo_review_service import PendingVideoReview, PhotoBatchRecord  # noqa: E402
from tests.test_photo_review_service import make_candidate  # noqa: E402
from ui.main_app.photo_review_panel import describir_video, resumen_de_videos  # noqa: E402


def _video(*, pendientes: int, muestras: int, nombre: str = "Ana", duracion: float = 12.6):
    lote = PhotoBatchRecord(
        id="lote-a",
        user_id="u-a",
        week_start="",
        original_video_name="video.mp4",
        frames_extracted=pendientes,
        candidates_uploaded=pendientes,
        approved_count=0,
        rejected_count=0,
        status="pending_review",
        created_at="not-a-date",
        video_duration_seconds=duracion,
    )
    return PendingVideoReview(
        batch=lote,
        agent_name=nombre,
        pending_count=pendientes,
        samples=[make_candidate(f"c{i}") for i in range(muestras)],
    )


def test_la_tarjeta_dice_de_quien_es_y_cuantas_fotos_aprueba() -> None:
    titulo, detalle = describir_video(_video(pendientes=283, muestras=8))

    assert titulo == "Ana"
    assert "283 fotos pendientes" in detalle
    assert "13 s de video" in detalle
    assert "muestra de 8" in detalle


def test_si_se_ven_todas_no_dice_muestra() -> None:
    _, detalle = describir_video(_video(pendientes=5, muestras=5))

    assert "muestra" not in detalle


def test_una_fecha_rara_no_rompe_la_tarjeta() -> None:
    _, detalle = describir_video(_video(pendientes=5, muestras=5))

    assert "subido" not in detalle


def test_sin_nombre_no_queda_vacio() -> None:
    titulo, _ = describir_video(_video(pendientes=5, muestras=5, nombre=""))

    assert titulo == "Agente sin nombre"


def test_resumen() -> None:
    assert resumen_de_videos([]) == "Sin videos"
    assert resumen_de_videos([_video(pendientes=1, muestras=1)]) == "1 video"
    assert resumen_de_videos([_video(pendientes=1, muestras=1)] * 3) == "3 videos"
