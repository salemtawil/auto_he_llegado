from __future__ import annotations

import logging
import threading

from contextlib import suppress
from functools import wraps
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

from config.settings import Settings, get_settings
from core.enums import PhotoStatus
from core.models import PhotoCreate, PhotoUpdate
from services.auth_context import AuthSession, require_current_session
from services.photo_pool_policy_service import PhotoPoolPolicyService
from storage.photos_repository import PhotosRepository
from storage.supabase_client import SupabaseClientProvider


@dataclass(frozen=True)
class PhotoBatchRecord:
    id: str
    user_id: str
    week_start: str
    original_video_name: str
    frames_extracted: int
    candidates_uploaded: int
    approved_count: int
    rejected_count: int
    status: str
    error_message: str | None = None
    created_at: str | None = None
    video_sha256: str = ""
    video_size_bytes: int = 0
    video_duration_seconds: float = 0.0
    video_width: int = 0
    video_height: int = 0
    video_fingerprint: dict | None = None
    duplicate_score: float | None = None
    duplicate_of_batch_id: str | None = None
    delivery_provider: str = ""
    delivery_file_id: str = ""
    delivery_url: str = ""


@dataclass(frozen=True)
class PhotoCandidateRecord:
    id: str
    batch_id: str
    user_id: str
    storage_path: str
    original_name: str
    frame_index: int
    timestamp_seconds: float
    blur_score: float | None
    brightness_score: float | None
    status: str
    reviewed_by: str | None = None
    reviewed_at: str | None = None
    rejection_reason: str | None = None
    approved_photo_id: str | None = None
    created_at: str | None = None


@dataclass(frozen=True)
class PhotoReviewSnapshot:
    pending_count: int
    approved_count: int
    rejected_count: int
    batches: list[PhotoBatchRecord]
    candidates: list[PhotoCandidateRecord]


@dataclass(frozen=True)
class PendingVideoReview:
    """Un video con fotos pendientes, tal como lo ve quien lo aprueba."""

    batch: PhotoBatchRecord
    agent_name: str
    pending_count: int
    samples: list[PhotoCandidateRecord]


def repartir_muestras(filas: list[dict], cuantas: int) -> list[dict]:
    """`cuantas` filas repartidas a lo largo del video, primera y ultima incluidas.

    Las muestras son lo unico que el administrador mira antes de aprobar un
    video entero: si salen todas del mismo segundo no dicen nada del resto.
    """

    ordenadas = sorted(filas, key=lambda fila: int(fila.get("frame_index") or 0))
    total = len(ordenadas)
    cuantas = max(int(cuantas), 1)
    if total <= cuantas:
        return ordenadas
    if cuantas == 1:
        return [ordenadas[total // 2]]
    posiciones = sorted({round(i * (total - 1) / (cuantas - 1)) for i in range(cuantas)})
    return [ordenadas[posicion] for posicion in posiciones]


_LOGGER = logging.getLogger(__name__)


def _de_una_en_una(metodo):
    """Un doble clic lanzaba dos aprobaciones a la vez y la foto quedaba
    duplicada en la reserva. La segunda espera y ve que ya no esta pendiente."""

    @wraps(metodo)
    def envuelto(self, *args, **kwargs):
        with self._approval_lock:
            return metodo(self, *args, **kwargs)

    return envuelto


class PhotoReviewService:
    _APPROVE_CHUNK_SIZE = 25
    _IN_FILTER_CHUNK_SIZE = 40
    # De CLASE: el panel puede usar mas de una instancia del servicio.
    _approval_lock = threading.Lock()

    def __init__(
        self,
        client_provider: SupabaseClientProvider | None = None,
        photos_repository: PhotosRepository | None = None,
        pool_policy_service: PhotoPoolPolicyService | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._client_provider = client_provider or SupabaseClientProvider(self._settings)
        self._photos_repository = photos_repository or PhotosRepository(
            client_provider=self._client_provider,
            settings=self._settings,
        )
        self._pool_policy_service = pool_policy_service or PhotoPoolPolicyService(
            client_provider=self._client_provider,
            settings=self._settings,
        )
        self._batches_table = self._settings.supabase_photo_batches_table
        self._candidates_table = self._settings.supabase_photo_candidates_table
        self._thumbnail_dir = self._settings.local_data_dir / "review_thumbnails"
        self._thumbnail_dir.mkdir(parents=True, exist_ok=True)

    def create_batch(
        self,
        *,
        user_id: str,
        week_start: date,
        original_video_name: str,
        video_sha256: str | None = None,
        video_size_bytes: int | None = None,
        video_duration_seconds: float | None = None,
        video_width: int | None = None,
        video_height: int | None = None,
        video_fingerprint: dict | None = None,
        duplicate_score: float | None = None,
        duplicate_of_batch_id: str | None = None,
    ) -> PhotoBatchRecord:
        batch_id = str(uuid4())
        payload = {
            "id": batch_id,
            "user_id": user_id,
            "week_start": week_start.isoformat(),
            "original_video_name": original_video_name,
            "status": "processing",
        }
        optional_payload = {
            "video_sha256": video_sha256,
            "video_size_bytes": video_size_bytes,
            "video_duration_seconds": video_duration_seconds,
            "video_width": video_width,
            "video_height": video_height,
            "video_fingerprint": video_fingerprint,
            "duplicate_score": duplicate_score,
            "duplicate_of_batch_id": duplicate_of_batch_id,
        }
        payload.update(
            {
                key: value
                for key, value in optional_payload.items()
                if value is not None
            }
        )
        rows = self._client_provider.execute(
            self._client_provider.client.table(self._batches_table).insert(payload)
        )
        return self._batch_from_row(self._single(rows, "No se creo el lote de fotos."))

    def mark_batch_failed(self, batch_id: str, message: str) -> None:
        """La subida fallo por un motivo tecnico (no es un rechazo del admin).

        'failed' no le quita al agente un acceso vigente. Si el CHECK todavia
        no lo admite (sql/025 sin aplicar) se guarda 'rejected', como antes.
        """

        cambios = {"status": "failed", "error_message": message[:1000]}
        try:
            self._set_batch_status(batch_id, cambios)
        except Exception as exc:
            if "23514" not in str(exc):
                raise
            self._set_batch_status(batch_id, {**cambios, "status": "rejected"})

    def create_candidate(
        self,
        *,
        batch_id: str,
        user_id: str,
        storage_path: str,
        original_name: str,
        frame_index: int,
        timestamp_seconds: float,
        blur_score: float,
        brightness_score: float,
    ) -> PhotoCandidateRecord:
        return self.create_candidates(
            [
                {
                    "batch_id": batch_id,
                    "user_id": user_id,
                    "storage_path": storage_path,
                    "original_name": original_name,
                    "frame_index": frame_index,
                    "timestamp_seconds": timestamp_seconds,
                    "blur_score": blur_score,
                    "brightness_score": brightness_score,
                }
            ]
        )[0]

    def create_candidates(self, candidates: list[dict]) -> list[PhotoCandidateRecord]:
        payload = []
        for candidate in candidates:
            payload.append(
                {
                    "id": str(uuid4()),
                    "batch_id": candidate["batch_id"],
                    "user_id": candidate["user_id"],
                    "storage_path": candidate["storage_path"],
                    "original_name": candidate["original_name"],
                    "frame_index": candidate["frame_index"],
                    "timestamp_seconds": candidate["timestamp_seconds"],
                    "blur_score": candidate["blur_score"],
                    "brightness_score": candidate["brightness_score"],
                    "status": "pending",
                }
            )
        if not payload:
            return []
        rows = self._client_provider.execute(
            self._client_provider.client.table(self._candidates_table).insert(payload)
        )
        return [self._candidate_from_row(row) for row in rows]

    def registrar_fotos_de_video(self, batch_id: str, fotos: list[dict]) -> int:
        """Da de alta en la reserva fotos de video ya subidas a `available/`.

        Lo hace la funcion `registrar_fotos_de_video` del servidor
        (sql/024_fotos_de_video_directas.sql): un agente no puede escribir en
        `photos`, asi que la funcion comprueba que el lote es suyo y que cada
        archivo lo subio el, y solo entonces lo registra. Todo o nada.
        Devuelve cuantas registro.
        """

        if not fotos:
            return 0
        respuesta = self._client_provider.execute_response(
            self._client_provider.client.rpc(
                "registrar_fotos_de_video",
                {"p_batch_id": batch_id, "p_fotos": fotos},
            )
        )
        datos = getattr(respuesta, "data", 0)
        if isinstance(datos, list):
            datos = datos[0] if datos else 0
        if isinstance(datos, dict):
            datos = next(iter(datos.values()), 0)
        return int(datos or 0)

    def upload_candidate_binary(self, *, storage_path: str, content: bytes) -> None:
        self._client_provider.upload_binary(
            bucket_name=self._active_bucket(),
            storage_path=storage_path,
            content=content,
            content_type="image/jpeg",
        )

    def finish_batch(
        self,
        *,
        batch_id: str,
        frames_extracted: int,
        candidates_uploaded: int,
        delivery_provider: str | None = None,
        delivery_file_id: str | None = None,
        delivery_url: str | None = None,
        status: str = "pending_review",
    ) -> PhotoBatchRecord:
        payload = {
            "frames_extracted": frames_extracted,
            "candidates_uploaded": candidates_uploaded,
            "status": status,
            "updated_at": self._utcnow(),
        }
        if delivery_provider is not None:
            payload["delivery_provider"] = delivery_provider
        if delivery_file_id is not None:
            payload["delivery_file_id"] = delivery_file_id
        if delivery_url is not None:
            payload["delivery_url"] = delivery_url
        rows = self._client_provider.execute(
            self._client_provider.client.table(self._batches_table)
            .update(payload)
            .eq("id", batch_id)
        )
        return self._batch_from_row(self._single(rows, "No se actualizo el lote."))

    def list_video_fingerprint_candidates(
        self,
        *,
        user_id: str | None = None,
        limit: int = 300,
    ) -> list[dict]:
        query = (
            self._client_provider.client.table(self._batches_table)
            # `status` hace falta para no bloquear el reintento de un video
            # cuyo lote fallo. Antes el filtro de quien llama miraba
            # `delivery_file_id`, que esta consulta NUNCA pidio: el filtro
            # vaciaba la lista siempre y la deteccion de repetidos quedaba
            # muerta sin que nada se quejara.
            .select(
                "id,user_id,status,video_sha256,video_fingerprint,"
                "original_video_name,created_at"
            )
            .not_.is_("video_fingerprint", "null")
            .order("created_at", desc=True)
            .limit(max(int(limit), 1))
        )
        if user_id:
            query = query.eq("user_id", user_id)
        return [dict(row) for row in self._client_provider.execute(query)]

    def list_review_snapshot(
        self,
        *,
        status: str = "pending",
        limit: int | None = 300,
    ) -> PhotoReviewSnapshot:
        normalized_status = (status or "pending").strip().lower()
        candidates = self._list_candidates(normalized_status, limit=limit)
        batches = self._list_recent_batches()
        return PhotoReviewSnapshot(
            pending_count=self._count_candidates("pending"),
            approved_count=self._count_candidates("approved"),
            rejected_count=self._count_candidates("rejected") + self._count_candidates("deleted"),
            batches=batches,
            candidates=candidates,
        )

    def _list_candidates(
        self,
        normalized_status: str,
        *,
        limit: int | None,
    ) -> list[PhotoCandidateRecord]:
        page_size = 1000
        if limit is not None:
            limit = max(int(limit), 1)
            page_size = min(page_size, limit)

        candidates: list[PhotoCandidateRecord] = []
        offset = 0
        while True:
            end = offset + page_size - 1
            if limit is not None:
                remaining = limit - len(candidates)
                if remaining <= 0:
                    break
                end = offset + min(page_size, remaining) - 1

            query = (
                self._client_provider.client.table(self._candidates_table)
                .select("*")
                .order("created_at", desc=True)
            )
            if normalized_status != "all":
                query = query.eq("status", normalized_status)
            query = query.range(offset, end)

            rows = self._client_provider.execute(query)
            candidates.extend(self._candidate_from_row(row) for row in rows)
            if len(rows) < page_size:
                break
            offset += page_size
        return candidates

    @_de_una_en_una
    def approve_candidate(
        self,
        candidate_id: str,
        *,
        reviewer: AuthSession | None = None,
    ) -> PhotoCandidateRecord:
        reviewer = reviewer or require_current_session()
        candidate = self.get_candidate(candidate_id)
        if candidate.status == "approved":
            return candidate
        self._require_pending(candidate)
        # Un solo RPC para toda la operacion. Ademas de ahorrar dos viajes,
        # evita descargar de un bucket y subir a otro si el pool activo cambia
        # entre llamada y llamada.
        active_bucket = self._active_bucket()
        content = self._client_provider.download_binary(
            bucket_name=active_bucket,
            storage_path=candidate.storage_path,
        )
        # Se relee justo antes de copiar: otro administrador pudo adelantarse
        # mientras se descargaba.
        self._require_pending(self.get_candidate(candidate_id))
        photo_id = str(uuid4())
        storage_path = f"available/{photo_id}.jpg"
        self._client_provider.upload_binary(
            bucket_name=active_bucket,
            storage_path=storage_path,
            content=content,
            content_type="image/jpeg",
        )
        self._photos_repository.create(
            PhotoCreate(
                id=photo_id,
                original_filename=candidate.original_name,
                storage_path=storage_path,
                storage_bucket=active_bucket,
                status=PhotoStatus.AVAILABLE,
                source="reviewed_video_frame",
            )
        )
        rows = self._update_pending_candidates(
            [candidate.id],
            {
                "status": "approved",
                "reviewed_by": reviewer.user_id,
                "reviewed_at": self._utcnow(),
                "approved_photo_id": photo_id,
                "rejection_reason": None,
            },
        )
        if not rows:
            # Otro equipo la proceso entre la copia y este guardado: la foto
            # recien creada sobra.
            self._discard_duplicate_photo(photo_id, storage_path, active_bucket)
            raise RuntimeError("La foto candidata ya fue revisada; no se creo otra foto.")
        updated = rows[0]
        self._remove_candidate_storage(candidate)
        self._refresh_batch_counts(candidate.batch_id)
        return updated

    @_de_una_en_una
    def approve_candidates(
        self,
        candidate_ids: list[str],
        *,
        reviewer: AuthSession | None = None,
        progress_callback=None,
    ) -> list[PhotoCandidateRecord]:
        reviewer = reviewer or require_current_session()
        candidates = self._get_candidates_by_ids(candidate_ids)
        pending_candidates = [candidate for candidate in candidates if candidate.status == "pending"]
        total = len(pending_candidates)
        if total <= 0:
            return []

        updated_candidates: list[PhotoCandidateRecord] = []
        batch_ids: set[str] = set()
        processed_count = 0
        reviewed_at = self._utcnow()
        # _active_bucket() hace un RPC a Supabase. Estaba DENTRO del bucle y
        # dos veces por foto: aprobar 180 fotos eran 360 peticiones de mas.
        # Ademas, congelarlo aqui evita que el lote se parta en dos buckets si
        # otro administrador cambia el pool activo a media aprobacion.
        active_bucket = self._active_bucket()
        # En tandas pequenas y completas (mover, registrar, marcar): un corte a
        # medias solo afecta a la tanda en curso.
        for tanda in self._chunks(pending_candidates, self._APPROVE_CHUNK_SIZE):
            movidas: list[tuple[PhotoCandidateRecord, PhotoCreate]] = []
            try:
                for candidate in tanda:
                    photo_id = str(uuid4())
                    available_path = f"available/{photo_id}.jpg"
                    self._client_provider.move_file(
                        bucket_name=active_bucket,
                        from_path=self._normalize_storage_path(candidate.storage_path),
                        to_path=available_path,
                    )
                    movidas.append(
                        (
                            candidate,
                            PhotoCreate(
                                id=photo_id,
                                original_filename=candidate.original_name,
                                storage_path=available_path,
                                storage_bucket=active_bucket,
                                status=PhotoStatus.AVAILABLE,
                                source="reviewed_video_frame",
                            ),
                        )
                    )
                    batch_ids.add(candidate.batch_id)
                    processed_count += 1
                    if callable(progress_callback):
                        progress_callback(processed_count, total)
            except Exception:
                # Las ya movidas se registran antes de propagar: si no, el
                # archivo queda en `available/` sin fila.
                self._register_approved(movidas, reviewer, reviewed_at)
                self._refresh_many_batch_counts(batch_ids)
                raise
            updated_candidates.extend(self._register_approved(movidas, reviewer, reviewed_at))
        self._refresh_many_batch_counts(batch_ids)
        return updated_candidates

    def _register_approved(
        self,
        movidas: list[tuple[PhotoCandidateRecord, PhotoCreate]],
        reviewer: AuthSession,
        reviewed_at: str,
    ) -> list[PhotoCandidateRecord]:
        if not movidas:
            return []
        try:
            self._photos_repository.bulk_create([photo for _candidate, photo in movidas])
        except Exception:
            # Sin fila, "Limpiar huerfanas" borraria estos archivos: vuelven a
            # su sitio y las candidatas siguen pendientes.
            for candidate, photo in movidas:
                with suppress(Exception):
                    self._client_provider.move_file(
                        bucket_name=photo.storage_bucket,
                        from_path=photo.storage_path,
                        to_path=self._normalize_storage_path(candidate.storage_path),
                    )
            raise
        updated: list[PhotoCandidateRecord] = []
        # `approved_photo_id` es distinto en cada una: un UPDATE por id. Un
        # upsert parcial no sirve (columnas NOT NULL y politica de INSERT).
        for candidate, photo in movidas:
            updated.extend(
                self._update_pending_candidates(
                    [candidate.id],
                    {
                        "status": "approved",
                        "reviewed_by": reviewer.user_id,
                        "reviewed_at": reviewed_at,
                        "approved_photo_id": photo.id,
                        "rejection_reason": None,
                    },
                )
            )
        return updated

    def reject_candidate(
        self,
        candidate_id: str,
        *,
        reason: str = "",
        delete_remote: bool = True,
        reviewer: AuthSession | None = None,
    ) -> PhotoCandidateRecord:
        reviewer = reviewer or require_current_session()
        candidate = self.get_candidate(candidate_id)
        if delete_remote:
            self._remove_candidate_storage(candidate)
        updated = self._update_candidate(
            candidate.id,
            {
                "status": "deleted" if delete_remote else "rejected",
                "reviewed_by": reviewer.user_id,
                "reviewed_at": self._utcnow(),
                "rejection_reason": reason.strip() or "rechazada por revision",
            },
        )
        self._refresh_batch_counts(candidate.batch_id)
        return updated

    def reject_candidates(
        self,
        candidate_ids: list[str],
        *,
        reason: str = "",
        delete_remote: bool = True,
        reviewer: AuthSession | None = None,
        progress_callback=None,
    ) -> list[PhotoCandidateRecord]:
        reviewer = reviewer or require_current_session()
        candidates = self._get_candidates_by_ids(candidate_ids)
        pending_candidates = [candidate for candidate in candidates if candidate.status == "pending"]
        total = len(pending_candidates)
        if total <= 0:
            return []

        payload = {
            "status": "deleted" if delete_remote else "rejected",
            "reviewed_by": reviewer.user_id,
            "reviewed_at": self._utcnow(),
            "rejection_reason": reason.strip() or "rechazada por revision",
        }
        # Un RPC, no uno por trozo.
        delete_bucket = self._active_bucket() if delete_remote else ""
        updated_candidates: list[PhotoCandidateRecord] = []
        batch_ids: set[str] = set()
        processed_count = 0
        # Borrar y marcar por tandas: un corte no deja cientos de archivos
        # borrados con sus candidatas aun pendientes. Los ids viajan en la URL.
        for tanda in self._chunks(pending_candidates, self._IN_FILTER_CHUNK_SIZE):
            storage_paths = [
                self._normalize_storage_path(candidate.storage_path)
                for candidate in tanda
                if candidate.storage_path
            ]
            if delete_remote and storage_paths:
                removed = self._client_provider.remove_files(
                    bucket_name=delete_bucket,
                    storage_paths=storage_paths,
                )
                if removed is not None and len(removed) < len(storage_paths):
                    _LOGGER.warning(
                        "Storage no confirmo el borrado de %s archivo(s) rechazados.",
                        len(storage_paths) - len(removed),
                    )
            updated_candidates.extend(
                self._update_pending_candidates([candidate.id for candidate in tanda], payload)
            )
            for candidate in tanda:
                batch_ids.add(candidate.batch_id)
                processed_count += 1
                if callable(progress_callback):
                    progress_callback(processed_count, total)
        self._refresh_many_batch_counts(batch_ids)
        return updated_candidates

    # -- revision por video ---------------------------------------------
    #
    # Un video de 10 s da ~280 fotos; con 45 agentes son ~12.700 a la semana.
    # Aprobarlas una a una no es viable. Lo que el administrador de verdad
    # comprueba -que la cara es la del agente, que no es un video de una
    # pantalla- se ve en unas pocas fotos repartidas por el video. Lo movido
    # ya lo tira el extractor.

    MUESTRAS_POR_VIDEO = 8

    def list_pending_videos(self, *, muestras: int | None = None) -> list[PendingVideoReview]:
        """Los videos con fotos pendientes, el mas antiguo primero."""

        cuantas = self.MUESTRAS_POR_VIDEO if muestras is None else int(muestras)
        por_lote: dict[str, list[dict]] = {}
        for fila in self._pending_candidate_index():
            batch_id = str(fila.get("batch_id") or "")
            if batch_id:
                por_lote.setdefault(batch_id, []).append(fila)
        if not por_lote:
            return []

        lotes = self._get_batches_by_ids(list(por_lote))
        nombres = self._agent_names({lote.user_id for lote in lotes})
        muestras_por_lote = {
            batch_id: [str(fila.get("id")) for fila in repartir_muestras(filas, cuantas)]
            for batch_id, filas in por_lote.items()
        }
        todas = self._get_candidates_by_ids(
            [candidate_id for ids in muestras_por_lote.values() for candidate_id in ids]
        )
        por_id = {candidata.id: candidata for candidata in todas}

        videos = [
            PendingVideoReview(
                batch=lote,
                agent_name=nombres.get(lote.user_id) or lote.user_id[:8],
                pending_count=len(por_lote[lote.id]),
                samples=[por_id[i] for i in muestras_por_lote[lote.id] if i in por_id],
            )
            for lote in lotes
        ]
        return sorted(videos, key=lambda video: video.batch.created_at or "")

    def approve_video(
        self,
        batch_id: str,
        *,
        reviewer: AuthSession | None = None,
        progress_callback=None,
    ) -> int:
        """Aprueba TODAS las fotos pendientes del video y lo da por aceptado."""

        reviewer = reviewer or require_current_session()
        candidate_ids = self._pending_ids_of_batch(batch_id)
        aprobadas = self.approve_candidates(
            candidate_ids, reviewer=reviewer, progress_callback=progress_callback
        )
        # Despues de aprobar, no antes: si aprobar falla a medias, el lote
        # sigue en pending_review y vuelve a salir en la lista.
        self._set_batch_status(batch_id, {"status": "accepted", "error_message": None})
        return len(aprobadas)

    def reject_video(
        self,
        batch_id: str,
        *,
        reason: str = "",
        reviewer: AuthSession | None = None,
        progress_callback=None,
    ) -> int:
        """Borra las fotos pendientes del video y lo marca rechazado.

        Rechazado es lo mismo que "Rechazar video" en el panel de usuarios: el
        agente pierde el acceso hasta que suba otro video.
        """

        reviewer = reviewer or require_current_session()
        motivo = reason.strip() or "video rechazado en revision"
        candidate_ids = self._pending_ids_of_batch(batch_id)
        borradas = self.reject_candidates(
            candidate_ids,
            reason=motivo,
            delete_remote=True,
            reviewer=reviewer,
            progress_callback=progress_callback,
        )
        self._set_batch_status(batch_id, {"status": "rejected", "error_message": motivo[:1000]})
        return len(borradas)

    def _pending_candidate_index(self) -> list[dict]:
        """id, lote y fotograma de TODAS las pendientes, sin nada mas.

        Son miles de filas, por eso solo tres columnas y en paginas.
        """

        filas: list[dict] = []
        page_size = 1000
        offset = 0
        while True:
            rows = self._client_provider.execute(
                self._client_provider.client.table(self._candidates_table)
                .select("id,batch_id,frame_index")
                .eq("status", "pending")
                .order("id")
                .range(offset, offset + page_size - 1)
            )
            filas.extend(rows)
            if len(rows) < page_size:
                return filas
            offset += page_size

    def _pending_ids_of_batch(self, batch_id: str) -> list[str]:
        ids: list[str] = []
        page_size = 1000
        offset = 0
        while True:
            rows = self._client_provider.execute(
                self._client_provider.client.table(self._candidates_table)
                .select("id")
                .eq("batch_id", batch_id)
                .eq("status", "pending")
                .order("id")
                .range(offset, offset + page_size - 1)
            )
            ids.extend(str(row.get("id")) for row in rows if row.get("id"))
            if len(rows) < page_size:
                return ids
            offset += page_size

    def _get_batches_by_ids(self, batch_ids: list[str]) -> list[PhotoBatchRecord]:
        lotes: list[PhotoBatchRecord] = []
        for chunk in self._chunks(batch_ids, self._IN_FILTER_CHUNK_SIZE):
            rows = self._client_provider.execute(
                self._client_provider.client.table(self._batches_table)
                .select("*")
                .in_("id", chunk)
            )
            lotes.extend(self._batch_from_row(row) for row in rows)
        return lotes

    def _agent_names(self, user_ids: set[str]) -> dict[str, str]:
        """Nombre visible de cada agente. Sin nombre no se rompe nada."""

        nombres: dict[str, str] = {}
        ids = sorted(i for i in user_ids if i)
        try:
            for chunk in self._chunks(ids, self._IN_FILTER_CHUNK_SIZE):
                rows = self._client_provider.execute(
                    self._client_provider.client.table(self._settings.supabase_profiles_table)
                    .select("id,login_id,display_name")
                    .in_("id", chunk)
                )
                for row in rows:
                    nombre = str(row.get("display_name") or "").strip() or str(
                        row.get("login_id") or ""
                    ).strip()
                    if nombre:
                        nombres[str(row.get("id"))] = nombre
        except Exception:
            _LOGGER.warning("No se pudieron leer los nombres de los agentes", exc_info=True)
        return nombres

    def _set_batch_status(self, batch_id: str, changes: dict) -> None:
        payload = dict(changes)
        payload["updated_at"] = self._utcnow()
        self._client_provider.execute(
            self._client_provider.client.table(self._batches_table)
            .update(payload)
            .eq("id", batch_id)
        )

    def _remove_candidate_storage(self, candidate: PhotoCandidateRecord) -> None:
        if not candidate.storage_path:
            return
        try:
            storage_path = self._normalize_storage_path(candidate.storage_path)
            removed = self._client_provider.remove_file(
                bucket_name=self._active_bucket(),
                storage_path=storage_path,
            )
            if removed is not None and storage_path not in removed:
                _LOGGER.warning(
                    "Storage no confirmo el borrado del archivo del candidato %s", candidate.id
                )
        except Exception as exc:  # noqa: BLE001
            # No se propaga a proposito: es limpieza de un archivo que ya no
            # hace falta y no debe tumbar la operacion del operador. Pero antes
            # se tragaba en silencio con un `pass`, asi que un bucket mal
            # configurado dejaba basura sin que nadie se enterase nunca.
            _LOGGER.warning(
                "No se pudo borrar el archivo del candidato %s: %s",
                getattr(candidate, "id", "?"),
                exc,
            )

    def get_candidate(self, candidate_id: str) -> PhotoCandidateRecord:
        rows = self._client_provider.execute(
            self._client_provider.client.table(self._candidates_table)
            .select("*")
            .eq("id", candidate_id)
            .limit(1)
        )
        return self._candidate_from_row(self._single(rows, "Foto candidata no encontrada."))

    def _get_candidates_by_ids(self, candidate_ids: list[str]) -> list[PhotoCandidateRecord]:
        normalized_ids = []
        seen = set()
        for candidate_id in candidate_ids:
            normalized = str(candidate_id or "").strip()
            if normalized and normalized not in seen:
                normalized_ids.append(normalized)
                seen.add(normalized)
        if not normalized_ids:
            return []
        # Los ids de `in_` viajan en la URL: 300 UUID son ~11.000 caracteres,
        # y aprobar un video entero son ~300. En tandas, como en el panel de
        # usuarios.
        rows: list[dict] = []
        for chunk in self._chunks(normalized_ids, self._IN_FILTER_CHUNK_SIZE):
            rows.extend(
                self._client_provider.execute(
                    self._client_provider.client.table(self._candidates_table)
                    .select("*")
                    .in_("id", chunk)
                )
            )
        records_by_id = {str(row.get("id") or ""): self._candidate_from_row(row) for row in rows}
        return [records_by_id[candidate_id] for candidate_id in normalized_ids if candidate_id in records_by_id]

    def get_thumbnail_path(self, candidate: PhotoCandidateRecord, *, max_size: int = 220) -> Path:
        thumbnail_path = self._thumbnail_dir / f"{candidate.id}.png"
        if thumbnail_path.exists():
            return thumbnail_path
        content = self._client_provider.download_binary(
            bucket_name=self._active_bucket(),
            storage_path=candidate.storage_path,
        )
        try:
            import cv2
            import numpy as np
        except Exception as exc:
            raise RuntimeError("OpenCV no esta instalado para crear miniaturas.") from exc
        image = cv2.imdecode(np.frombuffer(content, dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("No se pudo leer la foto candidata.")
        height, width = image.shape[:2]
        scale = min(max_size / max(width, 1), max_size / max(height, 1), 1.0)
        resized = cv2.resize(image, (max(int(width * scale), 1), max(int(height * scale), 1)))
        # `cv2.imwrite` falla sin error si la ruta tiene tildes (Windows).
        ok, encoded = cv2.imencode(".png", resized)
        if not ok:
            raise ValueError("No se pudo crear la miniatura.")
        thumbnail_path.write_bytes(encoded.tobytes())
        return thumbnail_path

    @staticmethod
    def _normalize_storage_path(storage_path: str) -> str:
        return str(storage_path or "").strip().replace("\\", "/").lstrip("/")

    def _active_bucket(self) -> str:
        return self._pool_policy_service.get_policy().bucket

    def _list_recent_batches(self, limit: int = 20) -> list[PhotoBatchRecord]:
        rows = self._client_provider.execute(
            self._client_provider.client.table(self._batches_table)
            .select("*")
            .order("created_at", desc=True)
            .limit(max(int(limit), 1))
        )
        return [self._batch_from_row(row) for row in rows]

    def _count_candidates(self, status: str) -> int:
        response = self._client_provider.execute_response(
            self._client_provider.client.table(self._candidates_table)
            .select("id", count="exact")
            .eq("status", status)
        )
        return int(getattr(response, "count", 0) or 0)

    def _refresh_batch_counts(self, batch_id: str) -> None:
        candidates = self._client_provider.execute(
            self._client_provider.client.table(self._candidates_table)
            .select("status")
            .eq("batch_id", batch_id)
        )
        approved = sum(1 for item in candidates if item.get("status") == "approved")
        rejected = sum(1 for item in candidates if item.get("status") in {"rejected", "deleted"})
        pending = sum(1 for item in candidates if item.get("status") == "pending")
        current_status = self._get_batch_status(batch_id)
        if current_status in {"accepted", "rejected", "failed"}:
            status = current_status
        elif pending > 0:
            status = "pending_review"
        else:
            status = "reviewed"
        self._client_provider.execute(
            self._client_provider.client.table(self._batches_table)
            .update(
                {
                    "approved_count": approved,
                    "rejected_count": rejected,
                    "status": status,
                    "updated_at": self._utcnow(),
                }
            )
            .eq("id", batch_id)
        )

    def _refresh_many_batch_counts(self, batch_ids: set[str]) -> None:
        for batch_id in sorted(batch_ids):
            if batch_id:
                self._refresh_batch_counts(batch_id)

    def _update_pending_candidates(
        self, candidate_ids: list[str], payload: dict
    ) -> list[PhotoCandidateRecord]:
        """UPDATE solo de las que siguen pendientes; devuelve las que cambio."""

        query = self._client_provider.client.table(self._candidates_table).update(
            {**payload, "updated_at": self._utcnow()}
        )
        if len(candidate_ids) == 1:
            query = query.eq("id", candidate_ids[0])
        else:
            query = query.in_("id", candidate_ids)
        rows = self._client_provider.execute(query.eq("status", "pending"))
        return [self._candidate_from_row(row) for row in rows]

    @staticmethod
    def _require_pending(candidate: PhotoCandidateRecord) -> None:
        if candidate.status != "pending":
            raise RuntimeError(
                f"La foto candidata ya no esta pendiente (estado: {candidate.status})."
            )

    def _discard_duplicate_photo(self, photo_id: str, storage_path: str, bucket: str) -> None:
        with suppress(Exception):
            self._photos_repository.update(photo_id, PhotoUpdate(status=PhotoStatus.DISCARDED))
        with suppress(Exception):
            self._client_provider.remove_file(bucket_name=bucket, storage_path=storage_path)

    @staticmethod
    def _chunks(items: list, size: int):
        normalized_size = max(int(size), 1)
        for index in range(0, len(items), normalized_size):
            yield items[index : index + normalized_size]

    def _get_batch_status(self, batch_id: str) -> str:
        rows = self._client_provider.execute(
            self._client_provider.client.table(self._batches_table)
            .select("status")
            .eq("id", batch_id)
            .limit(1)
        )
        if not rows:
            return ""
        return str(rows[0].get("status") or "")

    def _update_candidate(self, candidate_id: str, payload: dict) -> PhotoCandidateRecord:
        payload = dict(payload)
        payload["updated_at"] = self._utcnow()
        rows = self._client_provider.execute(
            self._client_provider.client.table(self._candidates_table)
            .update(payload)
            .eq("id", candidate_id)
        )
        return self._candidate_from_row(self._single(rows, "No se actualizo la foto candidata."))

    @staticmethod
    def _single(rows: list[dict], message: str) -> dict:
        if not rows:
            raise RuntimeError(message)
        return dict(rows[0])

    @staticmethod
    def _batch_from_row(row: dict) -> PhotoBatchRecord:
        return PhotoBatchRecord(
            id=str(row.get("id") or ""),
            user_id=str(row.get("user_id") or ""),
            week_start=str(row.get("week_start") or ""),
            original_video_name=str(row.get("original_video_name") or ""),
            frames_extracted=int(row.get("frames_extracted") or 0),
            candidates_uploaded=int(row.get("candidates_uploaded") or 0),
            approved_count=int(row.get("approved_count") or 0),
            rejected_count=int(row.get("rejected_count") or 0),
            status=str(row.get("status") or ""),
            error_message=row.get("error_message"),
            created_at=str(row.get("created_at") or "") or None,
            video_sha256=str(row.get("video_sha256") or ""),
            video_size_bytes=int(row.get("video_size_bytes") or 0),
            video_duration_seconds=float(row.get("video_duration_seconds") or 0.0),
            video_width=int(row.get("video_width") or 0),
            video_height=int(row.get("video_height") or 0),
            video_fingerprint=row.get("video_fingerprint") if isinstance(row.get("video_fingerprint"), dict) else None,
            duplicate_score=None if row.get("duplicate_score") is None else float(row.get("duplicate_score")),
            duplicate_of_batch_id=row.get("duplicate_of_batch_id"),
            delivery_provider=str(row.get("delivery_provider") or ""),
            delivery_file_id=str(row.get("delivery_file_id") or ""),
            delivery_url=str(row.get("delivery_url") or ""),
        )

    @staticmethod
    def _candidate_from_row(row: dict) -> PhotoCandidateRecord:
        return PhotoCandidateRecord(
            id=str(row.get("id") or ""),
            batch_id=str(row.get("batch_id") or ""),
            user_id=str(row.get("user_id") or ""),
            storage_path=str(row.get("storage_path") or ""),
            original_name=str(row.get("original_name") or ""),
            frame_index=int(row.get("frame_index") or 0),
            timestamp_seconds=float(row.get("timestamp_seconds") or 0.0),
            blur_score=None if row.get("blur_score") is None else float(row.get("blur_score")),
            brightness_score=None if row.get("brightness_score") is None else float(row.get("brightness_score")),
            status=str(row.get("status") or ""),
            reviewed_by=row.get("reviewed_by"),
            reviewed_at=str(row.get("reviewed_at") or "") or None,
            rejection_reason=row.get("rejection_reason"),
            approved_photo_id=row.get("approved_photo_id"),
            created_at=str(row.get("created_at") or "") or None,
        )

    @staticmethod
    def _utcnow() -> str:
        return datetime.now(timezone.utc).isoformat()
