from __future__ import annotations

from pathlib import Path

from config.settings import Settings
from core.enums import PhotoStatus
from services.auth_context import AuthSession
from services.photo_review_service import PhotoCandidateRecord, PhotoReviewService


def build_settings(tmp_path: Path) -> Settings:
    return Settings(
        app_name="test-app",
        app_env="test",
        log_level="INFO",
        project_root=tmp_path,
        local_data_dir=tmp_path / "local_data",
        supabase_url="https://example.supabase.co",
        supabase_key="test-key",
        supabase_storage_bucket="photo-pool",
        supabase_photos_table="photos",
        supabase_process_logs_table="process_logs",
        supabase_photo_batches_table="photo_ingest_batches",
        supabase_photo_candidates_table="photo_candidates",
        supabase_profiles_table="profiles",
        supabase_timeout_seconds=30,
        admin_access_password="secret",
        weekly_min_approved_photos=20,
        video_frame_interval_seconds=0.0,
        video_max_candidate_frames=300,
        video_jpeg_quality=88,
        chrome_executable_path=None,
    )


class RecordingUpdate:
    """Un `update(...)` de postgrest con sus filtros."""

    def __init__(self) -> None:
        self.payload = None
        self.filters: dict = {}

    def update(self, payload):
        self.payload = payload
        return self

    def eq(self, column, value):
        self.filters[column] = value
        return self

    def in_(self, column, values):
        self.filters[column] = list(values)
        return self


class StubClientProvider:
    def __init__(self) -> None:
        self.moves = []
        self.removes = []
        self.updates: list[RecordingUpdate] = []
        self.client = self

    def table(self, _name):
        return RecordingUpdate()

    def execute(self, query):
        self.updates.append(query)
        ids = query.filters["id"]
        ids = ids if isinstance(ids, list) else [ids]
        return [{"id": i, **query.payload} for i in ids]

    def move_file(self, *, bucket_name: str, from_path: str, to_path: str) -> None:
        self.moves.append((bucket_name, from_path, to_path))

    def remove_files(self, *, bucket_name: str, storage_paths: list[str]) -> list[str]:
        self.removes.append((bucket_name, tuple(storage_paths)))
        return list(storage_paths)


class StubPhotosRepository:
    def __init__(self) -> None:
        self.bulk_created = []

    def bulk_create(self, photos):
        self.bulk_created.append(list(photos))
        return []


def make_candidate(candidate_id: str, *, batch_id: str = "batch-1") -> PhotoCandidateRecord:
    return PhotoCandidateRecord(
        id=candidate_id,
        batch_id=batch_id,
        user_id="user-1",
        storage_path=f"candidates/user-1/{batch_id}/{candidate_id}.jpg",
        original_name=f"{candidate_id}.jpg",
        frame_index=1,
        timestamp_seconds=1.0,
        blur_score=50.0,
        brightness_score=120.0,
        status="pending",
    )


def test_fingerprint_candidates_query_compares_contra_todos_los_lotes(tmp_path) -> None:
    """Decision del responsable (2026-10-16): se compara contra TODOS los lotes.

    Esta prueba pedia antes filtrar por `delivery_file_id`, para comparar solo
    contra lotes ya entregados. El servicio nunca tuvo ese filtro, asi que la
    prueba fallaba desde que se escribio.

    Se decidio mantener el comportamiento actual, que es el mas estricto: un
    video subido una vez cuenta como duplicado aunque su lote se quedara a
    medias. La alternativa habria dejado al agente volver a subir ese video.
    """
    class RecordingQuery:
        def __init__(self) -> None:
            self.calls = []

        @property
        def not_(self):
            return self

        def __getattr__(self, name):
            def record(*args, **kwargs):
                self.calls.append((name, args, kwargs))
                return self

            return record

    class RecordingProvider:
        def __init__(self) -> None:
            self.query = RecordingQuery()
            self.client = self

        def table(self, _name):
            return self.query

        def execute(self, _query):
            return []

    provider = RecordingProvider()
    service = PhotoReviewService(
        client_provider=provider,
        photos_repository=StubPhotosRepository(),
        settings=build_settings(tmp_path),
    )

    assert service.list_video_fingerprint_candidates() == []

    nombres = [llamada[0] for llamada in provider.query.calls]
    argumentos = [llamada[1] for llamada in provider.query.calls]

    # Solo se exige tener huella: nada de filtrar por entrega.
    assert ("video_fingerprint", "null") in argumentos
    assert not any(
        "delivery_file_id" in str(args) for args in argumentos
    ), "comparar solo contra entregados fue descartado a proposito"

    # Y lo que si tiene que seguir haciendo: ordenar, limitar y pedir el campo.
    assert "order" in nombres and "limit" in nombres and "select" in nombres


def test_approve_candidates_moves_storage_and_bulk_creates_photos(tmp_path, monkeypatch) -> None:
    client_provider = StubClientProvider()
    repository = StubPhotosRepository()
    service = PhotoReviewService(
        client_provider=client_provider,
        photos_repository=repository,
        settings=build_settings(tmp_path),
    )
    candidates = [make_candidate("candidate-1"), make_candidate("candidate-2")]
    refreshed_batches = []
    monkeypatch.setattr(service, "_get_candidates_by_ids", lambda _ids: candidates)
    monkeypatch.setattr(service, "_refresh_many_batch_counts", lambda batch_ids: refreshed_batches.extend(batch_ids))

    service.approve_candidates(
        ["candidate-1", "candidate-2"],
        reviewer=AuthSession(user_id="admin-1", email="admin@example.com", access_token="a", refresh_token="r"),
    )

    assert [move[0] for move in client_provider.moves] == ["photo-pool", "photo-pool"]
    assert client_provider.moves[0][1] == "candidates/user-1/batch-1/candidate-1.jpg"
    assert client_provider.moves[0][2].startswith("available/")
    assert len(repository.bulk_created) == 1
    assert [photo.status for photo in repository.bulk_created[0]] == [PhotoStatus.AVAILABLE, PhotoStatus.AVAILABLE]
    # UPDATE por id (approved_photo_id cambia), solo sobre las aun pendientes.
    assert [u.filters["id"] for u in client_provider.updates] == ["candidate-1", "candidate-2"]
    assert all(u.filters["status"] == "pending" for u in client_provider.updates)
    assert [u.payload["status"] for u in client_provider.updates] == ["approved", "approved"]
    assert [u.payload["approved_photo_id"] for u in client_provider.updates] == [
        photo.id for photo in repository.bulk_created[0]
    ]
    assert refreshed_batches == ["batch-1"]


def test_reject_candidates_removes_storage_in_bulk_and_updates_candidates(tmp_path, monkeypatch) -> None:
    client_provider = StubClientProvider()
    service = PhotoReviewService(
        client_provider=client_provider,
        photos_repository=StubPhotosRepository(),
        settings=build_settings(tmp_path),
    )
    candidates = [make_candidate("candidate-1"), make_candidate("candidate-2")]
    refreshed_batches = []
    monkeypatch.setattr(service, "_get_candidates_by_ids", lambda _ids: candidates)
    monkeypatch.setattr(service, "_refresh_many_batch_counts", lambda batch_ids: refreshed_batches.extend(batch_ids))

    service.reject_candidates(
        ["candidate-1", "candidate-2"],
        reviewer=AuthSession(user_id="admin-1", email="admin@example.com", access_token="a", refresh_token="r"),
    )

    assert client_provider.removes == [
        (
            "photo-pool",
            (
                "candidates/user-1/batch-1/candidate-1.jpg",
                "candidates/user-1/batch-1/candidate-2.jpg",
            ),
        )
    ]
    assert [u.filters["id"] for u in client_provider.updates] == [["candidate-1", "candidate-2"]]
    assert client_provider.updates[0].payload["status"] == "deleted"
    assert refreshed_batches == ["batch-1"]
