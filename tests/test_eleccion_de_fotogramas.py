"""Que fotogramas salen de un video, una vez medidos.

`_elegir` es logica pura sobre mediciones: no necesita OpenCV ni pantalla, asi
que estas pruebas corren tambien en Windows.
"""

from __future__ import annotations

from services.video_frame_extractor import VideoFrameExtractor, _Medicion


def _m(indice: int, *, nitidez: float, cara: float = 0.6) -> _Medicion:
    return _Medicion(
        frame_index=indice,
        timestamp_seconds=indice / 30,
        blur_score=nitidez,
        brightness_score=120.0,
        face_score=cara,
    )


def _elegir(mediciones, *, max_frames: int = 300):
    return VideoFrameExtractor()._elegir(  # noqa: SLF001
        mediciones,
        max_frames=max_frames,
        umbral_cara=0.07,
        min_blur_score=30.0,
        min_brightness=35.0,
        max_brightness=230.0,
    )


def test_los_movidos_se_tiran_comparando_con_su_propio_video() -> None:
    # Mediana 40, como el video real de 720p: el movido (14) sale. El de 28
    # lo sigue tirando el umbral fijo de 30, que solo actua si queda algo.
    mediciones = [_m(i, nitidez=40.0) for i in range(20)]
    mediciones += [_m(100, nitidez=14.0), _m(101, nitidez=28.0)]

    indices = {m.frame_index for m in _elegir(mediciones)}

    assert 100 not in indices
    assert len(indices) == 20  # el de 28 tampoco pasa el umbral fijo de 30


def test_un_video_entero_blando_no_se_queda_sin_fotos() -> None:
    # Todo por debajo del umbral fijo: no se tira el video, se compara con
    # su mediana.
    mediciones = [_m(i, nitidez=20.0) for i in range(10)] + [_m(50, nitidez=5.0)]

    indices = {m.frame_index for m in _elegir(mediciones)}

    assert indices == set(range(10))


def test_un_video_nitido_no_pierde_nada() -> None:
    # El de Lafavorita: el minimo (57) es 0,67x la mediana. No se tira nada.
    mediciones = [_m(i, nitidez=57.0 + i) for i in range(60)]

    assert len(_elegir(mediciones)) == 60


def test_con_mas_fotogramas_que_el_tope_se_reparten_por_todo_el_video() -> None:
    # Las caras grandes estan todas al principio; antes salian solo esas.
    mediciones = [_m(i, nitidez=50.0, cara=0.8 if i < 100 else 0.6) for i in range(1000)]

    elegidas = _elegir(mediciones, max_frames=10)

    assert len(elegidas) == 10
    indices = [m.frame_index for m in elegidas]
    assert indices == sorted(indices)
    # Una por cada decima parte del video.
    assert [i // 100 for i in indices] == list(range(10))


def test_de_cada_tramo_sale_el_mas_nitido() -> None:
    mediciones = [_m(i, nitidez=50.0 + (10 if i % 4 == 2 else 0)) for i in range(40)]

    elegidas = _elegir(mediciones, max_frames=10)

    assert [m.frame_index % 4 for m in elegidas] == [2] * 10


def test_la_cara_sigue_siendo_la_condicion() -> None:
    mediciones = [_m(i, nitidez=200.0, cara=0.0) for i in range(10)]
    mediciones += [_m(100 + i, nitidez=40.0) for i in range(5)]

    indices = {m.frame_index for m in _elegir(mediciones)}

    assert indices == set(range(100, 105))
