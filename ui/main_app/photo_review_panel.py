from __future__ import annotations

import contextlib

import threading
import tkinter as tk
from datetime import datetime

import customtkinter as ctk

from services.photo_review_service import (
    PendingVideoReview,
    PhotoCandidateRecord,
    PhotoReviewService,
    PhotoReviewSnapshot,
)
from ui.shared.dialogs import confirm_destructive_action
from ui.shared.errors import safe_error_summary
from ui.theme import (
    ACCENT,
    ON_ACCENT,
    ACCENT_HOVER,
    BORDER,
    CARD_ALT_BG,
    CARD_BG,
    ERROR,
    NEUTRAL_BUTTON,
    NEUTRAL_BUTTON_HOVER,
    SUCCESS,
    TEXT_MUTED,
    TEXT_PRIMARY,
    WARNING,
)


def _fecha_corta(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        momento = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return ""
    if momento.tzinfo is not None:
        momento = momento.astimezone()
    return momento.strftime("%d/%m %H:%M")


def describir_video(video: PendingVideoReview) -> tuple[str, str]:
    """(titulo, detalle) de la tarjeta de un video.

    Fuera de la clase a proposito: las pruebas de interfaz no corren en
    Windows, y esto si se puede probar alli.
    """

    titulo = video.agent_name or "Agente sin nombre"
    partes = []
    fecha = _fecha_corta(video.batch.created_at)
    if fecha:
        partes.append(f"subido {fecha}")
    if video.batch.video_duration_seconds:
        partes.append(f"{video.batch.video_duration_seconds:.0f} s de video")
    partes.append(f"{video.pending_count} fotos pendientes")
    if len(video.samples) < video.pending_count:
        partes.append(f"muestra de {len(video.samples)}")
    return titulo, " · ".join(partes)


def resumen_de_videos(videos: list[PendingVideoReview]) -> str:
    if not videos:
        return "Sin videos"
    return "1 video" if len(videos) == 1 else f"{len(videos)} videos"


class PhotoReviewPanel(ctk.CTkFrame):
    STATUS_OPTIONS = ["pending", "approved", "rejected", "deleted", "all"]
    DISPLAY_BATCH_SIZE = 180
    MODO_VIDEO = "Por video"
    MODO_FOTO = "Por foto"
    DESCRIPCIONES = {
        MODO_VIDEO: "Mira las muestras de cada video y aprueba o rechaza todas sus fotos de una vez.",
        MODO_FOTO: "Aprueba las fotos que pasan al pool o elimina las que no sirven.",
    }
    TAMANO_MUESTRA = 120

    def __init__(
        self,
        master,
        *,
        review_service: PhotoReviewService | None = None,
        **kwargs,
    ) -> None:
        super().__init__(master, fg_color="transparent", **kwargs)
        self._review_service = review_service or PhotoReviewService()
        self._snapshot: PhotoReviewSnapshot | None = None
        self._cards_by_id: dict[str, ctk.CTkFrame] = {}
        self._selection_vars: dict[str, tk.BooleanVar] = {}
        self._images: list[tk.PhotoImage] = []
        self._selected_candidate_ids: set[str] = set()
        self._is_loading = False
        self._render_generation = 0
        self._display_limit = self.DISPLAY_BATCH_SIZE
        self._rendered_candidates: list[PhotoCandidateRecord] = []
        self._modo = self.MODO_VIDEO
        self._sample_labels: dict[str, ctk.CTkLabel] = {}
        self._video_buttons: list[ctk.CTkButton] = []
        # Acciones en marcha: una foto suelta, o una masiva (lote o video).
        self._busy_ids: set[str] = set()
        self._bulk_running = False
        self._card_controls: dict[str, tuple] = {}

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)
        self._build_header()
        self._build_summary()
        self._build_grid()
        self.refresh()

    def _build_header(self) -> None:
        header = ctk.CTkFrame(
            self,
            fg_color=CARD_BG,
            corner_radius=18,
            border_width=1,
            border_color=BORDER,
        )
        header.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        header.grid_columnconfigure(0, weight=1)
        header.grid_columnconfigure(1, weight=0)
        header.grid_columnconfigure(2, weight=0)
        header.grid_columnconfigure(3, weight=0)

        ctk.CTkLabel(
            header,
            text="Revision de fotos",
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, padx=(16, 12), pady=(14, 4), sticky="w")

        self.description_label = ctk.CTkLabel(
            header,
            text=self.DESCRIPCIONES[self.MODO_VIDEO],
            text_color=TEXT_MUTED,
            justify="left",
        )
        self.description_label.grid(row=1, column=0, padx=(16, 12), pady=(0, 14), sticky="w")

        self.mode_selector = ctk.CTkSegmentedButton(
            header,
            values=[self.MODO_VIDEO, self.MODO_FOTO],
            command=self._cambiar_modo,
        )
        self.mode_selector.set(self.MODO_VIDEO)
        self.mode_selector.grid(row=0, column=1, rowspan=2, padx=(12, 8), pady=14, sticky="e")

        self.status_menu = ctk.CTkOptionMenu(
            header,
            values=self.STATUS_OPTIONS,
            command=lambda _value: self._reset_filter_and_refresh(),
            width=140,
        )
        self.status_menu.set("pending")
        self.status_menu.grid(row=0, column=2, rowspan=2, padx=(8, 8), pady=14, sticky="e")

        self.refresh_button = ctk.CTkButton(
            header,
            text="Refrescar",
            command=self.refresh,
            height=36,
            corner_radius=12,
            fg_color=NEUTRAL_BUTTON,
            hover_color=NEUTRAL_BUTTON_HOVER,
            text_color=TEXT_PRIMARY,
        )
        self.refresh_button.grid(row=0, column=3, rowspan=2, padx=(8, 16), pady=14, sticky="e")

        bulk_actions = ctk.CTkFrame(header, fg_color="transparent")
        bulk_actions.grid(row=2, column=0, columnspan=4, padx=16, pady=(0, 14), sticky="ew")
        bulk_actions.grid_columnconfigure(4, weight=1)

        self.select_visible_button = ctk.CTkButton(
            bulk_actions,
            text="Seleccionar visibles",
            command=self._select_visible_pending,
            height=32,
            corner_radius=10,
            fg_color=NEUTRAL_BUTTON,
            hover_color=NEUTRAL_BUTTON_HOVER,
            text_color=TEXT_PRIMARY,
        )
        self.select_visible_button.grid(row=0, column=0, padx=(0, 8), sticky="w")

        self.clear_selection_button = ctk.CTkButton(
            bulk_actions,
            text="Limpiar seleccion",
            command=self._clear_selection,
            height=32,
            corner_radius=10,
            fg_color=NEUTRAL_BUTTON,
            hover_color=NEUTRAL_BUTTON_HOVER,
            text_color=TEXT_PRIMARY,
        )
        self.clear_selection_button.grid(row=0, column=1, padx=(0, 8), sticky="w")

        self.approve_selected_button = ctk.CTkButton(
            bulk_actions,
            text="Aprobar seleccionadas",
            command=lambda: self._run_bulk_action("approve"),
            height=32,
            corner_radius=10,
            fg_color=ACCENT,
            text_color=ON_ACCENT,
            hover_color=ACCENT_HOVER,
            state="disabled",
        )
        self.approve_selected_button.grid(row=0, column=2, padx=(0, 8), sticky="w")

        self.delete_selected_button = ctk.CTkButton(
            bulk_actions,
            text="Eliminar seleccionadas",
            command=lambda: self._run_bulk_action("delete"),
            height=32,
            corner_radius=10,
            fg_color=NEUTRAL_BUTTON,
            hover_color=NEUTRAL_BUTTON_HOVER,
            text_color=TEXT_PRIMARY,
            state="disabled",
        )
        self.delete_selected_button.grid(row=0, column=3, sticky="w")

        self.bulk_progress_label = ctk.CTkLabel(
            bulk_actions,
            text="",
            text_color=TEXT_MUTED,
            anchor="e",
        )
        self.bulk_progress_label.grid(row=0, column=5, padx=(12, 0), sticky="e")

        self.bulk_progress_bar = ctk.CTkProgressBar(bulk_actions, height=8, corner_radius=999)
        self.bulk_progress_bar.grid(row=1, column=0, columnspan=6, pady=(10, 0), sticky="ew")
        self.bulk_progress_bar.set(0)
        self.bulk_progress_bar.grid_remove()

        self.action_error_label = ctk.CTkLabel(
            header,
            text="",
            text_color=ERROR,
            justify="left",
            wraplength=720,
        )
        self.action_error_label.grid(row=3, column=0, columnspan=4, padx=16, pady=(0, 12), sticky="w")
        self.action_error_label.grid_remove()

        self.load_more_button = ctk.CTkButton(
            bulk_actions,
            text="Mostrar mas",
            command=self._show_more_candidates,
            height=32,
            corner_radius=10,
            fg_color=NEUTRAL_BUTTON,
            hover_color=NEUTRAL_BUTTON_HOVER,
            text_color=TEXT_PRIMARY,
        )
        self.load_more_button.grid(row=2, column=0, padx=(0, 8), pady=(10, 0), sticky="w")
        self.load_more_button.grid_remove()
        self._botones_por_foto = (
            self.select_visible_button,
            self.clear_selection_button,
            self.approve_selected_button,
            self.delete_selected_button,
        )
        self._aplicar_modo_a_controles()

    def _build_summary(self) -> None:
        summary = ctk.CTkFrame(self, fg_color="transparent")
        summary.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        for column in range(4):
            summary.grid_columnconfigure(column, weight=1)
        self.pending_box = self._summary_box(summary, "Pendientes", "--", WARNING, column=0)
        self.approved_box = self._summary_box(summary, "Aprobadas", "--", SUCCESS, column=1)
        self.rejected_box = self._summary_box(summary, "Rechazadas", "--", ERROR, column=2)
        self.status_box = self._summary_box(summary, "Estado", "Sin cargar", TEXT_MUTED, column=3)

    def _summary_box(self, master, title: str, value: str, color, *, column: int):
        box = ctk.CTkFrame(
            master,
            fg_color=CARD_BG,
            corner_radius=14,
            border_width=1,
            border_color=BORDER,
        )
        box.grid(row=0, column=column, padx=(0 if column == 0 else 8, 0), sticky="ew")
        ctk.CTkLabel(
            box,
            text=title,
            text_color=TEXT_MUTED,
            font=ctk.CTkFont(size=11, weight="bold"),
        ).grid(row=0, column=0, padx=12, pady=(10, 0), sticky="w")
        value_label = ctk.CTkLabel(
            box,
            text=value,
            text_color=color,
            font=ctk.CTkFont(size=18, weight="bold"),
        )
        value_label.grid(row=1, column=0, padx=12, pady=(0, 10), sticky="w")
        return value_label

    def _build_grid(self) -> None:
        self.scroll = ctk.CTkScrollableFrame(
            self,
            fg_color=CARD_ALT_BG,
            corner_radius=14,
            border_width=1,
            border_color=BORDER,
        )
        self.scroll.grid(row=2, column=0, sticky="nsew")
        for column in range(3):
            self.scroll.grid_columnconfigure(column, weight=1)

    def has_running_job(self) -> bool:
        return self._bulk_running or bool(self._busy_ids)

    def refresh(self) -> None:
        if self._is_loading or self._bulk_running:
            return
        status = self.status_menu.get()
        self._is_loading = True
        self.refresh_button.configure(state="disabled", text="Cargando...")
        self.status_box.configure(text="Cargando")
        if self._modo == self.MODO_VIDEO:
            threading.Thread(target=self._refresh_videos_worker, daemon=True).start()
            return
        threading.Thread(target=lambda: self._refresh_worker(status), daemon=True).start()

    # -- modo por video ---------------------------------------------------

    def _cambiar_modo(self, modo: str) -> None:
        if modo == self._modo:
            return
        self._modo = modo
        self._aplicar_modo_a_controles()
        self._reset_filter_and_refresh()

    def _aplicar_modo_a_controles(self) -> None:
        por_video = self._modo == self.MODO_VIDEO
        self.description_label.configure(text=self.DESCRIPCIONES[self._modo])
        if por_video:
            self.status_menu.grid_remove()
            self.load_more_button.grid_remove()
            for button in self._botones_por_foto:
                button.grid_remove()
        else:
            self.status_menu.grid()
            for button in self._botones_por_foto:
                button.grid()

    def _refresh_videos_worker(self) -> None:
        try:
            # El resumen de arriba (pendientes/aprobadas/rechazadas) sale de la
            # misma consulta de siempre; limit=1 para no traer fotos de mas.
            snapshot = self._review_service.list_review_snapshot(status="pending", limit=1)
            videos = self._review_service.list_pending_videos()
            self.after(0, lambda: self._apply_videos(snapshot, videos))
        except Exception as exc:
            self.after(0, lambda error=exc: self._show_error(error))

    def _apply_videos(self, snapshot: PhotoReviewSnapshot, videos: list[PendingVideoReview]) -> None:
        self._is_loading = False
        if self._modo != self.MODO_VIDEO:
            # Se cambio de modo mientras cargaba: esto ya no es lo que se ve.
            self.refresh()
            return
        self._snapshot = snapshot
        self.refresh_button.configure(state="normal", text="Refrescar")
        self.bulk_progress_label.configure(text="")
        self.bulk_progress_bar.grid_remove()
        self.pending_box.configure(text=str(snapshot.pending_count))
        self.approved_box.configure(text=str(snapshot.approved_count))
        self.rejected_box.configure(text=str(snapshot.rejected_count))
        self.status_box.configure(text=resumen_de_videos(videos))
        self._render_videos(videos)

    def _clear_scroll(self) -> int:
        self._render_generation += 1
        for child in self.scroll.winfo_children():
            child.destroy()
        self._cards_by_id.clear()
        self._selection_vars.clear()
        self._sample_labels.clear()
        self._video_buttons.clear()
        self._images.clear()
        self._card_controls.clear()
        return self._render_generation

    def _render_videos(self, videos: list[PendingVideoReview]) -> None:
        generation = self._clear_scroll()
        if not videos:
            ctk.CTkLabel(
                self.scroll,
                text="No hay videos con fotos pendientes.",
                text_color=TEXT_MUTED,
            ).grid(row=0, column=0, padx=16, pady=16, sticky="w")
            return
        for index, video in enumerate(videos):
            self._video_card(video).grid(
                row=index, column=0, columnspan=3, padx=8, pady=8, sticky="ew"
            )
        muestras = [sample for video in videos for sample in video.samples]
        threading.Thread(
            target=lambda: self._samples_loader_worker(muestras, generation),
            daemon=True,
        ).start()

    def _video_card(self, video: PendingVideoReview) -> ctk.CTkFrame:
        card = ctk.CTkFrame(
            self.scroll,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        card.grid_columnconfigure(0, weight=1)
        titulo, detalle = describir_video(video)
        ctk.CTkLabel(
            card,
            text=titulo,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(size=15, weight="bold"),
            anchor="w",
        ).grid(row=0, column=0, padx=12, pady=(10, 0), sticky="w")
        ctk.CTkLabel(
            card,
            text=detalle,
            text_color=TEXT_MUTED,
            font=ctk.CTkFont(size=12),
            anchor="w",
        ).grid(row=1, column=0, padx=12, pady=(0, 8), sticky="w")

        tira = ctk.CTkFrame(card, fg_color="transparent")
        tira.grid(row=2, column=0, padx=12, pady=(0, 8), sticky="w")
        for column, sample in enumerate(video.samples):
            label = ctk.CTkLabel(
                tira,
                text="...",
                text_color=TEXT_MUTED,
                width=self.TAMANO_MUESTRA,
                height=self.TAMANO_MUESTRA,
                fg_color=CARD_ALT_BG,
                corner_radius=8,
            )
            label.grid(row=0, column=column, padx=(0 if column == 0 else 6, 0))
            self._sample_labels[sample.id] = label

        actions = ctk.CTkFrame(card, fg_color="transparent")
        actions.grid(row=3, column=0, padx=12, pady=(0, 12), sticky="w")
        approve = ctk.CTkButton(
            actions,
            text=f"Aprobar {video.pending_count} fotos",
            command=lambda current=video: self._run_video_action("approve", current),
            height=36,
            corner_radius=10,
            fg_color=ACCENT,
            text_color=ON_ACCENT,
            hover_color=ACCENT_HOVER,
        )
        approve.grid(row=0, column=0, padx=(0, 8))
        reject = ctk.CTkButton(
            actions,
            text="Rechazar video",
            command=lambda current=video: self._run_video_action("reject", current),
            height=36,
            corner_radius=10,
            fg_color=NEUTRAL_BUTTON,
            hover_color=NEUTRAL_BUTTON_HOVER,
            text_color=TEXT_PRIMARY,
        )
        reject.grid(row=0, column=1)
        self._video_buttons.extend((approve, reject))
        return card

    def _samples_loader_worker(self, samples: list[PhotoCandidateRecord], generation: int) -> None:
        for sample in samples:
            if generation != self._render_generation:
                return
            try:
                path = self._review_service.get_thumbnail_path(sample, max_size=self.TAMANO_MUESTRA)
            except Exception:
                path = None
            self.after(
                0,
                lambda current_id=sample.id, current_path=path: self._apply_sample(
                    current_id, current_path, generation
                ),
            )

    def _apply_sample(self, candidate_id: str, path, generation: int) -> None:
        if generation != self._render_generation:
            return
        label = self._sample_labels.get(candidate_id)
        if label is None:
            return
        try:
            if path is None:
                raise ValueError("sin miniatura")
            image = tk.PhotoImage(file=str(path))
            self._images.append(image)
            label.configure(image=image, text="")
        except Exception:
            with contextlib.suppress(Exception):
                label.configure(text="Sin miniatura")

    def _run_video_action(self, action: str, video: PendingVideoReview) -> None:
        if self.has_running_job():
            return
        titulo, _ = describir_video(video)
        if action == "reject" and not confirm_destructive_action(
            title="Rechazar video",
            what=f"Se borraran las {video.pending_count} fotos pendientes de {titulo}.",
            scope=(
                "El video queda rechazado: el agente no podra usar la app "
                "hasta que suba uno nuevo. Las fotos ya aprobadas no se tocan."
            ),
            parent=self,
        ):
            return
        self._set_bulk_running(True)
        self._apply_bulk_progress(0, video.pending_count, action)
        threading.Thread(
            target=lambda: self._video_action_worker(action, video),
            daemon=True,
        ).start()

    def _video_action_worker(self, action: str, video: PendingVideoReview) -> None:
        progress = lambda done, count: self.after(  # noqa: E731
            0, lambda d=done, c=count: self._apply_bulk_progress(d, c, action)
        )
        try:
            if action == "approve":
                self._review_service.approve_video(video.batch.id, progress_callback=progress)
            else:
                self._review_service.reject_video(video.batch.id, progress_callback=progress)
            self.after(0, self._finish_bulk_action)
        except Exception as exc:
            message = "No se pudo aprobar el video." if action == "approve" else "No se pudo rechazar el video."
            self.after(0, lambda error=exc: self._finish_bulk_action(message, error))

    def _refresh_worker(self, status: str) -> None:
        try:
            snapshot = self._review_service.list_review_snapshot(
                status=status,
                limit=max(int(self._display_limit), self.DISPLAY_BATCH_SIZE),
            )
            self.after(0, lambda: self._apply_snapshot(snapshot))
        except Exception as exc:
            self.after(0, lambda error=exc: self._show_error(error))

    def _apply_snapshot(self, snapshot: PhotoReviewSnapshot) -> None:
        self._is_loading = False
        if self._modo != self.MODO_FOTO:
            self.refresh()
            return
        self._snapshot = snapshot
        self._selected_candidate_ids.clear()
        self.refresh_button.configure(state="normal", text="Refrescar")
        self.bulk_progress_label.configure(text="")
        self.bulk_progress_bar.grid_remove()
        self.pending_box.configure(text=str(snapshot.pending_count))
        self.approved_box.configure(text=str(snapshot.approved_count))
        self.rejected_box.configure(text=str(snapshot.rejected_count))
        self.status_box.configure(text=self._status_summary(snapshot))
        self._sync_bulk_buttons()
        self._render_candidates(snapshot.candidates)

    def _status_summary(self, snapshot: PhotoReviewSnapshot) -> str:
        status = self.status_menu.get()
        rendered = min(len(snapshot.candidates), self._display_limit)
        if status == "pending":
            return f"{rendered}/{snapshot.pending_count} pendientes"
        return f"{rendered}/{self._candidate_total_for_current_filter(snapshot)} fotos"

    def _candidate_total_for_current_filter(self, snapshot: PhotoReviewSnapshot) -> int:
        status = self.status_menu.get()
        if status == "approved":
            return snapshot.approved_count
        if status == "rejected":
            return snapshot.rejected_count
        if status == "all":
            return snapshot.pending_count + snapshot.approved_count + snapshot.rejected_count
        return len(snapshot.candidates)

    def _render_candidates(self, candidates: list[PhotoCandidateRecord]) -> None:
        generation = self._clear_scroll()
        # _clear_scroll ya lo hace; se repite aqui porque es la garantia de
        # este metodo (test_photo_review_performance lo comprueba en el codigo).
        self._cards_by_id.clear()
        self._selection_vars.clear()
        visible_candidates = candidates[: self._display_limit]
        self._rendered_candidates = list(visible_candidates)
        total_candidates = self._candidate_total_for_current_filter(self._snapshot) if self._snapshot is not None else len(candidates)
        self._update_load_more_button(total_candidates, len(visible_candidates))
        if not candidates:
            ctk.CTkLabel(
                self.scroll,
                text="No hay fotos para este filtro.",
                text_color=TEXT_MUTED,
            ).grid(row=0, column=0, padx=16, pady=16, sticky="w")
            return

        for index, candidate in enumerate(visible_candidates):
            row = index // 3
            column = index % 3
            card = self._candidate_card(candidate)
            self._cards_by_id[candidate.id] = card
            card.grid(
                row=row,
                column=column,
                padx=8,
                pady=8,
                sticky="nsew",
            )
        threading.Thread(
            target=lambda current_generation=generation, current_candidates=list(visible_candidates): self._thumbnail_loader_worker(
                current_candidates,
                current_generation,
            ),
            daemon=True,
        ).start()
        self._sync_bulk_buttons()

    def _candidate_card(self, candidate: PhotoCandidateRecord) -> ctk.CTkFrame:
        card = ctk.CTkFrame(
            self.scroll,
            fg_color=CARD_BG,
            corner_radius=12,
            border_width=1,
            border_color=BORDER,
        )
        card.grid_columnconfigure(0, weight=1)
        card._candidate_id = candidate.id
        selected_var = tk.BooleanVar(value=candidate.id in self._selected_candidate_ids)
        if candidate.status == "pending":
            # Guardada para poder marcar/desmarcar sin re-renderizar.
            self._selection_vars[candidate.id] = selected_var

        image_label = ctk.CTkLabel(card, text="Cargando miniatura...", text_color=TEXT_MUTED, height=150)
        image_label.grid(row=0, column=0, padx=10, pady=(10, 8), sticky="ew")

        checkbox = ctk.CTkCheckBox(
            card,
            text="Seleccionar",
            variable=selected_var,
            command=lambda current=candidate, var=selected_var: self._toggle_candidate_selection(current, var),
            checkbox_width=18,
            checkbox_height=18,
            text_color=TEXT_PRIMARY,
            state="normal" if candidate.status == "pending" else "disabled",
        )
        checkbox.grid(row=1, column=0, padx=10, pady=(0, 6), sticky="w")

        meta = (
            f"{candidate.status} | frame {candidate.frame_index}\n"
            f"{candidate.timestamp_seconds:.1f}s | blur {candidate.blur_score or 0:.1f} | luz {candidate.brightness_score or 0:.1f}"
        )
        ctk.CTkLabel(
            card,
            text=meta,
            text_color=TEXT_MUTED,
            justify="left",
            font=ctk.CTkFont(size=11),
        ).grid(row=2, column=0, padx=10, pady=(0, 8), sticky="w")

        actions = ctk.CTkFrame(card, fg_color="transparent")
        actions.grid(row=3, column=0, padx=10, pady=(0, 10), sticky="ew")
        actions.grid_columnconfigure(0, weight=1)
        actions.grid_columnconfigure(1, weight=1)
        is_free = candidate.status == "pending" and candidate.id not in self._busy_ids
        enabled_state = "normal" if is_free else "disabled"

        approve = ctk.CTkButton(
            actions,
            text="Aprobar",
            command=lambda current=candidate: self._run_action("approve", current),
            height=32,
            corner_radius=10,
            fg_color=ACCENT,
            text_color=ON_ACCENT,
            hover_color=ACCENT_HOVER,
            state=enabled_state,
        )
        approve.grid(row=0, column=0, padx=(0, 6), sticky="ew")

        delete = ctk.CTkButton(
            actions,
            text="Eliminar",
            command=lambda current=candidate: self._run_action("delete", current),
            height=32,
            corner_radius=10,
            fg_color=NEUTRAL_BUTTON,
            hover_color=NEUTRAL_BUTTON_HOVER,
            text_color=TEXT_PRIMARY,
            state=enabled_state,
        )
        delete.grid(row=0, column=1, padx=(6, 0), sticky="ew")
        self._card_controls[candidate.id] = (approve, delete)
        return card

    def _thumbnail_loader_worker(self, candidates: list[PhotoCandidateRecord], generation: int) -> None:
        for candidate in candidates:
            if generation != self._render_generation:
                return
            try:
                thumbnail_path = self._review_service.get_thumbnail_path(candidate)
            except Exception:
                self.after(0, lambda current_id=candidate.id, current_generation=generation: self._apply_thumbnail_error(current_id, current_generation))
                continue
            self.after(
                0,
                lambda current_id=candidate.id, current_path=thumbnail_path, current_generation=generation: self._apply_thumbnail(
                    current_id,
                    current_path,
                    current_generation,
                ),
            )

    def _apply_thumbnail(self, candidate_id: str, thumbnail_path, generation: int) -> None:
        if generation != self._render_generation:
            return
        card = self._find_candidate_card(candidate_id)
        if card is None:
            return
        try:
            image = tk.PhotoImage(file=str(thumbnail_path))
            self._images.append(image)
            label = card.grid_slaves(row=0, column=0)[0]
            label.configure(image=image, text="")
        except Exception:
            self._apply_thumbnail_error(candidate_id, generation)

    def _apply_thumbnail_error(self, candidate_id: str, generation: int) -> None:
        if generation != self._render_generation:
            return
        card = self._find_candidate_card(candidate_id)
        if card is None:
            return
        try:
            label = card.grid_slaves(row=0, column=0)[0]
            label.configure(text="Sin miniatura", image=None, text_color=TEXT_MUTED)
        except Exception:
            return

    def _find_candidate_card(self, candidate_id: str):
        # Antes esto recorria winfo_children() entero por CADA miniatura: con
        # 180 tarjetas eran 32.400 recorridos y otras tantas llamadas a Tcl.
        return self._cards_by_id.get(candidate_id)

    def _set_card_state(self, candidate_id: str, state: str) -> None:
        for button in self._card_controls.get(candidate_id, ()):
            with contextlib.suppress(Exception):
                button.configure(state=state)

    def _run_action(self, action: str, candidate: PhotoCandidateRecord) -> None:
        if self._bulk_running or candidate.id in self._busy_ids:
            return
        self._busy_ids.add(candidate.id)
        self._set_card_state(candidate.id, "disabled")
        if action == "delete" and not confirm_destructive_action(
            title="Eliminar foto",
            what=f"Se eliminara de Storage la foto {candidate.original_name}.",
            parent=self,
        ):
            self._busy_ids.discard(candidate.id)
            self._set_card_state(candidate.id, "normal")
            return
        self.action_error_label.grid_remove()
        self.status_box.configure(text="Procesando")
        threading.Thread(
            target=lambda: self._action_worker(action, candidate),
            daemon=True,
        ).start()

    def _toggle_candidate_selection(self, candidate: PhotoCandidateRecord, selected_var) -> None:
        if candidate.status != "pending":
            selected_var.set(False)
            return
        if selected_var.get():
            self._selected_candidate_ids.add(candidate.id)
        else:
            self._selected_candidate_ids.discard(candidate.id)
        self._sync_bulk_buttons()

    def _select_visible_pending(self) -> None:
        snapshot = self._snapshot
        if snapshot is None:
            return
        self._selected_candidate_ids = {
            candidate.id
            for candidate in self._rendered_candidates
            if candidate.status == "pending"
        }
        # Marcar casillas no necesita reconstruir nada: antes esto destruia y
        # recreaba las 180 tarjetas (~1.260 widgets) solo para esto.
        self._apply_selection_to_checkboxes()

    def _clear_selection(self) -> None:
        self._selected_candidate_ids.clear()
        self._apply_selection_to_checkboxes()

    def _apply_selection_to_checkboxes(self) -> None:
        """Refleja la seleccion en las casillas ya dibujadas. O(n) sin tocar widgets."""

        for candidate_id, variable in self._selection_vars.items():
            with contextlib.suppress(Exception):
                variable.set(candidate_id in self._selected_candidate_ids)
        self._sync_bulk_buttons()

    def _sync_bulk_buttons(self) -> None:
        count = len(self._selected_candidate_ids)
        state = "normal" if count and not self._bulk_running else "disabled"
        self.approve_selected_button.configure(
            state=state,
            text=f"Aprobar seleccionadas ({count})" if count else "Aprobar seleccionadas",
        )
        self.delete_selected_button.configure(
            state=state,
            text=f"Eliminar seleccionadas ({count})" if count else "Eliminar seleccionadas",
        )

    def _run_bulk_action(self, action: str) -> None:
        candidate_ids = list(self._selected_candidate_ids)
        if not candidate_ids or self.has_running_job():
            return
        if action == "delete" and not confirm_destructive_action(
            title="Eliminar fotos seleccionadas",
            what=f"Se eliminaran de Storage las {len(candidate_ids)} fotos seleccionadas.",
            parent=self,
        ):
            return
        self._set_bulk_running(True)
        self._apply_bulk_progress(0, len(candidate_ids), action)
        threading.Thread(
            target=lambda: self._bulk_action_worker(action, candidate_ids),
            daemon=True,
        ).start()

    def _bulk_action_worker(self, action: str, candidate_ids: list[str]) -> None:
        try:
            total = len(candidate_ids)
            progress = lambda done, count: self.after(0, lambda current_done=done, current_count=count: self._apply_bulk_progress(current_done, current_count, action))
            if action == "approve":
                approve_many = getattr(self._review_service, "approve_candidates", None)
                if callable(approve_many):
                    approve_many(candidate_ids, progress_callback=progress)
                else:
                    for index, candidate_id in enumerate(candidate_ids, start=1):
                        self._review_service.approve_candidate(candidate_id)
                        progress(index, total)
            else:
                reject_many = getattr(self._review_service, "reject_candidates", None)
                if callable(reject_many):
                    reject_many(candidate_ids, delete_remote=True, progress_callback=progress)
                else:
                    for index, candidate_id in enumerate(candidate_ids, start=1):
                        self._review_service.reject_candidate(candidate_id, delete_remote=True)
                        progress(index, total)
            self.after(0, self._finish_bulk_action)
        except Exception as exc:
            message = (
                "No se pudieron aprobar las fotos seleccionadas."
                if action == "approve"
                else "No se pudieron eliminar las fotos seleccionadas."
            )
            self.after(0, lambda error=exc: self._finish_bulk_action(message, error))

    def _action_worker(self, action: str, candidate: PhotoCandidateRecord) -> None:
        try:
            if action == "approve":
                self._review_service.approve_candidate(candidate.id)
            else:
                self._review_service.reject_candidate(candidate.id, delete_remote=True)
            self.after(0, lambda: self._finish_action(candidate.id))
        except Exception as exc:
            message = "No se pudo aprobar la foto." if action == "approve" else "No se pudo eliminar la foto."
            self.after(0, lambda error=exc: self._finish_action(candidate.id, message, error))

    def _finish_action(self, candidate_id: str, message: str = "", exc: Exception | None = None) -> None:
        self._busy_ids.discard(candidate_id)
        if exc is None:
            self.refresh()
            return
        self._set_card_state(candidate_id, "normal")
        self._show_action_error(message, exc)

    def _set_bulk_running(self, running: bool) -> None:
        self._bulk_running = running
        state = "disabled" if running else "normal"
        for widget in (self.refresh_button, self.mode_selector, self.status_menu, self.load_more_button):
            widget.configure(state=state)
        for button in self._video_buttons:
            with contextlib.suppress(Exception):
                button.configure(state=state)
        if running:
            self.action_error_label.grid_remove()
        self._sync_bulk_buttons()

    def _finish_bulk_action(self, message: str = "", exc: Exception | None = None) -> None:
        self._set_bulk_running(False)
        if exc is None:
            self.refresh()
            return
        self.bulk_progress_label.configure(text="")
        self.bulk_progress_bar.grid_remove()
        self._show_action_error(message, exc)

    def _show_action_error(self, message: str, exc: Exception) -> None:
        """Dice que accion fallo. Las tarjetas se quedan donde estaban."""

        self.status_box.configure(text="Error")
        self.action_error_label.configure(
            text=f"{message} Revisa tu conexión y pulsa Refrescar para ver el estado actual. ({safe_error_summary(exc, context='revision de fotos')})"
        )
        self.action_error_label.grid()

    def _show_error(self, exc: Exception) -> None:
        self._is_loading = False
        self.refresh_button.configure(state="normal", text="Refrescar")
        self.status_box.configure(text="Error")
        for child in self.scroll.winfo_children():
            child.destroy()
        ctk.CTkLabel(
            self.scroll,
            text=f"No se pudieron cargar las fotos. Revisa tu conexión y pulsa Refrescar. ({safe_error_summary(exc, context='revision de fotos')})",
            text_color=ERROR,
            justify="left",
            wraplength=720,
        ).grid(row=0, column=0, padx=16, pady=16, sticky="w")

    def _reset_filter_and_refresh(self) -> None:
        self._selected_candidate_ids.clear()
        self._display_limit = self.DISPLAY_BATCH_SIZE
        self.refresh()

    def _apply_bulk_progress(self, done: int, total: int, action: str) -> None:
        verb = "Aprobando" if action == "approve" else "Eliminando"
        self.bulk_progress_label.configure(text=f"{verb}: {done}/{total}")
        self.status_box.configure(text=f"{done}/{total}")
        self.bulk_progress_bar.grid(row=1, column=0, columnspan=6, pady=(10, 0), sticky="ew")
        self.bulk_progress_bar.set(0 if total <= 0 else max(0.0, min(done / total, 1.0)))

    def _show_more_candidates(self) -> None:
        if self._snapshot is None:
            return
        self._display_limit += self.DISPLAY_BATCH_SIZE
        self.refresh()

    def _update_load_more_button(self, total: int, visible: int) -> None:
        if total > visible:
            self.load_more_button.configure(text=f"Mostrar mas ({visible}/{total})")
            self.load_more_button.grid()
        else:
            self.load_more_button.grid_remove()
