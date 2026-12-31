"""Aprobar o rechazar un video entero, no foto a foto.

Un video de 10 s da ~280 fotos; con 45 agentes son ~12.700 a la semana. El
administrador mira unas muestras repartidas por el video y decide el lote.
"""

from __future__ import annotations

import pytest

from services.auth_context import AuthSession
from services.photo_review_service import PhotoReviewService, repartir_muestras
from tests.test_photo_review_service import (
    StubPhotosRepository,
    build_settings,
    make_candidate,
)

ADMIN = AuthSession(user_id="admin-1", email="admin@example.com", access_token="a", refresh_token="r")


class _Query:
    def __init__(self, table: str) -> None:
        self.table = table
        self.ops: list[tuple] = []

    def __getattr__(self, name):
        def record(*args, **kwargs):
            self.ops.append((name, args, kwargs))
            return self

        return record

    def op(self, name):
        return next((args for op, args, _ in self.ops if op == name), None)


class _Client:
    def table(self, name):
        return _Query(name)


class _Provider:
    """Responde a cada consulta con lo que devuelva `responder(query)`."""

    def __init__(self, responder) -> None:
        self.client = _Client()
        self.queries: list[_Query] = []
        self._responder = responder

    def execute(self, query, **_kwargs):
        self.queries.append(query)
        return self._responder(query)


def _service(tmp_path, provider) -> PhotoReviewService:
    return PhotoReviewService(
        client_provider=provider,
        photos_repository=StubPhotosRepository(),
        settings=build_settings(tmp_path),
    )


# -- muestras --------------------------------------------------------------


def test_las_muestras_cubren_el_video_de_punta_a_punta() -> None:
    filas = [{"id": f"c{i}", "frame_index": i} for i in reversed(range(300))]

    muestras = repartir_muestras(filas, 8)

    indices = [fila["frame_index"] for fila in muestras]
    assert len(indices) == 8
    assert indices[0] == 0 and indices[-1] == 299
    assert indices == sorted(indices)
    # Ningun hueco mayor que un octavo largo del video.
    assert max(b - a for a, b in zip(indices, indices[1:])) <= 300 // 7 + 1


def test_con_pocas_fotos_se_muestran_todas() -> None:
    filas = [{"id": f"c{i}", "frame_index": i} for i in range(5)]

    assert len(repartir_muestras(filas, 8)) == 5


# -- listar ----------------------------------------------------------------


def test_lista_un_video_por_lote_con_su_cuenta_y_su_agente(tmp_path) -> None:
    pendientes = [{"id": f"a{i}", "batch_id": "lote-a", "frame_index": i} for i in range(300)]
    pendientes += [{"id": f"b{i}", "batch_id": "lote-b", "frame_index": i} for i in range(20)]

    def responder(query: _Query):
        if query.table == "photo_candidates" and query.op("in_") is None:
            return pendientes
        if query.table == "photo_candidates":
            _, ids = query.op("in_")
            return [
                {**make_candidate(i, batch_id="lote-a" if i.startswith("a") else "lote-b").__dict__}
                for i in ids
            ]
        if query.table == "photo_ingest_batches":
            return [
                {"id": "lote-a", "user_id": "u-a", "created_at": "2026-11-17T10:00:00Z"},
                {"id": "lote-b", "user_id": "u-b", "created_at": "2026-11-15T10:00:00Z"},
            ]
        if query.table == "profiles":
            return [{"id": "u-a", "display_name": "Ana", "login_id": "ana"}, {"id": "u-b", "login_id": "beto"}]
        raise AssertionError(query.table)

    provider = _Provider(responder)
    videos = _service(tmp_path, provider).list_pending_videos()

    assert [v.batch.id for v in videos] == ["lote-b", "lote-a"]  # el mas antiguo primero
    assert [v.pending_count for v in videos] == [20, 300]
    assert [v.agent_name for v in videos] == ["beto", "Ana"]
    assert all(len(v.samples) == 8 for v in videos)
    # Ninguna consulta `in_` con mas de 40 ids: viajan en la URL.
    assert all(len(q.op("in_")[1]) <= 40 for q in provider.queries if q.op("in_"))


def test_sin_pendientes_no_hay_videos(tmp_path) -> None:
    provider = _Provider(lambda _q: [])

    assert _service(tmp_path, provider).list_pending_videos() == []


def test_si_fallan_los_nombres_la_lista_sale_igual(tmp_path) -> None:
    def responder(query: _Query):
        if query.table == "profiles":
            raise RuntimeError("sin permiso")
        if query.table == "photo_ingest_batches":
            return [{"id": "lote-a", "user_id": "12345678-abcd"}]
        if query.op("in_"):
            return [make_candidate("a0", batch_id="lote-a").__dict__]
        return [{"id": "a0", "batch_id": "lote-a", "frame_index": 0}]

    videos = _service(tmp_path, _Provider(responder)).list_pending_videos()

    assert videos[0].agent_name == "12345678"


# -- aprobar / rechazar ----------------------------------------------------


def _ids_responder(ids):
    def responder(query: _Query):
        if query.table == "photo_candidates":
            return [{"id": i} for i in ids]
        return [{}]

    return responder


def test_aprobar_un_video_aprueba_todas_sus_pendientes_y_lo_acepta(tmp_path, monkeypatch) -> None:
    provider = _Provider(_ids_responder(["c1", "c2", "c3"]))
    service = _service(tmp_path, provider)
    llamadas = []
    monkeypatch.setattr(
        service,
        "approve_candidates",
        lambda ids, **kwargs: llamadas.append(("aprobar", list(ids), kwargs["reviewer"])) or ids,
    )

    assert service.approve_video("lote-a", reviewer=ADMIN) == 3

    assert llamadas == [("aprobar", ["c1", "c2", "c3"], ADMIN)]
    actualizacion = provider.queries[-1]
    assert actualizacion.table == "photo_ingest_batches"
    assert actualizacion.op("update")[0]["status"] == "accepted"
    assert actualizacion.op("eq") == ("id", "lote-a")


def test_si_aprobar_falla_el_video_no_queda_aceptado(tmp_path, monkeypatch) -> None:
    provider = _Provider(_ids_responder(["c1"]))
    service = _service(tmp_path, provider)

    def falla(_ids, **_kwargs):
        raise RuntimeError("storage caido")

    monkeypatch.setattr(service, "approve_candidates", falla)

    with pytest.raises(RuntimeError):
        service.approve_video("lote-a", reviewer=ADMIN)

    assert not any(q.op("update") for q in provider.queries)


def test_rechazar_un_video_borra_sus_fotos_y_lo_marca_rechazado(tmp_path, monkeypatch) -> None:
    provider = _Provider(_ids_responder(["c1", "c2"]))
    service = _service(tmp_path, provider)
    llamadas = []
    monkeypatch.setattr(
        service,
        "reject_candidates",
        lambda ids, **kwargs: llamadas.append((list(ids), kwargs)) or ids,
    )

    assert service.reject_video("lote-a", reason="no es el agente", reviewer=ADMIN) == 2

    ids, kwargs = llamadas[0]
    assert ids == ["c1", "c2"]
    assert kwargs["delete_remote"] is True
    assert kwargs["reason"] == "no es el agente"
    cambios = provider.queries[-1].op("update")[0]
    # "rejected" es lo que AccessService lee para pedir un video nuevo.
    assert cambios["status"] == "rejected"
    assert cambios["error_message"] == "no es el agente"


def test_buscar_candidatas_por_id_va_en_tandas(tmp_path) -> None:
    provider = _Provider(lambda q: [{"id": i} for i in q.op("in_")[1]])
    service = _service(tmp_path, provider)

    encontradas = service._get_candidates_by_ids([f"c{i}" for i in range(300)])  # noqa: SLF001

    assert len(encontradas) == 300
    assert all(len(q.op("in_")[1]) <= 40 for q in provider.queries)
