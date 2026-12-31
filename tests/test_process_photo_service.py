from pathlib import Path

import pytest

from config.settings import Settings
from core.enums import PhotoStatus
from core.exceptions import RepositoryError
from services.process_photo_service import ProcessPhotoService


class StubPhotoRecord:
    def __init__(
        self,
        *,
        photo_id: str,
        original_filename: str = "sample.jpg",
        storage_path: str = "available/sample.jpg",
        storage_bucket: str | None = None,
    ) -> None:
        self.id = photo_id
        self.original_filename = original_filename
        self.storage_path = storage_path
        self.storage_bucket = storage_bucket
        self.reserved_by_process_id = None


class StubPhotosRepository:
    def __init__(self, records=None) -> None:
        self.records = records or [StubPhotoRecord(photo_id="550e8400-e29b-41d4-a716-446655440000")]
        self.claim_calls = []
        self.update_calls = []
        self.validate_atomic_claim_support_calls = 0

    def validate_atomic_claim_support(self, *, active_bucket=None):
        self.validate_atomic_claim_support_calls += 1
        return None

    def claim_available(self, *, process_id=None, active_bucket=None):
        self.claim_calls.append(process_id)
        if not self.records:
            raise AssertionError("No stub photo records available.")
        return self.records.pop(0)

    def update(self, photo_id, changes):
        self.update_calls.append((photo_id, changes))
        return StubPhotoRecord(photo_id=photo_id)


class StubClientProvider:
    def __init__(self, *, download_error=None) -> None:
        self.download_error = download_error
        self.download_calls = []
        self.remove_calls = []
        self.reset_calls = 0

    def download_binary(self, *, bucket_name, storage_path):
        self.download_calls.append((bucket_name, storage_path))
        if self.download_error is not None:
            raise self.download_error
        return b"jpg-data"

    def remove_file(self, *, bucket_name, storage_path):
        self.remove_calls.append((bucket_name, storage_path))
        return [storage_path]

    def reset_client(self) -> None:
        self.reset_calls += 1


class StubTempFileService:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.deleted = []

    def create_photo_copy(self, *, content: bytes, original_filename: str) -> Path:
        path = self.tmp_path / original_filename
        path.write_bytes(content)
        return path

    def delete_file(self, path_value) -> None:
        path = Path(path_value)
        self.deleted.append(str(path))
        if path.exists():
            path.unlink()


def build_settings(
    tmp_path: Path,
    *,
    storage_bucket: str = "photo-pool",
    legacy_storage_buckets: tuple[str, ...] = (),
) -> Settings:
    return Settings(
        app_name="test-app",
        app_env="test",
        log_level="INFO",
        project_root=tmp_path,
        local_data_dir=tmp_path / "local_data",
        supabase_url="https://example.supabase.co",
        supabase_key="test-key",
        supabase_storage_bucket=storage_bucket,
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
        supabase_legacy_storage_buckets=legacy_storage_buckets,
    )


def test_reserve_photo_marks_reserved_downloads_and_creates_local_copy(tmp_path) -> None:
    repository = StubPhotosRepository()
    client_provider = StubClientProvider()
    temp_file_service = StubTempFileService(tmp_path)
    service = ProcessPhotoService(
        photos_repository=repository,
        client_provider=client_provider,
        temp_file_service=temp_file_service,
        settings=build_settings(tmp_path),
    )

    reserved = service.reserve_photo()

    assert reserved.photo_id == "550e8400-e29b-41d4-a716-446655440000"
    assert Path(reserved.local_path).exists() is True
    assert repository.validate_atomic_claim_support_calls == 1
    assert repository.claim_calls == [None]
    assert client_provider.download_calls == [("photo-pool", "available/sample.jpg")]


class FlakyValidationRepository(StubPhotosRepository):
    def __init__(self, validation_outcomes) -> None:
        super().__init__()
        self.validation_outcomes = list(validation_outcomes)

    def validate_atomic_claim_support(self, *, active_bucket=None):
        self.validate_atomic_claim_support_calls += 1
        outcome = self.validation_outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return None


def test_validate_atomic_reservation_retries_with_fresh_client_after_transient_error(tmp_path) -> None:
    repository = FlakyValidationRepository(
        [
            RepositoryError("Supabase operation failed: {'message': 'JWT expired', 'code': 'PGRST303'}"),
            None,
        ]
    )
    client_provider = StubClientProvider()
    service = ProcessPhotoService(
        photos_repository=repository,
        client_provider=client_provider,
        temp_file_service=StubTempFileService(tmp_path),
        settings=build_settings(tmp_path),
    )

    service.validate_atomic_reservation_support()

    assert repository.validate_atomic_claim_support_calls == 2
    assert client_provider.reset_calls == 1


def test_validate_atomic_reservation_keeps_migration_message_for_missing_rpc(tmp_path) -> None:
    repository = FlakyValidationRepository(
        [
            RepositoryError(
                "Supabase operation failed: {'code': 'PGRST202', "
                "'message': 'Could not find the function public.claim_available_photo in the schema cache'}"
            ),
        ]
    )
    client_provider = StubClientProvider()
    service = ProcessPhotoService(
        photos_repository=repository,
        client_provider=client_provider,
        temp_file_service=StubTempFileService(tmp_path),
        settings=build_settings(tmp_path),
    )

    try:
        service.validate_atomic_reservation_support()
    except RuntimeError as exc:
        assert (
            str(exc)
            == "Falta aplicar la migracion sql/016_repair_strict_photo_claim_rpc.sql en Supabase."
        )
    else:
        raise AssertionError("Expected missing RPC validation to raise.")

    assert repository.validate_atomic_claim_support_calls == 1
    assert client_provider.reset_calls == 0


def test_reserve_photo_releases_record_if_download_fails_temporarily(tmp_path) -> None:
    repository = StubPhotosRepository()
    service = ProcessPhotoService(
        photos_repository=repository,
        client_provider=StubClientProvider(download_error=RuntimeError("storage down")),
        temp_file_service=StubTempFileService(tmp_path),
        settings=build_settings(tmp_path),
    )

    try:
        service.reserve_photo()
    except RuntimeError as exc:
        assert str(exc) == "storage down"
    else:
        raise AssertionError("Expected reserve_photo to raise when download fails.")

    assert repository.claim_calls == [None]
    assert repository.validate_atomic_claim_support_calls == 1
    assert repository.update_calls[0][1].status == PhotoStatus.AVAILABLE


class SequencedClientProvider:
    def __init__(self, outcomes) -> None:
        self.outcomes = list(outcomes)
        self.download_calls = []
        self.remove_calls = []

    def download_binary(self, *, bucket_name, storage_path):
        self.download_calls.append((bucket_name, storage_path))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def remove_file(self, *, bucket_name, storage_path):
        self.remove_calls.append((bucket_name, storage_path))
        return [storage_path]


def test_reserve_photo_discards_missing_storage_and_tries_next_photo(tmp_path) -> None:
    missing = StubPhotoRecord(
        photo_id="550e8400-e29b-41d4-a716-446655440000",
        storage_path="available/missing.jpg",
    )
    usable = StubPhotoRecord(
        photo_id="550e8400-e29b-41d4-a716-446655440001",
        storage_path="available/usable.jpg",
    )
    repository = StubPhotosRepository(records=[missing, usable])
    client_provider = SequencedClientProvider(
        [
            RuntimeError("{'statusCode': 404, 'error': not_found, 'message': Object not found}"),
            b"jpg-data",
        ]
    )
    service = ProcessPhotoService(
        photos_repository=repository,
        client_provider=client_provider,
        temp_file_service=StubTempFileService(tmp_path),
        settings=build_settings(tmp_path),
    )

    reserved = service.reserve_photo(process_id="process-1")

    assert reserved.photo_id == "550e8400-e29b-41d4-a716-446655440001"
    assert repository.claim_calls == ["process-1", "process-1"]
    assert client_provider.download_calls == [
        ("photo-pool", "available/missing.jpg"),
        ("photo-pool", "available/usable.jpg"),
    ]
    assert repository.update_calls[0][0] == "550e8400-e29b-41d4-a716-446655440000"
    assert repository.update_calls[0][1].status == PhotoStatus.DISCARDED
    assert repository.update_calls[0][1].cleanup_reason == "missing_storage_on_reservation"


def test_reserve_photo_discards_supabase_download_not_found_message_and_tries_next_photo(tmp_path) -> None:
    missing = StubPhotoRecord(
        photo_id="550e8400-e29b-41d4-a716-446655440000",
        storage_path="available/622c3b68-b365-4b87-8876-406816009a37.jpg",
    )
    usable = StubPhotoRecord(
        photo_id="550e8400-e29b-41d4-a716-446655440001",
        storage_path="available/usable.jpg",
    )
    repository = StubPhotosRepository(records=[missing, usable])
    client_provider = SequencedClientProvider(
        [
            RuntimeError(
                "Failed to download file from Supabase Storage "
                "(available/622c3b68-b365-4b87-8876-406816009a37.jpg): "
                "{'statusCode': 404, 'error': not_found, 'message': Object not found}"
            ),
            b"jpg-data",
        ]
    )
    service = ProcessPhotoService(
        photos_repository=repository,
        client_provider=client_provider,
        temp_file_service=StubTempFileService(tmp_path),
        settings=build_settings(tmp_path),
    )

    reserved = service.reserve_photo(process_id="process-1")

    assert reserved.photo_id == "550e8400-e29b-41d4-a716-446655440001"
    assert repository.claim_calls == ["process-1", "process-1"]
    assert repository.update_calls[0][0] == "550e8400-e29b-41d4-a716-446655440000"
    assert repository.update_calls[0][1].status == PhotoStatus.DISCARDED


class BucketFallbackClientProvider:
    def __init__(self) -> None:
        self.download_calls = []
        self.remove_calls = []

    def download_binary(self, *, bucket_name, storage_path):
        self.download_calls.append((bucket_name, storage_path))
        if bucket_name == "photos":
            raise RuntimeError("{'statusCode': 404, 'error': not_found, 'message': Object not found}")
        return b"jpg-data"

    def remove_file(self, *, bucket_name, storage_path):
        self.remove_calls.append((bucket_name, storage_path))
        return [storage_path]


class PreferredBucketClientProvider:
    def __init__(self) -> None:
        self.download_calls = []
        self.remove_calls = []

    def download_binary(self, *, bucket_name, storage_path):
        self.download_calls.append((bucket_name, storage_path))
        return b"jpg-data"

    def remove_file(self, *, bucket_name, storage_path):
        self.remove_calls.append((bucket_name, storage_path))
        return [storage_path]


def test_reserve_photo_downloads_from_legacy_bucket_when_current_bucket_misses(tmp_path) -> None:
    repository = StubPhotosRepository()
    client_provider = BucketFallbackClientProvider()
    service = ProcessPhotoService(
        photos_repository=repository,
        client_provider=client_provider,
        temp_file_service=StubTempFileService(tmp_path),
        settings=build_settings(
            tmp_path,
            storage_bucket="photos",
            legacy_storage_buckets=("photo-pool",),
        ),
    )

    reserved = service.reserve_photo()

    assert reserved.photo_id == "550e8400-e29b-41d4-a716-446655440000"
    assert client_provider.download_calls == [
        ("photos", "available/sample.jpg"),
        ("photo-pool", "available/sample.jpg"),
    ]
    assert repository.update_calls == []


def test_reserve_photo_uses_record_storage_bucket_before_current_bucket(tmp_path) -> None:
    repository = StubPhotosRepository(
        records=[
            StubPhotoRecord(
                photo_id="550e8400-e29b-41d4-a716-446655440000",
                storage_bucket="photos",
            )
        ]
    )
    client_provider = PreferredBucketClientProvider()
    service = ProcessPhotoService(
        photos_repository=repository,
        client_provider=client_provider,
        temp_file_service=StubTempFileService(tmp_path),
        settings=build_settings(
            tmp_path,
            storage_bucket="photo-pool",
            legacy_storage_buckets=("photos",),
        ),
    )

    reserved = service.reserve_photo()

    assert reserved.photo_id == "550e8400-e29b-41d4-a716-446655440000"
    assert client_provider.download_calls == [("photos", "available/sample.jpg")]


def test_consumed_legacy_bucket_photo_is_removed_from_bucket_it_came_from(tmp_path) -> None:
    repository = StubPhotosRepository()
    client_provider = BucketFallbackClientProvider()
    service = ProcessPhotoService(
        photos_repository=repository,
        client_provider=client_provider,
        temp_file_service=StubTempFileService(tmp_path),
        settings=build_settings(
            tmp_path,
            storage_bucket="photos",
            legacy_storage_buckets=("photo-pool",),
        ),
    )

    reserved = service.reserve_photo()
    service.consume_photo(reserved.photo_id)

    assert client_provider.remove_calls == [("photo-pool", "available/sample.jpg")]
    assert repository.update_calls[0][0] == reserved.photo_id
    assert repository.update_calls[0][1].status == PhotoStatus.CONSUMED
    assert repository.update_calls[0][1].cleanup_reason == "consumed_after_use"
    assert repository.update_calls[0][1].storage_deleted_at is not None


def test_reserve_photo_deletes_the_temp_copy_when_bookkeeping_fails(tmp_path, monkeypatch) -> None:
    """Regression: the local JPEG was written before the bookkeeping calls and
    stayed in local_data/temp_photos forever when one of them raised."""

    repository = StubPhotosRepository()
    client_provider = StubClientProvider()
    temp_file_service = StubTempFileService(tmp_path)
    service = ProcessPhotoService(
        photos_repository=repository,
        client_provider=client_provider,
        temp_file_service=temp_file_service,
        settings=build_settings(tmp_path),
    )

    def explode(*_args, **_kwargs):
        raise RuntimeError("no se pudo registrar el origen de la foto")

    monkeypatch.setattr(
        "services.process_photo_service.record_photo_source", explode
    )

    with pytest.raises(RuntimeError):
        service.reserve_photo()

    assert temp_file_service.deleted, "the temp copy must be removed on the error path"
    assert not any(Path(path).exists() for path in temp_file_service.deleted)
    # the reservation is released too, so the pool row does not stay RESERVED
    assert repository.update_calls[0][1].status == PhotoStatus.AVAILABLE
