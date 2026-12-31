from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.enums import PhotoStatus
from core.validators import (
    validate_image_path,
    validate_non_empty_string,
    validate_optional_string,
)


class DomainModel(BaseModel):
    model_config = ConfigDict(use_enum_values=True, populate_by_name=True)


class PhotoCreate(DomainModel):
    id: str | None = None
    original_filename: str = Field(alias="original_name")
    storage_path: str = Field(alias="file_path")
    status: PhotoStatus = PhotoStatus.PENDING
    storage_bucket: str | None = None
    source: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    error_message: str | None = None

    @field_validator("original_filename")
    @classmethod
    def _validate_original_filename(cls, value: str) -> str:
        return validate_non_empty_string(value, "original_filename")

    @field_validator("storage_path")
    @classmethod
    def _validate_storage_path(cls, value: str) -> str:
        return validate_image_path(value, "storage_path")

    @field_validator("storage_bucket", "source", "error_message")
    @classmethod
    def _validate_optional_text(cls, value: str | None) -> str | None:
        return validate_optional_string(value, "optional_text")


class PhotoRecord(PhotoCreate):
    id: str
    reserved_at: datetime | None = None
    consumed_at: datetime | None = None
    reserved_by_process_id: str | None = None
    storage_deleted_at: datetime | None = None
    cleanup_reason: str | None = None
    cleanup_error: str | None = None
    cleaned_by: str | None = None
    created_at: datetime | None = None


class PhotoUpdate(DomainModel):
    status: PhotoStatus | None = None
    storage_path: str | None = Field(default=None, alias="file_path")
    storage_bucket: str | None = None
    reserved_at: datetime | None = None
    consumed_at: datetime | None = None
    reserved_by_process_id: str | None = None
    error_message: str | None = None
    storage_deleted_at: datetime | None = None
    cleanup_reason: str | None = None
    cleanup_error: str | None = None
    cleaned_by: str | None = None

    @field_validator("storage_path")
    @classmethod
    def _validate_optional_storage_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_image_path(value, "storage_path")

    @field_validator(
        "reserved_by_process_id",
        "error_message",
        "storage_bucket",
        "cleanup_reason",
        "cleanup_error",
        "cleaned_by",
    )
    @classmethod
    def _validate_optional_text(cls, value: str | None) -> str | None:
        return validate_optional_string(value, "optional_text")


class PhotoCleanupAudit(DomainModel):
    available_count: int = 0
    reserved_count: int = 0
    consumed_count: int = 0
    discarded_count: int = 0
    consumed_pending_storage_cleanup: int = 0
    consumed_cleanable_pending_storage_cleanup: int = 0
    stale_reserved_pending_storage_cleanup: int = 0
    stale_reserved_cleanable_pending_storage_cleanup: int = 0
    storage_cleaned_count: int = 0
    consumed_storage_cleaned_count: int = 0
    stale_reserved_storage_cleaned_count: int = 0
    cleanup_error_count: int = 0
    db_error_after_storage_delete_count: int = 0
    older_than_hours: int = 2


class PhotoCleanupResult(DomainModel):
    action: str
    older_than_hours: int | None = None
    limit: int = 100
    dry_run: bool = False
    matched_count: int = 0
    deleted_count: int = 0
    error_count: int = 0
    skipped_count: int = 0
    processed_count: int = 0
    reconciled_count: int = 0
    failed_count: int = 0
    remaining_count: int | None = None
    stop_reason: str | None = None
    recent_errors: list[str] = Field(default_factory=list)
    last_error: str | None = None
    items: list[dict[str, Any]] = Field(default_factory=list)


class PhotoCleanupBatchProgress(DomainModel):
    kind: str
    batch_size: int = 100
    total_initial: int = 0
    pending_current: int = 0
    processed_count: int = 0
    deleted_count: int = 0
    error_count: int = 0
    skipped_count: int = 0
    batch_index: int = 0
    last_batch_matched: int = 0
    last_batch_deleted: int = 0
    last_batch_errors: int = 0
    last_batch_skipped: int = 0
    is_complete: bool = False
    is_cancelled: bool = False
    stop_reason: str | None = None
    elapsed_seconds: float = 0.0
    photos_per_minute: float = 0.0


class StorageFolderUsage(DomainModel):
    bucket_name: str
    top_folder: str
    object_count: int = 0
    total_bytes: int = 0


class StorageHealthSnapshot(DomainModel):
    bucket_names: list[str] = Field(default_factory=list)
    active_photo_count: int = 0
    sampled_file_count: int = 0
    average_file_size_bytes: int = 0
    estimated_used_bytes: int = 0
    configured_limit_bytes: int | None = None
    estimated_available_bytes: int | None = None
    estimated_capacity_photos: int | None = None
    estimated_remaining_photos: int | None = None
    status: str = "unknown"
    note: str = ""
    folder_usage: list[StorageFolderUsage] = Field(default_factory=list)


class ProcessLogCreate(DomainModel):
    started_at: datetime | None = None
    finished_at: datetime | None = None
    site: str
    action: str
    phone: str
    agent_name: str
    device_name: str
    station_name: str
    block_price: str
    block_time: str
    final_status: str
    phase: str
    page_message: str | None = None
    error_message: str | None = None
    created_at: datetime | None = None

    @field_validator(
        "site",
        "action",
        "phone",
        "agent_name",
        "device_name",
        "station_name",
        "block_price",
        "block_time",
        "final_status",
        "phase",
    )
    @classmethod
    def _validate_required_text(cls, value: str, info) -> str:
        return validate_non_empty_string(value, info.field_name or "field")

    @field_validator("page_message", "error_message")
    @classmethod
    def _validate_optional_text(cls, value: str | None) -> str | None:
        return validate_optional_string(value, "optional_text")


class ProcessLogRecord(ProcessLogCreate):
    id: int


class ProcessLogUpdate(DomainModel):
    started_at: datetime | None = None
    finished_at: datetime | None = None
    site: str | None = None
    action: str | None = None
    phone: str | None = None
    agent_name: str | None = None
    device_name: str | None = None
    station_name: str | None = None
    block_price: str | None = None
    block_time: str | None = None
    final_status: str | None = None
    phase: str | None = None
    page_message: str | None = None
    error_message: str | None = None
    created_at: datetime | None = None

    @field_validator(
        "site",
        "action",
        "phone",
        "agent_name",
        "device_name",
        "station_name",
        "block_price",
        "block_time",
        "final_status",
        "phase",
        "page_message",
        "error_message",
    )
    @classmethod
    def _validate_optional_text(cls, value: str | None) -> str | None:
        return validate_optional_string(value, "optional_text")


class UploadItemResult(DomainModel):
    source_path: str
    original_filename: str
    photo_id: str | None = None
    storage_path: str | None = None
    # Bucket de destino congelado para el lote; permite contar resultados y
    # revertir en el bucket correcto aunque cambie el pool activo.
    storage_bucket: str | None = None
    success: bool
    message: str
    processing_status: str = "Pendiente"
    storage_uploaded: bool = False
    storage_error: str | None = None
    database_inserted: bool = False
    database_error: str | None = None
    local_cleanup_message: str | None = None
    local_cleanup_error: str | None = None
    local_file_deleted: bool = False
    failed_file_path: str | None = None


class UploadBatchProgress(DomainModel):
    total_files: int = 0
    processed_count: int = 0
    success_count: int = 0
    pending_count: int = 0
    failed_count: int = 0
    current_index: int = 0
    status_text: str = "Listo para cargar."
    current_file: str | None = None
    current_file_status: str | None = None
    result: UploadItemResult | None = None


class LocalConfig(DomainModel):
    agent_name: str = "Agente Local"
    agent_name_confirmed: bool = False
    flow_engine: str = "traditional"
    # Version de las automatizaciones: "v1" son las de siempre, "v2" las
    # optimizadas. Por defecto v1: la v2 solo se usa si se elige a proposito.
    automation_version: str = "v1"
    # Por defecto el navegador se cierra al terminar. Dejarlo abierto es util
    # para revisar como quedo la pagina, pero Playwright mantiene vivo el
    # proceso aunque se cierre la ventana, asi que como valor de fabrica
    # garantizaba que cada agente acumulase navegadores hasta quedarse sin RAM.
    keep_browser_open: bool = False
    page_timeout_seconds: int = 180
    action_timeout_seconds: int = 180
    paripe_block_wait_seconds: int = 300
    max_selfie_retries: int = 10
    # Se conserva por compatibilidad con los ajustes ya guardados, pero YA NO
    # capa nada: los cuatro paneles estan siempre disponibles y tener uno
    # corriendo no inhabilita a los demas. Lo que el equipo aguanta comodo se
    # sigue estimando en `config/machine_profile.py`, pero solo para decirlo.
    max_concurrent_processes: int = 4
    # Cuantos paneles quiere VER el agente. No capa cuantos procesos puede
    # lanzar -eso son los paneles que haya-, solo cuantas tarjetas se dibujan:
    # con uno o dos, cada una respira y la ventana cabe en pantallas chicas.
    visible_process_slots: int = 4
    # Tamano del navegador de la automatizacion y zoom, en porcentaje. El zoom
    # se aplica con --force-device-scale-factor, asi que al 63% cabe mas
    # pagina en una ventana mas chica: es lo que permite tener la app y el
    # navegador a la vista a la vez en pantallas pequenas.
    browser_window_width: int = 1440
    browser_window_height: int = 960
    browser_zoom_percent: int = 100
    # Firma del equipo con el que se calcularon los valores de arriba. Si al
    # arrancar no coincide con la del equipo actual, se recalculan: asi un
    # config copiado de otra maquina no le impone sus limites a esta.
    hardware_signature: str = ""
    hardware_profile: str = ""
    last_result_filter: str = "general"
    theme_mode: str = "light"
    # Sonido al terminar bien un proceso. Claves en ui/shared/sonido.py.
    success_sound: str = "exitosocha"
    # Volumen de ese sonido, de 0 (mudo) a 100.
    success_sound_volume: int = 100


class ProcessExecutionRequest(DomainModel):
    process_id: str | None = None
    slot_id: str | None = None
    page_name: str
    action_name: str
    phone_number: str
    password: str
    agent_name: str
    execution_mode: str = "traditional"
    owner_selfie_enabled: bool = False
    owner_selfie_path: str | None = None
    # Diagnostico: graba el DOM en cada paso y deja un archivo al terminar.
    # Solo lo enciende un admin desde su panel, porque cada captura cuesta un
    # evaluate sobre la pagina real.
    debug_enabled: bool = False

    @field_validator("slot_id", "owner_selfie_path")
    @classmethod
    def _validate_optional_request_text(cls, value: str | None) -> str | None:
        return validate_optional_string(value, "optional_text")


class ProcessExecutionResult(DomainModel):
    process_id: str | None = None
    process_log_id: int | None = None
    page_name: str
    action_name: str
    phone_number: str
    agent_name: str = "N/A"
    execution_mode: str = "normal"
    success: bool
    message: str
    final_status: str = "failed"
    phase: str = "unknown"
    station_name: str = "N/A"
    block_price: str = "N/A"
    block_time: str = "N/A"
    block_duration: str = "N/A"
    selfie_retry_count: int = 0
    deepfakescore_retries: int = 0
    deepfakescore_activated: bool = False
    completed_at: datetime | None = None


class ReservedPhoto(DomainModel):
    photo_id: str
    storage_path: str
    local_path: str
    original_filename: str
    storage_bucket: str = ""
    reserved_by_process_id: str | None = None


class SiteExecutionResult(DomainModel):
    success: bool
    message: str
    final_status: str
    phase: str
    station_name: str = "N/A"
    block_price: str = "N/A"
    block_time: str = "N/A"
    block_duration: str = "N/A"
    selfie_retry_count: int = 0
    deepfakescore_retries: int = 0
    deepfakescore_activated: bool = False
    reserved_photo_id: str | None = None


class LastResultSnapshot(DomainModel):
    completed_at: datetime | None = None
    phone_number: str
    agent_name: str = "N/A"
    station_name: str = "N/A"
    block_price: str = "N/A"
    block_duration: str = "N/A"
    action_name: str
    deepfakescore_retries: int = 0
    final_status: str = "failed"
    site_name: str
    success: bool
    message: str
