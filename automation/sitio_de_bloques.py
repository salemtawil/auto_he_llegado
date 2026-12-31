"""Flujo compartido de los sitios de bloques (Compinche y Ready4Drive).

Los dos sitios corren exactamente el mismo flujo: tras limpiar el codigo
muerto y converger la ultima diferencia real, sus 151 funciones comunes eran
identicas salvo por el nombre del sitio. Mantenerlas en dos archivos
garantizaba que cada arreglo hubiera que copiarlo a mano -y que antes o
despues uno se quedara sin copiar, que es como nacieron las derivas que
encontro la auditoria.

Lo unico que cambia entre sitios es `site_name` y `_ENTRY_URL`. Todos los
mensajes toman el nombre de `self.site_name`.
"""

from __future__ import annotations

import threading
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
import re
from time import monotonic
from typing import TYPE_CHECKING, Callable
import unicodedata

from automation.base_site import BaseSite, ProgressCallback
from automation.browser_manager import BrowserManager
from automation.flow_context import ActiveFlowContext, resolve_live_flow_context, should_ignore_frame
from core.models import LocalConfig, ProcessExecutionRequest, ReservedPhoto, SiteExecutionResult
from services.process_photo_service import ProcessPhotoService
from playwright.sync_api import Frame, Locator

if TYPE_CHECKING:
    from playwright.sync_api import Page


_WHITESPACE_RE = re.compile(r"\s+")
# Query y fragmento de una URL: ahi viaja el token de sesion del iframe.
_URL_CON_PARAMETROS_RE = re.compile(r"""((?:https?|wss?)://[^\s?#"'()<>]*)[?#][^\s"'()<>]*""")


@dataclass(frozen=True)
class SelectoresDeSitio:
    login_phone: tuple[str, ...] = ('input[type="tel"]', 'input[name="phone"]', 'input[name="telefono"]', 'input[placeholder*="tel" i]')
    login_password: tuple[str, ...] = ('input[type="password"]', 'input[name="password"]', 'input[name="contrasena"]', 'input[name="senha"]')
    login_submit: tuple[str, ...] = ('button[type="submit"]', 'input[type="submit"]', 'form button[type="submit"]', 'button:has-text("Iniciar sesion")', 'button:has-text("Entrar")', 'button:has-text("Log in")', 'button:has-text("Login")', 'button:has-text("Sign in")', 'button:has-text("Iniciar sessao")')
    login_failure_texts: tuple[str, ...] = ("contrasena incorrecta", "credenciales incorrectas", "usuario o clave incorrectos", "login fallido", "incorrect password", "wrong password", "invalid credentials", "login failed", "senha incorreta", "credenciais invalidas", "falha no login")
    login_submit_texts: tuple[str, ...] = ("Iniciar sesion", "Entrar", "Log in", "Login", "Sign in", "Iniciar sessao")
    action_card_candidates: tuple[str, ...] = ("button", '[role="button"]', "a", 'div[class*="card"]', 'div[class*="option"]', 'div[class*="item"]', 'div[class*="tile"]')
    modal_roots: tuple[str, ...] = ('[role="dialog"]', '[aria-modal="true"]', ".modal", ".dialog", ".overlay", '[class*="modal"]', '[class*="dialog"]')
    flow_iframe_selectors: tuple[str, ...] = (
        "iframe[src*='paripe.io/imhere-light']",
        "iframe[title='He llegado']",
        "iframe[title='I arrived']",
        "iframe[title=\"I'm here\"]",
        "iframe[title='Cheguei']",
        "iframe[title='Eu cheguei']",
    )
    account_markers: tuple[str, ...] = ("cuenta propia", "cuenta prestada", "own account", "personal account", "borrowed account", "conta propria", "conta própria", "conta emprestada")
    own_account_texts: tuple[str, ...] = ("Cuenta propia", "Own account", "Personal account", "Conta propria", "Conta própria")
    no_block_texts: tuple[str, ...] = ("no hay bloque", "no hay bloque disponible", "sin bloque disponible", "no blocks available", "no block available", "sem bloco disponivel", "nenhum bloco disponivel")
    borrowed_account_texts: tuple[str, ...] = ("Cuenta prestada", "Borrowed account", "Borrowed Account", "Conta emprestada")
    borrowed_account_subtitles: tuple[str, ...] = ("Selecciona para generar una foto", "Select to generate a photo", "Selecione para gerar uma foto")
    photo_inputs: tuple[str, ...] = ('#user_avatar', 'input[id="user_avatar"]', 'input[type="file"]', 'input[accept*="image"]')
    continue_texts: tuple[str, ...] = ("Continuar", "Continue", "Prosseguir", "Continuar agora")
    verification_start_texts: tuple[str, ...] = (
        "Iniciar verificacion",
        "Iniciar verificación",
        "Start verification",
        "Start Verification",
        "Iniciar verificacao",
        "Iniciar verificação",
    )
    owner_verification_texts: tuple[str, ...] = (
        "Verificacion del propietario de la cuenta",
        "Verificación del propietario de la cuenta",
        "Que verifique el propietario de la cuenta",
        "Verificar con una selfie",
        "Continuar con selfie",
        "Owner account verification",
        "Verify with a selfie",
        "Continue with selfie",
        "Verificacao do proprietario da conta",
        "Verificação do proprietário da conta",
        "Continuar com selfie",
    )
    # El dialogo "Verificacion del propietario de la cuenta" trae tres
    # opciones -enlace al dueno, verificacion por video, y omitir- y llega con
    # la primera ya elegida. El proceso solo va bien omitiendo: las otras dos
    # esperan a una persona que no esta.
    owner_verification_skip_texts: tuple[str, ...] = (
        "Omitir verificacion",
        "Omitir verificación",
        "Skip verification",
        "Pular verificacao",
        "Pular verificação",
    )
    # El boton que aparece al elegir una opcion. Se usa SOLO en este dialogo,
    # aparte de `continue_texts`, para que ampliarlo aqui no cambie el boton
    # "Continuar" del resto del flujo. No se mete ninguna etiqueta que pueda
    # coincidir con "Copiar enlace" ni con las dos opciones que esperan al
    # dueno: elegir mal deja el proceso colgado sin que nada falle.
    owner_verification_continue_texts: tuple[str, ...] = (
        "Siguiente",
        "Next",
        "Seguinte",
        "Omitir y continuar",
        "Skip and continue",
    )
    self_owner_continue_texts: tuple[str, ...] = (
        "Continuar con selfie",
        "Verificar con una selfie",
        "Continue with selfie",
        "Verify with a selfie",
        "Continuar com selfie",
        "Verificar com uma selfie",
    )
    selfie_instruction_texts: tuple[str, ...] = (
        "para continuar, selecciona una opcion y tomate una foto tipo selfie",
        "foto tipo selfie",
        "tomate una foto tipo selfie",
        "toma una foto tipo selfie",
        "selecciona una opcion",
        "para continuar",
        "to continue, select an option and take a selfie",
        "take a selfie",
        "to continue",
        "select an option",
        "para continuar, selecione uma opcao e tire uma foto tipo selfie",
        "para continuar, selecione uma opção e tire uma foto tipo selfie",
        "tire uma foto tipo selfie",
        "selecione uma opcao",
        "selecione uma opção",
        "selfie",
    )
    selfie_form_selectors: tuple[str, ...] = (
        "form",
        "[role='dialog']",
        "[class*='selfie']",
        "[class*='photo']",
        "[class*='avatar']",
    )
    processing_done_markers: tuple[str, ...] = ("estacion", "station", "estacao", "precio", "price", "valor", "hora", "time", "horario")
    processing_texts: tuple[str, ...] = (
        "validando",
        "validating",
        "validacao",
        "processing",
        "procesando",
        "processando",
        "loading",
        "cargando",
        "carregando",
        "verifying",
        "verificando",
        "subiendo",
        "uploading",
        "enviando",
        "sending",
    )
    processing_selectors: tuple[str, ...] = (
        "[aria-busy='true']",
        "[role='progressbar']",
        "[class*='loading']",
        "[class*='spinner']",
        "[class*='progress']",
        "[class*='validating']",
    )
    final_success_texts: tuple[str, ...] = (
        "he llegado enviado",
        "he llegado exitoso",
        "estoy aqui exitoso",
        "proceso exitoso",
        "bloque tomado",
        "completado",
        "request submitted",
        "i'm here successful",
        "i've arrived successful",
        "completed",
        "process successful",
        "solicitacao enviada",
        "eu cheguei com sucesso",
        "processo concluido",
    )
    final_failure_texts: tuple[str, ...] = ("error", "fallo", "intenta de nuevo", "try again", "failed", "tente novamente")
    final_submit_texts: tuple[str, ...] = ("He llegado", "Confirmar", "Enviar", "I'm here", "I've arrived", "I arrived", "Confirm", "Submit", "Eu cheguei", "Cheguei")
    station_labels: tuple[str, ...] = ("Estacion", "Station", "Estacao", "Punto", "Point")
    price_labels: tuple[str, ...] = ("Precio", "Price", "Valor", "Monto")
    time_labels: tuple[str, ...] = ("Hora", "Time", "Horario")


@dataclass
class BackgroundPhotoPreparation:
    process_id: str | None
    ready_event: threading.Event = field(default_factory=threading.Event)
    reserved_photo: ReservedPhoto | None = None
    error: Exception | None = None
    consumed: bool = False


@dataclass(frozen=True)
class EspecificacionDeAccion:
    ui_name: str
    aliases: tuple[str, ...]
    phrases: tuple[str, ...]
    required_token_groups: tuple[tuple[str, ...], ...]
    forbidden_tokens: tuple[str, ...] = ()


@dataclass(frozen=True)
class FlowRoot:
    root: Page | Frame | Locator
    phase: str
    description: str
    is_iframe: bool


class ErrorDeFlujo(RuntimeError):
    def __init__(self, phase: str, message: str, *, final_status: str = "failed") -> None:
        super().__init__(message)
        self.phase = phase
        self.final_status = final_status
        self.message = message


class SitioDeBloques(BaseSite):
    # Lo unico que distingue a un sitio de otro. Las subclases los fijan.
    site_name = ""
    _ENTRY_URL = ""
    _LOGIN_TIMEOUT_MS = 6_000
    _ACTION_BUTTON_TIMEOUT_MS = 6_000
    _POST_ACTION_TIMEOUT_MS = 8_000
    _NO_BLOCK_GRACE_MS = 5_000
    _BLOCK_WAIT_MS = 120_000
    _SELFIE_REBOUND_WAIT_MS = 12_000
    _SELFIE_REBOUND_STABLE_MS = 1_200
    _BLOCK_WAIT_POLL_MS = 150
    _SHORT_WAIT_MS = 1_500
    _POLL_MS = 150
    # Cuanto puede seguir el formulario de login listo, sin exito ni error,
    # antes de decir que el boton no hizo nada.
    _LOGIN_NO_RESPONSE_MS = 20_000
    _PHOTO_INPUT_WAIT_MS = 30_000
    _ACTION_SPECS: tuple[EspecificacionDeAccion, ...] = (
        EspecificacionDeAccion("He llegado Instantaneas", ("He llegado Instantaneas", "He llegado Instantáneas"), ("he llegado instantaneas", "i arrived snapshots", "i arrived instant snapshots", "cheguei instantaneas"), (("he", "arrived", "cheguei"), ("llegado", "arrived", "cheguei"), ("instantaneas", "snapshots")), ("selfie", "ruta", "route", "rota")),
        EspecificacionDeAccion("He llegado", ("He llegado", "I arrived", "Cheguei"), ("he llegado", "i arrived", "cheguei"), (("he llegado", "i arrived", "cheguei"),), ("instantaneas", "snapshots", "selfie", "ruta", "route", "rota")),
        EspecificacionDeAccion("Selfie en ruta", ("Selfie en ruta", "Selfie on route", "Selfie em rota"), ("selfie en ruta", "selfie on route", "selfie on the way", "selfie em rota"), (("selfie",), ("ruta", "route", "way", "rota"))),
    )

    def __init__(self, browser_manager: BrowserManager | None = None, photo_service: ProcessPhotoService | None = None, selectors: SelectoresDeSitio | None = None) -> None:
        if not self.site_name or not self._ENTRY_URL:
            # Esta clase no se usa sola: falla aqui, con un mensaje legible, en
            # vez de a mitad de corrida con una URL vacia.
            raise TypeError(
                f"{type(self).__name__} no fijo site_name/_ENTRY_URL. "
                "Usa CompincheSite o Ready4DriveSite."
            )
        self._browser_manager = browser_manager or BrowserManager()
        self._photo_service = photo_service or ProcessPhotoService()
        self._selectors = selectors or SelectoresDeSitio()
        self._process_timeline: list[dict[str, object]] = []
        self._phase_timings: list[dict[str, object]] = []
        self._timing_started_at: float | None = None
        self._timing_last_event_at: float | None = None
        self._timing_first_by_event: dict[str, dict[str, object]] = {}
        self._timing_lock = threading.Lock()
        self._last_process_debug_export: dict[str, object] = {}
        self._active_flow_context: ActiveFlowContext | None = None
        self._final_submit_already_clicked = False
        self._final_submit_fast_clicked_at = None
        self._latest_block_snapshot_text = ""
        self._exitos_previos_en_pagina: set[str] | None = None

    def clone_for_run(self) -> "SitioDeBloques":
        """Clona manteniendo la clase real, sea Compinche, Ready4Drive o una v2.

        Antes cada sitio codificaba su clase a mano (`return CompincheSite(...)`),
        y cualquier subclase clonada devolvia una instancia de la clase padre:
        la corrida acababa usando una automatizacion distinta de la elegida, en
        silencio. `type(self)` lo resuelve de raiz.
        """

        return type(self)(
            selectors=self._selectors,
        )

    def _reset_process_debug_state(self) -> None:
        self._process_timeline = []
        self._phase_timings = []
        self._timing_started_at = None
        self._timing_last_event_at = None
        self._timing_first_by_event = {}
        self._last_process_debug_export = {}
        self._active_flow_context = None
        self._final_submit_already_clicked = False
        self._final_submit_fast_clicked_at = None
        self._latest_block_snapshot_text = ""
        self._exitos_previos_en_pagina = None
        self._reset_flow_state_detector_debug()

    def _record_timeline_event(self, event: str, **payload: object) -> None:
        self._process_timeline.append(
            {
                "event": event,
                "recorded_at": datetime.now().isoformat(),
                **payload,
            }
        )

    def _mark_phase_timing(self, event: str, **payload: object) -> None:
        with self._timing_lock:
            now = monotonic()
            if self._timing_started_at is None:
                self._timing_started_at = now
            elapsed_total_s = round(now - self._timing_started_at, 3)
            elapsed_since_previous_s = (
                0.0
                if self._timing_last_event_at is None
                else round(now - self._timing_last_event_at, 3)
            )
            elapsed_ms = int(elapsed_total_s * 1000)
            delta_ms = int(elapsed_since_previous_s * 1000)
            entry = {
                "event": event,
                "timestamp": datetime.now().isoformat(),
                "elapsed_ms": elapsed_ms,
                "delta_ms": delta_ms,
                "elapsed_total_s": elapsed_total_s,
                "elapsed_since_previous_s": elapsed_since_previous_s,
                **payload,
            }
            self._phase_timings.append(entry)
            self._timing_last_event_at = now
            self._timing_first_by_event.setdefault(event, dict(entry))
        self._record_timeline_event(
            event,
            timestamp=entry["timestamp"],
            elapsed_ms=elapsed_ms,
            delta_ms=delta_ms,
            elapsed_total_s=elapsed_total_s,
            elapsed_since_previous_s=elapsed_since_previous_s,
            **payload,
        )

    def _timing_delta(self, start_event: str, end_event: str) -> float | None:
        start_entry = self._timing_first_by_event.get(start_event)
        end_entry = self._timing_first_by_event.get(end_event)
        if not start_entry or not end_entry:
            return None
        return round(float(end_entry["elapsed_total_s"]) - float(start_entry["elapsed_total_s"]), 1)

    @staticmethod
    def _format_timing_value(value: float | None) -> str | None:
        if value is None:
            return None
        return f"{value:.1f}s"

    def _build_timing_summary(self) -> dict[str, str]:
        block_detected_event = "block_visual_detected" if "block_visual_detected" in self._timing_first_by_event else "block_detected"
        summary = {
            "total": self._format_timing_value(self._timing_delta("process_started", "process_finished")),
            "login": self._format_timing_value(self._timing_delta("login_started", "login_done")),
            "photo_prepare": self._format_timing_value(self._timing_delta("photo_prepare_started", "photo_prepare_done")),
            "validacion_sitio": self._format_timing_value(self._timing_delta("continue_clicked", block_detected_event)),
            "bloqueclick": self._format_timing_value(self._timing_delta(block_detected_event, "final_click_done")),
            "final_result": self._format_timing_value(
                self._timing_delta("final_click_done", "final_result_done")
                or self._timing_delta("final_result_started", "final_result_done")
            ),
        }
        return {key: value for key, value in summary.items() if value is not None}

    def _build_timing_summary_text(self) -> str:
        summary = self._build_timing_summary()
        parts: list[str] = []
        label_map = {
            "login": "login",
            "photo_prepare": "foto prep",
            "validacion_sitio": "validacion sitio",
            "bloqueclick": "bloqueclick",
            "final_result": "resultado final",
            "total": "total",
        }
        for key in ("login", "photo_prepare", "validacion_sitio", "bloqueclick", "final_result", "total"):
            value = summary.get(key)
            if value:
                parts.append(f"{label_map[key]} {value}")
        return "Resumen tiempos: " + " | ".join(parts) if parts else ""

    def _emit_timing_summary(self, progress_callback: ProgressCallback | None) -> None:
        summary = self._build_timing_summary_text()
        if summary:
            self.emit_progress(progress_callback, phase="timing", message=summary)

    def export_process_debug_state(self) -> dict[str, object]:
        payload = {
            "site": self.site_name,
            "timeline": [dict(item) for item in self._process_timeline],
            "phase_timings": [dict(item) for item in self._phase_timings],
            "timing_summary": self._build_timing_summary(),
            "timing_summary_text": self._build_timing_summary_text(),
            "last_process_debug_export": dict(self._last_process_debug_export),
            "flow_state_detector": self._build_flow_state_detector_export(),
            "diagnostico": self._build_diagnostico_export(),
        }
        payload.update(self._build_common_run_stats_payload())
        return payload

    @staticmethod
    def _sin_token(texto: object) -> str:
        """Quita query y fragmento de toda URL antes de mostrarla o guardarla."""

        return _URL_CON_PARAMETROS_RE.sub(r"\1", str(texto))

    @staticmethod
    def _safe_page_url(page) -> str:
        return SitioDeBloques._sin_token(BaseSite._safe_page_url(page))

    def _resultado_tras_clic_final(self, exc: Exception, **extra: object) -> SiteExecutionResult:
        """El clic ya salio: ni fallo ni exito, hay que mirar el sitio."""

        if self._is_cancel_requested():
            motivo = "la corrida se cancelo antes de ver la confirmacion"
        else:
            motivo = f"se perdio el seguimiento del resultado ({self._sin_token(exc)})"
        return SiteExecutionResult(
            success=False,
            message=(
                f"Resultado no confirmado: se presiono 'He llegado' en {self.site_name} y {motivo}. "
                "El bloque PUEDE haberse tomado: revisalo en el sitio antes de reintentar."
            ),
            final_status="unconfirmed",
            phase="final_result",
            **extra,
        )

    def _start_background_photo_preparation(
        self,
        *,
        process_id: str | None,
        progress_callback: ProgressCallback | None,
    ) -> BackgroundPhotoPreparation:
        preparation = BackgroundPhotoPreparation(process_id=process_id)
        self._mark_phase_timing("photo_prepare_future_created", process_id=process_id)
        self._record_run_stat("photo_prepare_future_created", process_id=process_id)
        self._mark_phase_timing("photo_prepare_started", process_id=process_id, source="background")
        self._record_run_stat("photo_prepare_started", process_id=process_id, source="background")
        self.emit_progress(progress_callback, phase="photo_prepare", message="preparando foto en background tras login")

        def worker() -> None:
            try:
                preparation.reserved_photo = self._photo_service.reserve_photo(process_id=process_id)
                self._mark_phase_timing(
                    "photo_prepare_done",
                    process_id=process_id,
                    photo_id=preparation.reserved_photo.photo_id if preparation.reserved_photo else None,
                )
                self._record_run_stat(
                    "photo_prepare_done",
                    process_id=process_id,
                    photo_id=preparation.reserved_photo.photo_id if preparation.reserved_photo else None,
                )
                self.emit_progress(progress_callback, phase="photo_prepare", message="foto preparada antes del input selfie")
            except Exception as exc:
                preparation.error = exc
                self._mark_phase_timing("photo_prepare_failed", process_id=process_id, error=str(exc))
                self._record_run_stat("photo_prepare_failed", process_id=process_id, error=str(exc))
            finally:
                preparation.ready_event.set()

        threading.Thread(target=worker, daemon=True).start()
        return preparation

    def _resolve_prepared_photo(
        self,
        preparation: BackgroundPhotoPreparation | None,
        *,
        progress_callback: ProgressCallback | None,
        process_id: str | None,
    ) -> ReservedPhoto:
        if preparation is None:
            self.emit_progress(progress_callback, phase="photo_prepare", message="photo_prepare_future_missing_at_selfie_input")
            self._record_timeline_event("photo_ready_before_input", ready=False, process_id=process_id)
            self._record_run_stat("photo_prepare_future_missing_at_selfie_input", process_id=process_id)
            self._mark_phase_timing("photo_future_wait_started", process_id=process_id, fallback=True)
            self._record_run_stat("photo_future_wait_started", process_id=process_id, fallback=True)
            reserved_photo = self._photo_service.reserve_photo(process_id=process_id)
            self._mark_phase_timing("photo_future_wait_done", process_id=process_id, fallback=True)
            self._mark_phase_timing("photo_prepare_done", process_id=process_id, photo_id=reserved_photo.photo_id)
            self._record_run_stat("photo_future_wait_done", process_id=process_id, fallback=True)
            self._record_run_stat("photo_prepare_done", process_id=process_id, photo_id=reserved_photo.photo_id)
            return reserved_photo

        if preparation.ready_event.is_set():
            self.emit_progress(progress_callback, phase="photo_prepare", message="foto preparada antes del input selfie")
            self._record_timeline_event("photo_ready_before_input", ready=True, process_id=process_id)
            self._record_run_stat("photo_ready_before_input", process_id=process_id, ready=True)
        else:
            self.emit_progress(progress_callback, phase="photo_prepare", message="esperando future de foto existente")
            self._record_timeline_event("photo_ready_before_input", ready=False, process_id=process_id)
            self._record_run_stat("photo_ready_before_input", process_id=process_id, ready=False)
            self._mark_phase_timing("photo_future_wait_started", process_id=process_id)
            self._record_run_stat("photo_future_wait_started", process_id=process_id)
            preparation.ready_event.wait()
            self._mark_phase_timing("photo_future_wait_done", process_id=process_id)
            self._record_run_stat("photo_future_wait_done", process_id=process_id)
        if preparation.error is not None:
            raise preparation.error
        if preparation.reserved_photo is None:
            raise RuntimeError("La preparación de foto en background terminó sin una foto reservada.")
        preparation.consumed = True
        self.emit_progress(progress_callback, phase="photo_prepare", message="input selfie detectado: usando foto ya preparada")
        return preparation.reserved_photo

    def _discard_background_photo(
        self,
        preparation: BackgroundPhotoPreparation | None,
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> None:
        # Espera acotada al worker: antes se retornaba en seco cuando el ready_event
        # todavia no estaba puesto, que es justo el caso de las salidas rapidas
        # (no_block a ~1,5 s). El worker reservaba la foto despues y nadie volvia a
        # verla: quedaba RESERVED para siempre.
        reserved_photo = self._settle_background_photo(preparation)
        if reserved_photo is None:
            return
        # Reservada en segundo plano y nunca subida: vuelve al pool.
        self._cleanup_reserved_photo(
            reserved_photo,
            uploaded=False,
            progress_callback=progress_callback,
        )

    def _owner_selfie_upload_path(self, request: ProcessExecutionRequest) -> Path | None:
        if not request.owner_selfie_enabled:
            return None
        owner_selfie_path = Path(request.owner_selfie_path or "")
        if not request.owner_selfie_path or not owner_selfie_path.is_file():
            raise RuntimeError("Selfie titular habilitada, pero no se encontro la foto local del titular.")
        return owner_selfie_path

    def _looks_like_body_context(self, root: Page | Frame | Locator) -> bool:
        if not isinstance(root, Locator):
            return False
        try:
            return str(root.evaluate("node => (node.tagName || '').toLowerCase()") or "").strip().lower() == "body"
        except Exception:
            return False

    def _looks_like_top_page_body_context(self, root: Page | Frame | Locator) -> bool:
        if not self._looks_like_body_context(root):
            return False
        try:
            return bool(root.evaluate("() => window === window.top"))
        except Exception:
            return True

    def _set_active_flow_context(
        self,
        context: Page | Frame | Locator | None,
        *,
        page: Page | None,
        source: str,
    ) -> Page | Frame | Locator | None:
        if context is None:
            return None
        if self._looks_like_top_page_body_context(context):
            self._record_timeline_event("dashboard_body_discarded_as_flow_context", source=source)
            return None
        current_page = page or (context.page if isinstance(context, Locator) else context.page if hasattr(context, "page") else None)
        if current_page is None:
            return context
        self._active_flow_context = self._build_active_flow_context(
            page=current_page,
            root=context,
            source=source,
            stage="flow",
        )
        self._record_run_stat("flow_context_detected", source=source, page_url=self._safe_page_url(current_page))
        self._observe_flow_state(context, page, f"active_flow_context:{source}")
        return context

    def _get_active_flow_context(
        self,
        page: Page,
        *,
        fallback_root: Page | Frame | Locator | None = None,
    ) -> Page | Frame | Locator | None:
        active_context = self._active_flow_context
        page_url = self._safe_page_url(page)
        if active_context is not None and active_context.is_valid():
            return active_context.root
        if not hasattr(page, "locator") and active_context is not None:
            return active_context.root
        if active_context is not None:
            self._record_run_stat("flow_context_lost", url=page_url)
            self._record_timeline_event("flow_context_lost", url=page_url)
        self._active_flow_context = None
        reacquired = resolve_live_flow_context(
            page,
            candidates=[
                (fallback_root, "fallback_root_reacquired"),
                (self._find_any_live_flow_frame(page), "live_flow_frame_reacquired"),
            ],
            stage="reacquired",
        )
        if reacquired is None:
            return None
        self._active_flow_context = reacquired
        self._record_run_stat("flow_context_reacquired", source=reacquired.source, url=page_url)
        self._record_timeline_event("flow_context_reacquired", source=reacquired.source, url=page_url)
        return reacquired.root

    def _context_has_block_details(self, root: Page | Frame | Locator) -> bool:
        normalized_text = self._normalized_root_text(root)
        return self._root_looks_like_block(normalized_text, root)

    def _capture_block_snapshot_text(self, root: Page | Frame | Locator, page: Page) -> str:
        if self._looks_like_body_context(root):
            # Aqui habia un emit_progress(None, ...) que no hacia nada:
            # emit_progress sale en seco si el callback es None. Era, ademas,
            # una de las dos ultimas diferencias con ready4drive.
            return ""
        return self._safe_root_text(root)

    def _get_supported_action_specs(self) -> tuple[EspecificacionDeAccion, ...]:
        return (
            EspecificacionDeAccion(
                "He llegado Instantaneas",
                (
                    "He llegado Instantaneas",
                    "He llegado Instantáneas",
                    "He llegado Instantaneo",
                    "He llegado Instantáneo",
                    "I'm here instant offers",
                    "I've arrived instant",
                    "Eu cheguei Instantaneo",
                    "Eu cheguei Instantâneo",
                    "Oferta instantánea",
                    "Oferta instantânea",
                    "Instant offer",
                ),
                (
                    "he llegado instantaneas",
                    "he llegado instantaneo",
                    "i'm here instant offers",
                    "i've arrived instant",
                    "i arrived snapshots",
                    "i arrived instant snapshots",
                    "eu cheguei instantaneo",
                    "cheguei instantaneas",
                    "oferta instantanea",
                    "instant offer",
                ),
                (("he", "i'm", "i've", "eu", "cheguei"), ("llegado", "here", "arrived", "cheguei"), ("instantaneas", "instantaneo", "instant", "snapshots", "offers")),
                ("selfie", "ruta", "route", "rota"),
            ),
            EspecificacionDeAccion(
                "He llegado",
                ("He llegado", "I'm here", "I've arrived", "I arrived", "Eu cheguei", "Cheguei"),
                ("he llegado", "i'm here", "i've arrived", "i arrived", "eu cheguei", "cheguei"),
                (("he llegado", "i'm here", "i've arrived", "i arrived", "eu cheguei", "cheguei"),),
                (
                    "instantaneas", "instantaneo", "instant", "snapshots", "offers", "selfie", "ruta", "route", "rota",
                    *self._AUTO_HE_LLEGADO,
                ),
            ),
            EspecificacionDeAccion(
                "Selfie en ruta",
                ("Selfie en ruta", "In route selfie", "Route selfie", "Selfie on route", "Selfie na rota", "Selfie em rota"),
                ("selfie en ruta", "in route selfie", "route selfie", "selfie on route", "selfie on the way", "selfie na rota", "selfie em rota"),
                (("selfie",), ("ruta", "route", "way", "rota")),
            ),
        )

    def execute(self, request: ProcessExecutionRequest, *, local_config: LocalConfig, progress_callback: ProgressCallback | None = None) -> SiteExecutionResult:
        return self.execute_traditional(
            request,
            local_config=local_config,
            progress_callback=progress_callback,
        )

    def execute_traditional(
        self,
        request: ProcessExecutionRequest,
        *,
        local_config: LocalConfig,
        progress_callback: ProgressCallback | None = None,
    ) -> SiteExecutionResult:
        normalized_request = request.model_copy(update={"execution_mode": "traditional"})
        self._preparar_diagnostico(normalized_request)
        return self._execute_traditional(
            normalized_request,
            local_config=local_config,
            progress_callback=progress_callback,
        )

    def _execute_traditional(
        self,
        request: ProcessExecutionRequest,
        *,
        local_config: LocalConfig,
        progress_callback: ProgressCallback | None,
    ) -> SiteExecutionResult:
        return self._execute_pipeline(
            request,
            local_config=local_config,
            progress_callback=progress_callback,
        )

    def _execute_pipeline(self, request: ProcessExecutionRequest, *, local_config: LocalConfig, progress_callback: ProgressCallback | None) -> SiteExecutionResult:
        self._reset_process_debug_state()
        self._reset_photo_cleanup_registry()
        self._mark_phase_timing("process_started", process_id=getattr(request, "process_id", None))
        self._record_run_stat("process_started", process_id=getattr(request, "process_id", None))
        self._photo_service.validate_atomic_reservation_support()
        process_id = getattr(request, "process_id", None)
        self._mark_phase_timing("browser_open_started", engine="traditional")
        self._record_run_stat("browser_open_started", engine="traditional")
        session = self._browser_manager.open_clean_session(
            keep_open=local_config.keep_browser_open,
            window_size=(
                local_config.browser_window_width,
                local_config.browser_window_height,
            ),
            zoom_percent=local_config.browser_zoom_percent,
        )
        self._mark_phase_timing("browser_open_done")
        self._record_run_stat("browser_open_done")
        reserved_photo: ReservedPhoto | None = None
        prepared_photo: BackgroundPhotoPreparation | None = None
        selfie_retry_count = 0
        deepfakescore_activated = False
        self._final_submit_already_clicked = False
        self._final_submit_fast_clicked_at = None
        self._latest_block_snapshot_text = ""
        self._active_flow_context = None
        page = session.page
        page_timeout_ms = max(local_config.page_timeout_seconds, 1) * 1000
        action_timeout_ms = max(local_config.action_timeout_seconds, 1) * 1000
        action_spec = self._get_action_spec(request.action_name)
        try:
            self.emit_progress(
                progress_callback,
                phase="engine",
                message=f"creando sesion limpia para {self.site_name}",
            )
            self.emit_progress(
                progress_callback,
                phase="engine",
                message="cache-only no disponible, usando modo limpio",
            )
            self.emit_progress(
                progress_callback,
                phase="engine",
                message="Motor de flujo activo: Tradicional.",
            )
            self.emit_progress(progress_callback, phase="login", message=f"Abriendo {self.site_name}/login y esperando solo el formulario minimo...")
            self._mark_phase_timing("login_started", url=self._ENTRY_URL)
            self._record_run_stat("login_started", url=self._ENTRY_URL)
            self._open_login(page, timeout_ms=max(page_timeout_ms, self._LOGIN_TIMEOUT_MS))
            cleanup_report = session.clear_auth_state(page=page)
            self._record_timeline_event("session_state_cleared", **cleanup_report)
            self.emit_progress(progress_callback, phase="login", message="estado de sesión limpiado")
            self.emit_progress(progress_callback, phase="login", message="login limpio confirmado")
            page.set_default_timeout(max(page_timeout_ms, action_timeout_ms))
            login_result = self._perform_login(page, request=request, progress_callback=progress_callback, timeout_ms=max(page_timeout_ms, self._LOGIN_TIMEOUT_MS))
            if login_result is not None:
                self._mark_phase_timing("process_finished", success=login_result.success, final_status=login_result.final_status, phase=login_result.phase)
                self._record_run_stat("process_finished", success=login_result.success, final_status=login_result.final_status, phase=login_result.phase)
                self._emit_timing_summary(progress_callback)
                return login_result
            self._mark_phase_timing("login_done", url=self._safe_page_url(page))
            self._record_run_stat("login_done", url=self._safe_page_url(page))
            self.emit_progress(
                progress_callback,
                phase="account_selection",
                message="Validacion de cuenta omitida. Continuando directo al flujo.",
            )
            owner_selfie_path = self._owner_selfie_upload_path(request)
            prepared_photo = None
            if owner_selfie_path is None:
                prepared_photo = self._start_background_photo_preparation(
                    process_id=process_id,
                    progress_callback=progress_callback,
                )
            else:
                self._record_timeline_event("owner_selfie_primary_upload_enabled", path=str(owner_selfie_path))
                self._record_run_stat("owner_selfie_primary_upload_enabled", path=str(owner_selfie_path))
                self.emit_progress(progress_callback, phase="photo_prepare", message="Selfie titular activa: se usara esa foto en el input principal.")
            self.emit_progress(progress_callback, phase="initial_action", message=f"Resolviendo la accion inicial '{action_spec.ui_name}' segun idioma y estructura...")
            frame_count_before_action = len(page.frames)
            self._mark_phase_timing("initial_action_started", action=action_spec.ui_name)
            self._record_run_stat("initial_action_started", action=action_spec.ui_name)
            self._click_action_card(page, action_spec)
            self._mark_phase_timing("initial_action_clicked", action=action_spec.ui_name, url=self._safe_page_url(page))
            self._record_run_stat("initial_action_clicked", action=action_spec.ui_name, url=self._safe_page_url(page))
            self.emit_progress(progress_callback, phase="initial_action", message="Accion inicial presionada.")
            self.emit_progress(progress_callback, phase="iframe_entry", message="Esperando carga del flujo He llegado dentro del iframe...")
            self._mark_phase_timing("iframe_wait_started", source="flow_root")
            flow_root = self._wait_for_flow_root(
                page,
                action_spec,
                timeout_ms=max(action_timeout_ms, self._POST_ACTION_TIMEOUT_MS),
                expected_min_frame_count=frame_count_before_action + 1,
                session=session,
            )
            self._mark_phase_timing("iframe_detected", source="flow_root", url=self._safe_page_url(page))
            self._record_run_stat("iframe_detected", source="flow_root", url=self._safe_page_url(page))
            primary_flow_root = self._resolve_primary_flow_root(page, flow_root)
            self._set_active_flow_context(primary_flow_root, page=page, source="flow_root_detected")
            self.emit_progress(progress_callback, phase="iframe_entry", message=flow_root.description)
            self.emit_progress(progress_callback, phase="iframe_entry", message="contexto activo del flujo detectado")
            self.emit_progress(progress_callback, phase="iframe_entry", message="leyendo solo contexto activo del flujo")
            if flow_root.is_iframe:
                self.emit_progress(progress_callback, phase="iframe_entry", message="Iframe He llegado detectado.")
                self.emit_progress(progress_callback, phase="iframe_entry", message="Iframe He llegado seleccionado como contexto principal del flujo.")
            else:
                self.emit_progress(progress_callback, phase="iframe_entry", message="No aparecio un iframe claro; se mantiene el mejor contexto disponible del flujo.")
            self.emit_progress(progress_callback, phase="iframe_entry", message="Verificando disponibilidad real dentro del flujo activo...")
            no_block_message = self._detect_no_block(
                primary_flow_root,
                page=page,
                timeout_ms=self._SHORT_WAIT_MS,
                baseline_frame_count=frame_count_before_action,
            )
            if no_block_message is not None:
                self._mark_phase_timing("process_finished", success=False, final_status="no_block", phase="block_check")
                self._record_run_stat("process_finished", success=False, final_status="no_block", phase="block_check")
                self._emit_timing_summary(progress_callback)
                return SiteExecutionResult(success=False, message=no_block_message, final_status="no_block", phase="block_check")
            self.emit_progress(progress_callback, phase="iframe_entry", message="Flujo embebido disponible.")
            result = self._execute_iframe_flow(
                session=session,
                page=page,
                flow_root=primary_flow_root,
                progress_callback=progress_callback,
                action_timeout_ms=min(page_timeout_ms, action_timeout_ms),
                block_wait_ms=max(page_timeout_ms, self._BLOCK_WAIT_MS),
                max_selfie_retries=local_config.max_selfie_retries,
                process_id=process_id,
                prepared_photo=prepared_photo,
                owner_selfie_path=owner_selfie_path,
            )
            self._mark_phase_timing("process_finished", success=result.success, final_status=result.final_status, phase=result.phase)
            self._record_run_stat("process_finished", success=result.success, final_status=result.final_status, phase=result.phase)
            self._emit_timing_summary(progress_callback)
            return result
        except ErrorDeFlujo as exc:
            if self._final_submit_resolved() and exc.phase != "final_result":
                return self._resultado_tras_clic_final(exc, selfie_retry_count=selfie_retry_count, deepfakescore_activated=deepfakescore_activated)
            self._mark_phase_timing("process_finished", success=False, final_status=exc.final_status, phase=exc.phase)
            self._record_run_stat("process_finished", success=False, final_status=exc.final_status, phase=exc.phase)
            self._emit_timing_summary(progress_callback)
            return SiteExecutionResult(success=False, message=exc.message, final_status=exc.final_status, phase=exc.phase, selfie_retry_count=selfie_retry_count, deepfakescore_activated=deepfakescore_activated, reserved_photo_id=reserved_photo.photo_id if reserved_photo else None)
        except Exception as exc:
            if self._final_submit_resolved():
                return self._resultado_tras_clic_final(exc, selfie_retry_count=selfie_retry_count, deepfakescore_activated=deepfakescore_activated)
            if self._is_cancel_requested():
                # ProcessService registra la corrida como "cancelled"; el
                # finally de abajo libera la foto y cierra la sesion.
                raise
            self._mark_phase_timing("process_finished", success=False, final_status="failed", phase="unexpected")
            self._record_run_stat("process_finished", success=False, final_status="failed", phase="unexpected")
            self._emit_timing_summary(progress_callback)
            return SiteExecutionResult(success=False, message=f"Fallo en flujo real de {self.site_name}: {self._sin_token(exc)}", final_status="failed", phase="unexpected", selfie_retry_count=selfie_retry_count, deepfakescore_activated=deepfakescore_activated, reserved_photo_id=reserved_photo.photo_id if reserved_photo else None)
        finally:
            try:
                with suppress(Exception):
                    cleanup_report = session.clear_auth_state(page=page)
                    self._record_timeline_event("session_state_cleared_on_finish", **cleanup_report)
                # Limpieza final: idempotente y sin propagar. Antes consume_photo y
                # delete_local_copy quedaban fuera del suppress, y una excepcion aqui
                # sustituia el resultado de una corrida que si habia completado.
                self._discard_background_photo(prepared_photo, progress_callback=progress_callback)
                if reserved_photo is not None:
                    self._cleanup_reserved_photo(
                        reserved_photo,
                        uploaded=True,
                        progress_callback=progress_callback,
                    )
            finally:
                session.close()

    def _execute_iframe_flow(
        self,
        *,
        session=None,
        page: Page,
        flow_root: Page | Frame | Locator,
        progress_callback: ProgressCallback | None,
        action_timeout_ms: int,
        block_wait_ms: int,
        max_selfie_retries: int,
        process_id: str | None = None,
        prepared_photo: BackgroundPhotoPreparation | None = None,
        owner_selfie_path: Path | None = None,
    ) -> SiteExecutionResult:
        reserved_photo: ReservedPhoto | None = None
        selfie_retry_count = 0
        deepfakescore_activated = False
        self._set_active_flow_context(flow_root, page=page, source="iframe_flow_start")
        self.emit_progress(progress_callback, phase="selfie_stage", message="Usando el iframe de He llegado como contexto principal.")
        self.emit_progress(progress_callback, phase="selfie_stage", message="Validacion de cuenta omitida. Continuando directo al flujo.")
        self._record_engine_resolution(session, None, phase="selfie_stage", source="polling tradicional", note="selfie_stage")
        self.emit_progress(progress_callback, phase="selfie_stage", message="selfie_stage resuelto por polling tradicional")
        try:
            block_context, reserved_photo, selfie_retry_count, deepfakescore_activated = self._complete_selfie_until_block(
                flow_root,
                page=page,
                progress_callback=progress_callback,
                action_timeout_ms=action_timeout_ms,
                block_wait_ms=block_wait_ms,
                max_selfie_retries=max_selfie_retries,
                process_id=process_id,
                prepared_photo=prepared_photo,
                owner_selfie_path=owner_selfie_path,
                session=session,
            )
            self._set_active_flow_context(block_context, page=page, source="block_context_ready")
            # Antes del clic: lo que la pagina principal ya decia no confirma nada.
            self._exitos_previos_en_pagina = self._marcadores_de_exito_en_pagina(page)
            self._observe_flow_state(block_context, page, "block_context_ready")
            active_context = self._get_active_flow_context(
                page,
                fallback_root=self._resolve_block_context(page, block_context) or block_context,
            ) or block_context
            final_submit_already_clicked = self._try_fast_click_final_from_flow_context(
                page,
                active_context,
                progress_callback,
                source="flow_context_block_ready",
            )
            self.emit_progress(progress_callback, phase="block_read", message="Bloque detectado. Leyendo informacion del bloque...")
            if final_submit_already_clicked:
                station_name, block_price, block_time, block_duration = self._read_block_data_from_snapshot_text(
                    getattr(self, "_latest_block_snapshot_text", "") or self._capture_block_snapshot_text(active_context, page)
                )
            else:
                station_name, block_price, block_time, block_duration = self._read_block_data(active_context, page=page)
            self.emit_progress(
                progress_callback,
                phase="block_read",
                message=(
                    f"Datos del bloque guardados. Estacion: {station_name}. "
                    f"Precio: {block_price}. Horario: {block_time}. Duracion: {block_duration}."
                ),
            )
            self.emit_progress(progress_callback, phase="block_read", message=f"Reintentos de selfie: {selfie_retry_count}.")
            final_context = self._resolve_block_context(page, active_context) or active_context
            final_button_count = self._count_final_submit_buttons(final_context)
            self._observe_flow_state(final_context, page, "final_button_detected")
            self.emit_progress(progress_callback, phase="final_submit", message=f"Boton final He llegado detectado. Candidatos encontrados: {final_button_count}.")
            if not final_submit_already_clicked:
                self.emit_progress(progress_callback, phase="final_submit", message="Presionando boton final He llegado...")
                final_context = self._submit_final(
                    active_context,
                    page=page,
                    progress_callback=progress_callback,
                    session=session,
                )
            self.emit_progress(progress_callback, phase="final_submit", message="Boton final He llegado presionado y validado.")
            self.emit_progress(progress_callback, phase="final_result", message="Esperando resultado final en iframe...")
            # La URL se captura aqui, en el momento del evento, y con
            # `_safe_page_url`: `page.url` puede lanzar si la pagina se cerro o
            # navego durante el resultado final, y una copia cacheada al entrar
            # al flujo reporta la URL de ANTES del envio. Cada sitio hacia una
            # de las dos cosas, y ninguna era correcta.
            self._mark_phase_timing("final_result_started", url=self._safe_page_url(page))
            self._record_run_stat("final_result_started", url=self._safe_page_url(page))
            result = self._detect_final_result(
                final_context,
                page=page,
                timeout_ms=max(action_timeout_ms, self._BLOCK_WAIT_MS),
                station_name=station_name,
                block_price=block_price,
                block_time=block_time,
                block_duration=block_duration,
                selfie_retry_count=selfie_retry_count,
                deepfakescore_activated=deepfakescore_activated,
                reserved_photo=reserved_photo,
                progress_callback=progress_callback,
                session=session,
            )
            self._mark_phase_timing("final_result_done", success=result.success, final_status=result.final_status, url=self._safe_page_url(page))
            self._record_run_stat("final_result_done", success=result.success, final_status=result.final_status, url=self._safe_page_url(page))
            self._observe_flow_state(final_context, page, "final_result_detected")
            self._last_process_debug_export = {
                "last_url": self._safe_page_url(page),
                "final_status": result.final_status,
                "success": result.success,
                "timing_summary": self._build_timing_summary(),
                "timing_summary_text": self._build_timing_summary_text(),
                "flow_state_detector": self._build_flow_state_detector_export(),
            }
            return result
        except ErrorDeFlujo as exc:
            with suppress(Exception):
                self._observe_flow_state(self._get_active_flow_context(page, fallback_root=flow_root) or flow_root, page, f"error:{exc.phase}")
            # Un error declarado por el sitio tras el clic llega con
            # phase="final_result" y se respeta.
            if self._final_submit_resolved() and exc.phase != "final_result":
                return self._resultado_tras_clic_final(exc, selfie_retry_count=selfie_retry_count, deepfakescore_activated=deepfakescore_activated, reserved_photo_id=reserved_photo.photo_id if reserved_photo else None)
            return SiteExecutionResult(success=False, message=exc.message, final_status=exc.final_status, phase=exc.phase, selfie_retry_count=selfie_retry_count, deepfakescore_activated=deepfakescore_activated, reserved_photo_id=reserved_photo.photo_id if reserved_photo else None)
        except Exception as exc:
            with suppress(Exception):
                self._observe_flow_state(self._get_active_flow_context(page, fallback_root=flow_root) or flow_root, page, "error:unexpected")
            if self._final_submit_resolved():
                return self._resultado_tras_clic_final(exc, selfie_retry_count=selfie_retry_count, deepfakescore_activated=deepfakescore_activated, reserved_photo_id=reserved_photo.photo_id if reserved_photo else None)
            if self._is_cancel_requested():
                raise
            return SiteExecutionResult(success=False, message=f"Fallo en flujo real de {self.site_name}: {self._sin_token(exc)}", final_status="failed", phase="unexpected", selfie_retry_count=selfie_retry_count, deepfakescore_activated=deepfakescore_activated, reserved_photo_id=reserved_photo.photo_id if reserved_photo else None)
        finally:
            if reserved_photo is not None:
                # Idempotente: si el bucle ya la cerro, esto no repite nada, y nunca
                # propaga una excepcion que sustituya al resultado de la corrida.
                self._cleanup_reserved_photo(
                    reserved_photo,
                    uploaded=True,
                    progress_callback=progress_callback,
                )

    def _perform_login(self, page: Page, *, request: ProcessExecutionRequest, progress_callback: ProgressCallback | None, timeout_ms: int) -> SiteExecutionResult | None:
        self.emit_progress(progress_callback, phase="login", message="Pagina de login cargada.")
        self._fill_first(page, self._selectors.login_phone, request.phone_number)
        self._fill_first(page, self._selectors.login_password, request.password)
        self.emit_progress(progress_callback, phase="login", message="Credenciales completadas.")
        self._press_login_submit(page)
        self.emit_progress(progress_callback, phase="login", message="Boton de ingresar presionado.")
        login_outcome = self._wait_for_login_outcome(page, timeout_ms=timeout_ms)
        if login_outcome == "failure":
            return SiteExecutionResult(success=False, message=f"Login fallido: {self.site_name} reporto contrasena incorrecta o credenciales invalidas.", final_status="login_failed", phase="login")
        if login_outcome == "no_response":
            return SiteExecutionResult(success=False, message="Login fallido: el boton de ingresar no genero respuesta visible.", final_status="failed", phase="login")
        if login_outcome != "success":
            return SiteExecutionResult(success=False, message="Login fallido: no aparecieron acciones validas ni una respuesta clara tras enviar credenciales.", final_status="login_failed", phase="login")
        self.emit_progress(progress_callback, phase="login", message="Login exitoso.")
        return None

    def _wait_for_login_outcome(self, page: Page, *, timeout_ms: int) -> str:
        deadline = monotonic() + (timeout_ms / 1000)
        no_response_deadline = monotonic() + (min(timeout_ms, self._LOGIN_NO_RESPONSE_MS) / 1000)
        while monotonic() < deadline:
            self._raise_if_cancelled()
            if self._has_any_text_now(page, self._selectors.login_failure_texts):
                return "failure"
            if self._has_any_action_card_now(page):
                return "success"
            if monotonic() >= no_response_deadline and self._is_login_form_ready(page) and self._is_login_submit_available(page):
                return "no_response"
            self._wait_interval(page, self._POLL_MS)
        if self._is_login_form_ready(page) and self._is_login_submit_available(page):
            return "no_response"
        return "timeout"

    def _open_login(self, page: Page, *, timeout_ms: int) -> None:
        page.goto(self._ENTRY_URL, wait_until="domcontentloaded", timeout=timeout_ms)
        self._first_locator(page, self._selectors.login_phone, timeout_ms=min(timeout_ms, 3_000))
        self._first_locator(page, self._selectors.login_password, timeout_ms=min(timeout_ms, 3_000))

    def _press_login_submit(self, page: Page) -> None:
        submit = self._find_login_submit(page)
        if submit is None:
            raise ErrorDeFlujo("login", f"No se encontro el boton real de ingresar en {self.site_name}.")
        try:
            submit.scroll_into_view_if_needed(timeout=1_000)
        except Exception:
            pass
        self._wait_for_enabled(submit, timeout_ms=2_000, phase="login", error_message=f"El boton de ingresar sigue deshabilitado en {self.site_name}.")
        try:
            submit.click(timeout=1_500)
            return
        except Exception:
            pass
        try:
            submit.click(timeout=1_500, force=True)
            return
        except Exception:
            pass
        try:
            submit.press("Enter")
            return
        except Exception as exc:
            raise ErrorDeFlujo("login", f"No se pudo presionar el boton real de ingresar en {self.site_name}.") from exc

    def _find_login_submit(self, page: Page) -> Locator | None:
        for selector in self._selectors.login_submit:
            locator = page.locator(selector).first
            try:
                locator.wait_for(state="visible", timeout=700)
                return locator
            except Exception:
                continue
        form = self._find_login_form(page)
        if form is None:
            return None
        for selector in self._selectors.login_submit:
            locator = form.locator(selector).first
            try:
                locator.wait_for(state="visible", timeout=500)
                return locator
            except Exception:
                continue
        return self._best_login_submit_candidate(form)

    def _find_login_form(self, page: Page) -> Locator | None:
        phone = self._try_first_locator(page, self._selectors.login_phone, timeout_ms=700)
        password = self._try_first_locator(page, self._selectors.login_password, timeout_ms=700)
        for field in (phone, password):
            if field is None:
                continue
            try:
                form = field.locator("xpath=ancestor::form[1]").first
                form.wait_for(state="attached", timeout=400)
                return form
            except Exception:
                continue
        return None

    def _best_login_submit_candidate(self, root: Locator) -> Locator | None:
        candidates = root.locator("button, input[type='submit'], [role='button']")
        count = candidates.count()
        best_locator: Locator | None = None
        best_score = 0
        for index in range(count):
            locator = candidates.nth(index)
            if not self._is_visible(locator):
                continue
            score = self._score_login_submit_candidate(locator)
            if score > best_score:
                best_score = score
                best_locator = locator
        return best_locator if best_score > 0 else None

    def _score_login_submit_candidate(self, locator: Locator) -> int:
        text = self._candidate_text(locator)
        score = 0
        if "submit" in text:
            score += 100
        for token in self._selectors.login_submit_texts:
            normalized = self._normalize_text(token)
            if normalized and normalized in text:
                score += 80
        try:
            if locator.get_attribute("type") == "submit":
                score += 120
        except Exception:
            pass
        return score

    def _get_action_spec(self, action_name: str) -> EspecificacionDeAccion:
        normalized_name = self._normalize_text(action_name)
        specs = self._get_supported_action_specs()
        for spec in specs:
            if normalized_name in {self._normalize_text(spec.ui_name), *(self._normalize_text(alias) for alias in spec.aliases)}:
                return spec
        allowed = ", ".join(spec.ui_name for spec in specs)
        raise RuntimeError(f"Accion de {self.site_name} no soportada: '{action_name}'. Opciones validas: {allowed}")

    def _recuadros_del_flujo(self, pagina) -> list:
        return [f for f in pagina.frames if f != pagina.main_frame and self._frame_looks_like_flow(f)]

    def _buscar_tarjeta_de_accion(
        self, page: Page, action_spec: EspecificacionDeAccion
    ) -> tuple[Locator | None, int, list[str]]:
        candidates = self._action_card_candidates(page)
        best_locator: Locator | None = None
        best_score = best_length = 0
        textos: list[str] = []
        for index in range(candidates.count()):
            locator = candidates.nth(index)
            if not self._locator_is_clickable_candidate(locator):
                continue
            text = self._candidate_text(locator)
            if text:
                textos.append(text)
            score = self._score_action_match(text, action_spec)
            # A igualdad de puntos gana el texto mas corto: el boton antes que
            # la tarjeta que lo contiene.
            if score > best_score or (score == best_score and score > 0 and len(text) < best_length):
                best_locator, best_score, best_length = locator, score, len(text)
        return best_locator, best_score, textos

    def _repetir_accion_inicial(self, page: Page, action_spec: EspecificacionDeAccion) -> bool:
        """Vuelve a pulsar la accion si el primer click se perdio en un aviso.

        Solo si no se abrio nada (ni dialogo ni iframe del flujo) y con un
        click normal, nunca forzado.
        """

        if self._hay_dialogo_abierto(page) or self._has_any_selector_now(page, self._selectors.flow_iframe_selectors):
            return False
        try:
            tarjeta, puntos, _textos = self._buscar_tarjeta_de_accion(page, action_spec)
            if tarjeta is None or puntos < 80:
                return False
            tarjeta.click(timeout=2_000)
        except Exception:  # noqa: BLE001 - se reintenta en la siguiente vuelta
            return False
        self._record_timeline_event("accion_inicial_repetida", action=action_spec.ui_name)
        self._record_run_stat("accion_inicial_repetida", action=action_spec.ui_name)
        return True

    def _click_action_card(self, page: Page, action_spec: EspecificacionDeAccion) -> None:
        deadline = monotonic() + (self._ACTION_BUTTON_TIMEOUT_MS / 1000)
        best_locator: Locator | None = None
        best_score = 0
        last_seen_texts: list[str] = []
        while monotonic() < deadline:
            self._raise_if_cancelled()
            self._despejar_avisos_del_panel(page)
            best_locator, best_score, last_seen_texts = self._buscar_tarjeta_de_accion(page, action_spec)
            if best_locator is not None and best_score >= 80:
                self._click_locator_resilient(
                    best_locator,
                    phase="action_select",
                    error_message=f"No se pudo presionar la accion '{action_spec.ui_name}' en {self.site_name}.",
                )
                return
            self._wait_interval(page, self._POLL_MS)
        if best_locator is not None and best_score > 0:
            self._click_locator_resilient(
                best_locator,
                phase="action_select",
                error_message=f"No se pudo presionar la accion '{action_spec.ui_name}' en {self.site_name}.",
            )
            return
        seen = ", ".join(dict.fromkeys(last_seen_texts[:10])) or "sin textos visibles"
        raise ErrorDeFlujo("action_select", f"No se encontro la accion '{action_spec.ui_name}' con variantes por idioma. Textos visibles: {seen}")

    def _wait_for_flow_root(self, page: Page, action_spec: EspecificacionDeAccion, *, timeout_ms: int, expected_min_frame_count: int = 0, session=None) -> FlowRoot:
        started_at = monotonic()
        deadline = monotonic() + (timeout_ms / 1000)
        repeticiones = 0
        repetir_desde = started_at + self._REPETIR_ACCION_TRAS_S
        while monotonic() < deadline:
            self._raise_if_cancelled()
            if self._cerrar_dialogos_ajenos(page, momento="espera_flujo"):
                # Un aviso abierto se traga el click de la accion: si habia
                # uno, no se espera para repetirlo.
                repetir_desde = monotonic()
            ready_root = self._find_pre_selfie_context_now(page)
            if ready_root is not None:
                self._record_engine_resolution(session, None, phase="iframe_entry", source="polling tradicional", note="pre_selfie_ready")
                return FlowRoot(
                    root=ready_root,
                    phase="iframe_detect" if ready_root is not page else "modal_check",
                    description="Pantalla de verificacion detectada.",
                    is_iframe=ready_root is not page,
                )
            frame = self._find_action_frame(page, action_spec, expected_min_frame_count=expected_min_frame_count)
            modal = self._find_action_modal(page, action_spec)
            modal_score = self._score_modal_root(modal, action_spec) if modal is not None else 0
            frame_score = self._score_frame(frame, action_spec) if frame is not None else 0
            if frame is not None and frame_score >= max(modal_score, 6):
                self._record_engine_resolution(session, None, phase="iframe_entry", source="polling tradicional", note="iframe_entry")
                return FlowRoot(root=frame, phase="iframe_detect", description=f"Pantalla siguiente detectada dentro del iframe {self._describe_frame(frame)}.", is_iframe=True)
            if modal is not None and modal_score > 0:
                self._record_engine_resolution(session, None, phase="iframe_entry", source="polling tradicional", note="iframe_entry")
                return FlowRoot(root=modal, phase="modal_check", description="Pantalla siguiente detectada en el DOM principal.", is_iframe=False)
            elapsed_ms = (monotonic() - started_at) * 1000
            if elapsed_ms >= self._NO_BLOCK_GRACE_MS and not self._has_positive_flow_signal(page, baseline_frame_count=max(expected_min_frame_count - 1, 0)):
                no_block_frame = self._find_frame_with_text(page, self._selectors.no_block_texts)
                if no_block_frame is not None:
                    return FlowRoot(root=no_block_frame, phase="iframe_detect", description=f"Mensaje de bloque detectado dentro del iframe {self._describe_frame(no_block_frame)}.", is_iframe=True)
                if self._has_any_text_now(page, self._selectors.no_block_texts):
                    return FlowRoot(root=page, phase="modal_check", description="Pantalla siguiente detectada en el DOM principal mediante mensaje de bloque.", is_iframe=False)
            if repeticiones < self._MAX_REPETICIONES_DE_ACCION and monotonic() >= repetir_desde:
                if monotonic() >= repetir_desde + 2:
                    # Lleva rato delante y no es ninguna pantalla conocida del
                    # flujo: es un aviso nuevo.
                    self._cerrar_dialogos_ajenos(page, momento="espera_flujo_atascada", antes_de_empezar=True)
                if self._repetir_accion_inicial(page, action_spec):
                    repeticiones += 1
                    repetir_desde = monotonic() + self._REPETIR_ACCION_TRAS_S
                    deadline = max(deadline, monotonic() + self._POST_ACTION_TIMEOUT_MS / 1000)
            self._wait_interval(page, self._POLL_MS)
        raise ErrorDeFlujo("iframe_detect", "No se detecto la siguiente pantalla despues del boton inicial. Se revisaron modal principal e iframes visibles, pero no aparecieron Cuenta prestada, carga de foto ni mensajes de bloque.", final_status="iframe_failed")

    def _resolve_primary_flow_root(self, page: Page, flow_root: FlowRoot) -> Page | Frame | Locator:
        if flow_root.is_iframe and not isinstance(flow_root.root, Locator):
            return flow_root.root
        iframe_root = self._find_any_live_flow_frame(page)
        if iframe_root is not None:
            return iframe_root
        return flow_root.root

    def _find_action_modal(self, page: Page, action_spec: EspecificacionDeAccion) -> Locator | None:
        for selector in self._selectors.modal_roots:
            roots = page.locator(selector)
            count = roots.count()
            for index in range(count):
                root = roots.nth(index)
                if not self._is_visible(root):
                    continue
                text = self._normalized_locator_text(root)
                if not text:
                    continue
                if self._contains_any(text, self._selectors.account_markers) or self._contains_any(text, self._selectors.no_block_texts):
                    return root
                if self._score_action_match(text, action_spec) > 0:
                    return root
        return None

    def _score_modal_root(self, modal: Locator | None, action_spec: EspecificacionDeAccion) -> int:
        if modal is None:
            return 0
        text = self._normalized_locator_text(modal)
        if not text:
            return 0
        score = 0
        if self._contains_any(text, self._selectors.account_markers):
            score += 5
        if self._contains_any(text, self._selectors.no_block_texts):
            score += 3
        if self._has_any_selector_now(modal, self._selectors.photo_inputs):
            score += 4
        if self._contains_any(text, self._selectors.continue_texts):
            score += 2
        if self._score_action_match(text, action_spec) > 0:
            score += 1
        return score

    def _find_action_frame(self, page: Page, action_spec: EspecificacionDeAccion, *, expected_min_frame_count: int = 0) -> Frame | None:
        visible_frame_count = len(page.frames)
        if expected_min_frame_count > 0 and visible_frame_count < expected_min_frame_count:
            return None
        best_frame: Frame | None = None
        best_score = 0
        for frame in page.frames:
            if frame == page.main_frame:
                continue
            score = self._score_frame(frame, action_spec)
            if score > best_score:
                best_score = score
                best_frame = frame
        if best_score >= 6:
            return best_frame
        return None

    def _find_frame_with_text(self, page: Page, texts: tuple[str, ...]) -> Frame | None:
        for frame in page.frames:
            if frame == page.main_frame:
                continue
            if self._has_any_text_now(frame, texts):
                return frame
        return None

    def _score_frame(self, frame: Frame, action_spec: EspecificacionDeAccion) -> int:
        text = self._normalized_root_text(frame)
        if not text:
            score = 0
        else:
            score = 0
            if self._contains_any(text, self._selectors.account_markers):
                score += 4
            if self._contains_any(text, self._selectors.no_block_texts):
                score += 3
            if self._contains_any(text, self._selectors.continue_texts):
                score += 2
            if self._score_action_match(text, action_spec) > 0:
                score += 1
        frame_url = self._normalize_text((getattr(frame, "url", "") or "").strip())
        if "paripe.io/imhere-light" in frame_url:
            score += 10
        if "stripe.com" in frame_url and "paripe.io/imhere-light" in frame_url:
            score += 8
        if "stripe.network" in frame_url and "paripe.io/imhere-light" in frame_url:
            score += 8
        title = self._normalize_text(self._frame_title(frame))
        if title in {"he llegado", "i arrived", "cheguei"}:
            score += 6
        if self._has_any_selector_now(frame, self._selectors.photo_inputs):
            score += 3
        return score

    def _describe_frame(self, frame: Frame) -> str:
        frame_url = self._sin_token((getattr(frame, "url", "") or "").strip())
        frame_title = self._frame_title(frame)
        if frame_url and frame_title:
            return f"{frame_title} ({frame_url})"
        return frame_url or frame_title or "<iframe sin url visible>"

    def _frame_title(self, frame: Frame) -> str:
        try:
            frame_element = frame.frame_element()
            return (frame_element.get_attribute("title") or "").strip()
        except Exception:
            return ""

    def _detect_no_block(self, root: Page | Frame | Locator, *, page: Page, timeout_ms: int, baseline_frame_count: int = 0) -> str | None:
        deadline = monotonic() + (timeout_ms / 1000)
        no_block_seen = False
        while monotonic() < deadline:
            if self._has_real_flow_signal(root, page):
                return None
            # El texto se mira ANTES que el numero de frames: el "no hay bloque"
            # sale dentro del iframe, que por si solo ya es un frame mas.
            if (
                self._has_any_text_now(root, self._selectors.no_block_texts)
                or self._has_any_text_now(page, self._selectors.no_block_texts)
                or self._find_frame_with_text(page, self._selectors.no_block_texts) is not None
            ):
                no_block_seen = True
            elif not no_block_seen and self._has_positive_flow_signal(page, baseline_frame_count=baseline_frame_count):
                return None
            self._wait_interval(page, self._POLL_MS)
        if no_block_seen and not self._has_real_flow_signal(root, page):
            return f"No hay bloque disponible en {self.site_name} para la accion seleccionada."
        return None

    def _has_real_flow_signal(self, root: Page | Frame | Locator, page: Page) -> bool:
        """Contenido propio del flujo: input de foto, botones o datos del bloque.

        No cuenta la URL ni que haya un frame mas: el iframe que dice "no hay
        bloque" tiene las dos cosas.
        """

        candidates = [root, page, *(frame for frame in page.frames if frame != page.main_frame)]
        verification_texts = self._selectors.verification_start_texts + self._selectors.owner_verification_texts
        for candidate in candidates:
            if self._root_has_positive_flow_signal(candidate) or self._has_any_text_now(candidate, verification_texts):
                return True
        return self._has_strong_block_signal(root)

    def _has_positive_flow_signal(self, page: Page, *, baseline_frame_count: int = 0) -> bool:
        if baseline_frame_count > 0 and len(page.frames) > baseline_frame_count:
            return True
        if self._root_has_positive_flow_signal(page):
            return True
        for frame in page.frames:
            if frame == page.main_frame:
                continue
            if self._frame_looks_like_flow(frame) or self._root_has_positive_flow_signal(frame):
                return True
        return False

    def _root_has_positive_flow_signal(self, root: Page | Frame | Locator) -> bool:
        normalized_text = self._normalized_root_text(root)
        if self._contains_any(normalized_text, self._selectors.account_markers + self._selectors.continue_texts):
            return True
        return self._has_any_selector_now(root, self._selectors.photo_inputs)

    def _frame_looks_like_flow(self, frame: Frame) -> bool:
        frame_url = self._normalize_text((getattr(frame, "url", "") or "").strip())
        if "paripe.io/imhere-light" in frame_url:
            return True
        if ("stripe.com" in frame_url or "stripe.network" in frame_url) and "paripe.io/imhere-light" in frame_url:
            return True
        return False






    def _try_locator(self, locator: Locator, selector: str) -> Locator | None:
        try:
            candidate = locator.locator(selector).first
            candidate.wait_for(state="attached", timeout=200)
            return candidate
        except Exception:
            return None

    def _try_click_candidate(self, locator: Locator, *, use_force: bool) -> bool:
        try:
            locator.wait_for(state="visible", timeout=700)
            locator.scroll_into_view_if_needed(timeout=700)
        except Exception:
            pass
        try:
            locator.click(timeout=1_000)
            return True
        except Exception:
            pass
        if not use_force:
            return False
        try:
            locator.click(timeout=1_000, force=True)
            return True
        except Exception:
            return False

    def _upload_photo(self, root: Page | Frame | Locator, *, reserved_photo: ReservedPhoto, timeout_ms: int, file_input: Locator | None = None) -> None:
        self._upload_photo_file(
            root,
            local_path=Path(reserved_photo.local_path),
            original_filename=reserved_photo.original_filename,
            timeout_ms=timeout_ms,
            file_input=file_input,
        )

    def _upload_photo_file(
        self,
        root: Page | Frame | Locator,
        *,
        local_path: Path,
        original_filename: str,
        timeout_ms: int,
        file_input: Locator | None = None,
    ) -> None:
        file_input = file_input or self._require_photo_input(root, timeout_ms=timeout_ms)
        file_input.set_input_files(local_path)
        if self._wait_for_uploaded_photo(root, file_input, original_filename=original_filename, timeout_ms=min(timeout_ms, 3_000)):
            return
        raise ErrorDeFlujo("photo_upload", "No se pudo confirmar que la foto quedo cargada antes de continuar.")







    def _continue_from_modal(self, root: Page | Frame | Locator, *, continue_button: Locator | None = None) -> None:
        continue_button = continue_button or self._require_continue_button(root)
        self._wait_for_enabled(continue_button, timeout_ms=2_000, phase="modal_continue", error_message=f"El boton equivalente a 'Continuar' sigue deshabilitado en {self.site_name}.")
        self._click_locator_resilient(continue_button, phase="modal_continue", error_message="No se pudo presionar el boton equivalente a 'Continuar' dentro del flujo activo.")
        if self._wait_for_post_continue_change(root, continue_button, timeout_ms=2_500):
            return
        raise ErrorDeFlujo("modal_continue", "No se detecto cambio visible despues de presionar 'Continuar'.")

    def _complete_selfie_until_block(
        self,
        root: Page | Frame | Locator,
        *,
        page: Page,
        progress_callback: ProgressCallback | None,
        action_timeout_ms: int,
        block_wait_ms: int,
        max_selfie_retries: int,
        process_id: str | None = None,
        prepared_photo: BackgroundPhotoPreparation | None = None,
        owner_selfie_path: Path | None = None,
        session=None,
    ) -> tuple[Page | Frame | Locator, ReservedPhoto | None, int, bool]:
        deepfakescore_activated = False
        current_root = root
        attempt = 1
        while True:
            # La foto preparada en segundo plano (la primera o la de un
            # reintento) se libera si algo falla antes de llegar a usarla.
            try:
                self._raise_if_cancelled()
                attempt_label = self._format_retry_attempt_label(attempt, max_selfie_retries)
                current_root = self._resolve_selfie_retry_root(page, current_root)
                self.emit_progress(progress_callback, phase="selfie_stage", message=f"Selfie detectada dentro del iframe. Intento {attempt_label}.")
                if attempt >= 2:
                    self.emit_progress(progress_callback, phase="selfie_retry_if_needed", message="Selfie subida mas de una vez. Marca de multiples selfies activada.")
                    self.emit_progress(progress_callback, phase="selfie_retry_if_needed", message=f"Reintentando con nueva foto. Intento {attempt_label}.")
                current_root = self._complete_pre_selfie_account_step(
                    current_root,
                    page=page,
                    progress_callback=progress_callback,
                    timeout_ms=action_timeout_ms,
                )
                current_root = self._complete_owner_verification_selfie_step(
                    current_root,
                    page=page,
                    progress_callback=progress_callback,
                    timeout_ms=action_timeout_ms,
                )
            except BaseException:
                self._discard_background_photo(prepared_photo, progress_callback=progress_callback)
                raise
            self.emit_progress(progress_callback, phase="selfie_stage", message="Preparando foto para el input selfie...")
            self._mark_phase_timing("selfie_input_detected", attempt=attempt, url=self._safe_page_url(page))
            self._record_run_stat("selfie_input_detected", attempt=attempt, url=self._safe_page_url(page))
            selfie_input_detected_at = monotonic()
            reserved_photo = None
            # Frontera entre "reservada sin subir" y "pudo llegar al sitio".
            photo_uploaded = False
            upload_path: Path
            upload_name: str
            if owner_selfie_path is not None:
                self._discard_background_photo(prepared_photo, progress_callback=progress_callback)
                upload_path = owner_selfie_path
                upload_name = owner_selfie_path.name
                self._record_timeline_event("owner_selfie_primary_upload_used", attempt=attempt, file_name=upload_name)
                self._record_run_stat("owner_selfie_primary_upload_used", attempt=attempt, file_name=upload_name)
                self.emit_progress(progress_callback, phase="selfie_stage", message="Usando selfie titular en el input principal.")
            else:
                reserved_photo = self._resolve_prepared_photo(
                    prepared_photo,
                    progress_callback=progress_callback,
                    process_id=process_id,
                )
                upload_path = Path(reserved_photo.local_path)
                upload_name = reserved_photo.original_filename
            prepared_photo = None
            try:
                self.emit_progress(progress_callback, phase="selfie_stage", message="Subiendo la foto dentro del iframe o contenedor activo...")
                file_input = self._require_photo_input(current_root, timeout_ms=action_timeout_ms, page=page)
                self.emit_progress(progress_callback, phase="selfie_stage", message="Input file encontrado.")
                self._observe_flow_state(current_root, page, "selfie_input_detected")
                self.emit_progress(progress_callback, phase="selfie_stage", message=f"Foto usada en intento {attempt}: {upload_name}.")
                self._mark_phase_timing("photo_upload_started", attempt=attempt, file_name=upload_name)
                self._record_run_stat("photo_upload_started", attempt=attempt, file_name=upload_name)
                selfie_input_to_upload_ms = int(max(monotonic() - selfie_input_detected_at, 0.0) * 1000)
                self._record_timeline_event("selfie_input_to_upload_ms", attempt=attempt, value=selfie_input_to_upload_ms)
                self._record_run_stat("selfie_input_to_upload_ms", attempt=attempt, value=selfie_input_to_upload_ms)
                if reserved_photo is not None:
                    # A partir de aqui la foto pudo haber llegado al sitio.
                    photo_uploaded = True
                    self._upload_photo(current_root, reserved_photo=reserved_photo, timeout_ms=action_timeout_ms, file_input=file_input)
                else:
                    self._upload_photo_file(current_root, local_path=upload_path, original_filename=upload_name, timeout_ms=action_timeout_ms, file_input=file_input)
                self.emit_progress(progress_callback, phase="selfie_stage", message="Foto cargada.")
                self._mark_phase_timing("photo_upload_done", attempt=attempt, file_name=upload_name)
                self._record_run_stat("photo_upload_done", attempt=attempt, file_name=upload_name)
                # Aqui se llamaba a _maybe_handle_owner_selfie_option, la
                # implementacion ANTERIOR de la selfie del titular: pulsar la
                # opcion en la pagina y subir la foto a un segundo input. El
                # commit 19d51e5 ("Use owner selfie as primary upload") la
                # sustituyo por el camino actual -la foto del titular ES la
                # foto principal, sin tocar el pool- y dejo esta llamada
                # envuelta en `if owner_selfie_path is None:`, que es
                # exactamente el caso en que la opcion esta APAGADA. La funcion
                # empezaba por `if not owner_selfie_enabled: return`, asi que
                # no se ejecutaba nunca. Se retira junto con sus cinco
                # ayudantes; el camino vivo no cambia.
                self.emit_progress(progress_callback, phase="selfie_stage", message="Presionando Continuar para seguir el flujo...")
                continue_button = self._require_continue_button(current_root)
                self.emit_progress(progress_callback, phase="selfie_stage", message="Continuar encontrado.")
                self._continue_from_modal(current_root, continue_button=continue_button)
                self._mark_phase_timing("continue_clicked", attempt=attempt, url=self._safe_page_url(page))
                self._record_run_stat("continue_clicked", attempt=attempt, url=self._safe_page_url(page))
                self._observe_flow_state(current_root, page, "continue_clicked")
                self.emit_progress(progress_callback, phase="selfie_stage", message="Continuar presionado.")
                resolution_source = "polling tradicional"
                if resolution_source == "polling tradicional":
                    self._record_engine_resolution(session, None, phase="loading_after_continue", source="polling tradicional", note="loading_after_continue")
                    self.emit_progress(
                        progress_callback,
                        phase="processing_loading_after_continue",
                        message="espera selfie_stage -> loading_after_continue resuelta por polling tradicional",
                    )
                self.emit_progress(progress_callback, phase="processing_loading_after_continue", message="Esperando validacion de selfie...")
                self.emit_progress(progress_callback, phase="processing_loading_after_continue", message="Esperando aparicion del bloque...")
                self._record_run_stat("site_processing_started", attempt=attempt, url=self._safe_page_url(page))
                self._mark_phase_timing("selfie_validation_started", attempt=attempt, url=self._safe_page_url(page))
                self._mark_phase_timing("block_wait_started", attempt=attempt, url=self._safe_page_url(page))
                block_context = self._wait_for_block_context(
                    current_root,
                    page=page,
                    timeout_ms=block_wait_ms,
                    progress_callback=progress_callback,
                    session=session,
                )
                self._observe_flow_state(block_context, page, "block_detected")
                self._mark_phase_timing("block_detected", attempt=attempt, url=self._safe_page_url(page))
                self._record_run_stat("block_detected", attempt=attempt, url=self._safe_page_url(page))
                self._record_run_stat("block_visual_detected", attempt=attempt, url=self._safe_page_url(page))
                if attempt >= 2:
                    self.emit_progress(progress_callback, phase="block_read", message="Retry exitoso, bloque detectado.")
                    self.emit_progress(progress_callback, phase="block_read", message="Reenganchando al flujo normal desde retry/selfie hacia block_read.")
                else:
                    self.emit_progress(progress_callback, phase="block_read", message="Bloque detectado en primer intento.")
                self.emit_progress(progress_callback, phase="block_read", message="Bloque detectado.")
                return block_context, reserved_photo, max(attempt - 1, 0), deepfakescore_activated
            except ErrorDeFlujo as exc:
                if exc.final_status == "selfie_retry":
                    self._observe_flow_state(current_root, page, "error:return_to_selfie")
                    self.emit_progress(progress_callback, phase="selfie_retry_if_needed", message="Retorno a selfie detectado.")
                    # Un solo mensaje, con el contador de verdad. Antes el
                    # primero anunciaba "reintentos: 1" escrito a mano y los
                    # siguientes usaban `attempt`: dos fuentes para el mismo
                    # numero, y la primera no era un contador.
                    deepfakescore_activated = True
                    self.emit_progress(
                        progress_callback,
                        phase="selfie_retry_if_needed",
                        message=f"deepfakescore activado | reintentos: {attempt}",
                    )
                    self.emit_progress(progress_callback, phase="selfie_retry_if_needed", message=exc.message)
                    self.emit_progress(progress_callback, phase="selfie_retry_if_needed", message="Reintentando con nueva foto.")
                    self._finalize_reserved_photo(reserved_photo, progress_callback=progress_callback)
                    reserved_photo = None
                    photo_uploaded = False
                    if self._retry_limit_reached(attempt, max_selfie_retries):
                        self.emit_progress(progress_callback, phase="selfie_retry_if_needed", message="Maximo de intentos de selfie agotado.")
                        raise ErrorDeFlujo(
                            "selfie_retry_if_needed",
                            "Maximo de reintentos alcanzado tras volver a la pantalla de selfie.",
                            final_status="timeout",
                        )
                    current_root = self._resolve_selfie_retry_root(page, current_root)
                    self._set_active_flow_context(current_root, page=page, source="return_to_selfie")
                    # Con selfie del titular no se toca el pool.
                    prepared_photo = None
                    if owner_selfie_path is None:
                        prepared_photo = self._start_background_photo_preparation(
                            process_id=process_id,
                            progress_callback=progress_callback,
                        )
                    attempt += 1
                    continue
                # Cualquier otro fallo de flujo (timeout de bloque, no aparece
                # Continuar, el modal no avanza) sale por aqui. Antes salia con
                # un `raise` desnudo y la foto reservada se quedaba en RESERVED
                # para siempre: el llamador tampoco podia liberarla, porque su
                # reserved_photo solo se liga al retorno exitoso.
                #
                # El `except ErrorDeFlujo` que habia debajo hacia esta
                # limpieza, pero era inalcanzable: Python entra siempre en el
                # primer except que casa con el tipo, y es este.
                self._cleanup_after_failed_attempt(
                    reserved_photo,
                    prepared_photo,
                    uploaded=photo_uploaded,
                    progress_callback=progress_callback,
                )
                raise
            except Exception:
                self._cleanup_after_failed_attempt(
                    reserved_photo,
                    prepared_photo,
                    uploaded=photo_uploaded,
                    progress_callback=progress_callback,
                )
                raise

    def _complete_pre_selfie_account_step(
        self,
        root: Page | Frame | Locator,
        *,
        page: Page,
        progress_callback: ProgressCallback | None,
        timeout_ms: int,
    ) -> Page | Frame | Locator:
        # En estos sitios el selector cuenta prestada/propia sale DENTRO del
        # iframe, al pulsar "He llegado". Se mira antes que nada: si no esta
        # -lo normal en la mayoria de vueltas- no cuesta mas que un evaluate.
        self._asegurar_cuenta_prestada(root, progress_callback=progress_callback)
        self._capturar(root, "pantalla_previa_a_la_selfie")
        if self._has_photo_input_now(root):
            return root
        start_button = self._find_fast_text_button(root, self._selectors.verification_start_texts)
        if start_button is None:
            if self._find_fast_text_button(root, self._selectors.self_owner_continue_texts) is not None:
                return root
            start_button = self._find_best_text_candidate(root, self._selectors.verification_start_texts)
        if start_button is None:
            return root

        self.emit_progress(progress_callback, phase="account_selection", message="Pantalla previa detectada dentro del flujo. Iniciando verificacion...")
        self._click_locator_fast_or_resilient(
            start_button,
            phase="account_selection",
            error_message="No se pudo presionar 'Iniciar verificacion' dentro del flujo activo.",
        )
        self._record_timeline_event("pre_selfie_account_step_done", url=self._safe_page_url(page))
        self._record_run_stat("pre_selfie_account_step_done", url=self._safe_page_url(page))

        deadline = monotonic() + (min(max(timeout_ms, 8_000), 15_000) / 1000)
        current_root = root
        while monotonic() < deadline:
            self._raise_if_cancelled()
            current_root = self._resolve_pre_selfie_transition_root(page, current_root)
            current_root = self._complete_owner_verification_selfie_step(
                current_root,
                page=page,
                progress_callback=progress_callback,
                timeout_ms=timeout_ms,
            )
            if self._has_photo_input_now(current_root):
                self._set_active_flow_context(current_root, page=page, source="pre_selfie_account_step")
                self.emit_progress(progress_callback, phase="selfie_stage", message="Input selfie habilitado despues de la verificacion previa.")
                return current_root
            self._wait_interval(current_root, self._POLL_MS)
        raise ErrorDeFlujo(
            "photo_upload",
            "Se presiono Iniciar verificacion, pero no aparecio el input de imagen.",
        )

    def _complete_owner_verification_selfie_step(
        self,
        root: Page | Frame | Locator,
        *,
        page: Page,
        progress_callback: ProgressCallback | None,
        timeout_ms: int,
    ) -> Page | Frame | Locator:
        if self._has_photo_input_now(root):
            return root
        if not self._has_any_text_now(root, self._selectors.owner_verification_texts):
            return root

        # ORDEN: primero elegir, despues buscar el boton. Nunca al reves.
        #
        # En la version nueva el dialogo trae tres opciones, con "Enviar
        # enlace al dueno" ya elegida, y el boton de seguir -"Continuar con
        # selfie"- aparece al elegir. Las otras dos opciones esperan a una
        # persona que no esta delante, asi que la unica que deja avanzar al
        # proceso es "Omitir verificacion".
        #
        # Buscar el boton primero parece un atajo para el dialogo viejo, y es
        # una trampa: si el sitio lo pinta desde el principio pero
        # deshabilitado, se encuentra igual -la busqueda mira tamano y
        # visibilidad, no si esta activo- y se pulsa sin haber elegido nada.
        # Intentar omitir cuando no hay opciones no cuesta casi nada y no
        # hace dano: contesta "ausente" y sigue.
        self._capturar(root, "dialogo_del_propietario")
        # Primero la verificacion por video: si la cuenta ya tiene las 3
        # selfies del dueno, su "Continuar" esta activo y se usa. Si no, se
        # omite como siempre.
        por_video = self._intentar_verificacion_por_video(root, progress_callback=progress_callback)
        if not por_video:
            self._omitir_verificacion_del_propietario(root, progress_callback=progress_callback)
            etiquetas = (
                self._selectors.self_owner_continue_texts
                + self._selectors.continue_texts
                + self._selectors.owner_verification_continue_texts
            )
            continue_button = self._esperar_boton_de_continuar(root, etiquetas)
            self._capturar(
                root,
                "tras_omitir_verificacion",
                hay_boton=continue_button is not None,
            )
            if continue_button is None:
                continue_button = self._find_best_text_candidate(root, etiquetas)
            if continue_button is None:
                return root

            self.emit_progress(progress_callback, phase="account_selection", message="Verificacion del propietario detectada. Continuando con selfie propia...")
            self._click_locator_fast_or_resilient(
                continue_button,
                phase="account_selection",
                error_message="No se pudo presionar 'Continuar con selfie' dentro del flujo activo.",
            )
        self._record_timeline_event("owner_verification_selfie_step_done", url=self._safe_page_url(page), por_video=por_video)
        self._record_run_stat("owner_verification_selfie_step_done", url=self._safe_page_url(page), por_video=por_video)

        espera_ms = (
            self.ESPERA_TRAS_VIDEO_MS if por_video else min(max(timeout_ms, 8_000), 15_000)
        )
        empezo = monotonic()
        deadline = empezo + espera_ms / 1000
        ultimo_aviso = empezo
        current_root = root
        while monotonic() < deadline:
            self._raise_if_cancelled()
            current_root = self._resolve_pre_selfie_transition_root(page, current_root)
            if self._has_photo_input_now(current_root):
                self._set_active_flow_context(current_root, page=page, source="owner_verification_selfie_step")
                self.emit_progress(progress_callback, phase="selfie_stage", message="Input selfie habilitado despues de continuar con selfie.")
                if por_video:
                    self._anotar("verificacion_por_video_terminada", segundos=round(monotonic() - empezo, 1))
                return current_root
            if por_video:
                ultimo_aviso = self._mientras_verifica_el_video(
                    page, empezo=empezo, ultimo_aviso=ultimo_aviso, progress_callback=progress_callback
                )
                self._wait_interval(current_root, self.SONDEO_VIDEO_MS)
            else:
                self._wait_interval(current_root, self._POLL_MS)
        raise ErrorDeFlujo(
            "photo_upload",
            (
                f"La verificacion por video no termino en {espera_ms // 60_000} minutos: no aparecio el input de la selfie."
                if por_video
                else "Se eligio continuar con selfie, pero no aparecio el input de imagen."
            ),
        )

    # Cuanto se espera a que aparezca el boton de seguir tras elegir una
    # opcion. El dialogo lo pinta al momento, pero el click y el repintado no
    # son instantaneos y buscarlo una sola vez se lo perderia.
    _BOTON_TRAS_ELEGIR_MS = 2_000

    def _omitir_verificacion_del_propietario(
        self,
        root: Page | Frame | Locator,
        *,
        progress_callback: ProgressCallback | None,
    ) -> str:
        """Elige "Omitir verificacion" en el dialogo del propietario."""

        resultado = self._elegir_opcion(
            root,
            self._patron_de_textos(self._selectors.owner_verification_skip_texts),
            evento="omitir_verificacion",
        )
        if resultado in ("elegida", "ya_estaba"):
            self.emit_progress(
                progress_callback,
                phase="account_selection",
                message="Verificacion del propietario: se eligio 'Omitir verificacion'.",
            )
        elif resultado == "ausente":
            # Dialogo de la version anterior, sin opciones. No es un fallo.
            self._record_run_stat("owner_verification_sin_opciones")
        else:
            self.emit_progress(
                progress_callback,
                phase="account_selection",
                message=(
                    "No se pudo confirmar que quedara elegida 'Omitir"
                    " verificacion'. Se sigue: lo dira la pantalla siguiente."
                ),
            )
        return resultado

    def _esperar_boton_de_continuar(
        self, root: Page | Frame | Locator, etiquetas: tuple[str, ...]
    ) -> Locator | None:
        """El boton que aparece despues de elegir una opcion.

        Se busca SIEMPRE por etiqueta, nunca por posicion ni "el ultimo boton
        del dialogo": ahi estan tambien "Copiar enlace" y la X de cerrar.
        """

        limite = monotonic() + self._BOTON_TRAS_ELEGIR_MS / 1000
        while True:
            boton = self._find_fast_text_button(root, etiquetas)
            if boton is not None:
                return boton
            if monotonic() >= limite:
                break
            self._wait_interval(root, self._POLL_MS)
        return self._find_best_text_candidate(root, etiquetas)

    def _resolve_selfie_retry_root(self, page: Page, previous_root: Page | Frame | Locator) -> Page | Frame | Locator:
        ready_root = self._find_pre_selfie_context_now(page, previous_root)
        if ready_root is not None:
            return ready_root
        current_root = self._resolve_current_flow_context(page, previous_root)
        if self._selfie_phase_visible(current_root):
            return current_root
        iframe_root = self._find_any_live_flow_frame(page)
        if iframe_root is not None and self._selfie_phase_visible(iframe_root):
            return iframe_root
        return current_root

    def _selfie_phase_visible(self, root: Page | Frame | Locator) -> bool:
        if self._has_strong_block_signal_raw(root):
            return False
        signals = self._collect_selfie_return_signals(root)
        structural_signals = (
            signals["file_input"],
            signals["user_avatar"],
            signals["continue_button"],
            signals["selfie_form"] or signals["account_options"],
        )
        structural_ready = sum(1 for enabled in structural_signals if enabled) >= 3
        textual_confirmation = signals["selfie_text"] or signals["account_options"]
        return structural_ready and textual_confirmation

    def _finalize_reserved_photo(
        self,
        reserved_photo: ReservedPhoto,
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> None:
        """La foto pudo llegar al sitio: se consume y no se reutiliza."""

        self._cleanup_reserved_photo(
            reserved_photo,
            uploaded=True,
            progress_callback=progress_callback,
        )


    def _cleanup_after_failed_attempt(
        self,
        reserved_photo: ReservedPhoto | None,
        prepared_photo: BackgroundPhotoPreparation | None,
        *,
        uploaded: bool,
        progress_callback: ProgressCallback | None = None,
    ) -> None:
        """Cierra reserva y preparacion en cualquier ruta de salida del intento."""

        if reserved_photo is not None:
            self._cleanup_reserved_photo(
                reserved_photo,
                uploaded=uploaded,
                progress_callback=progress_callback,
            )
        self._discard_background_photo(prepared_photo, progress_callback=progress_callback)

    def _wait_for_block_context(
        self,
        root: Page | Frame | Locator,
        *,
        page: Page,
        timeout_ms: int,
        progress_callback: ProgressCallback | None,
        session=None,
    ) -> Page | Frame | Locator:
        deadline = monotonic() + (timeout_ms / 1000)
        poll_iteration = 0
        fallback_reason = "phase_unknown"
        rebote_desde: float | None = None
        while monotonic() < deadline:
            self._raise_if_cancelled()
            self._cerrar_dialogos_ajenos(page, momento="espera_bloque")
            poll_iteration += 1
            current_context = self._resolve_current_flow_context(page, root)
            block_context = self._resolve_block_context(page, current_context) or current_context
            current_context_text = self._normalized_root_text(block_context)
            context_description = self._describe_live_flow_context(current_context)
            selfie_signals = self._collect_selfie_return_signals(current_context)
            block_signals = self._collect_block_signals(block_context)
            processing_signals = self._collect_processing_signals(current_context)
            selfie_diagnostics = self._selfie_signal_diagnostics(current_context)
            self.emit_progress(
                progress_callback,
                phase="block_read",
                message=(
                    f"Revisando iframe / contexto actual. Poll {poll_iteration}. "
                    f"Contexto: {context_description}. "
                    f"fuente={'body' if isinstance(current_context, Locator) else 'iframe'}. "
                    f"input[type=file]={selfie_diagnostics['file_inputs']}. "
                    f"user_avatar={'si' if selfie_diagnostics['user_avatar'] else 'no'}. "
                    f"Continuar={selfie_diagnostics['continue_buttons']}. "
                    f"texto_selfie={'si' if selfie_signals['selfie_text'] else 'no'}. "
                    f"senales_bloque={self._format_active_signals(block_signals)}. "
                    f"senales_processing={self._format_active_signals(processing_signals)}."
                ),
            )
            no_block_message = self._detect_no_block(current_context, page=page, timeout_ms=self._POLL_MS)
            if no_block_message is not None:
                raise ErrorDeFlujo("block_read", no_block_message, final_status="no_block")
            if self._root_looks_like_block(current_context_text, block_context):
                self._record_engine_resolution(
                    session,
                    None,
                    phase="block_read_ready",
                    source="extension_fallback_polling",
                    note=f"block_read:{fallback_reason}",
                )
                residual_selfie = [
                    name
                    for name in ("selfie_text", "account_options", "selfie_form", "file_input", "user_avatar", "continue_button")
                    if selfie_signals.get(name, False)
                ]
                if residual_selfie:
                    self.emit_progress(
                        progress_callback,
                        phase="block_read",
                        message=(
                            "Senales de selfie residuales detectadas, pero bloque real confirmado: "
                            f"{', '.join(residual_selfie)}."
                        ),
                    )
                self.emit_progress(
                    progress_callback,
                    phase="block_read",
                    message=f"Senales fuertes que confirmaron bloque real: {self._format_active_signals(block_signals)}.",
                )
                self.emit_progress(
                    progress_callback,
                    phase="block_read",
                    message="block_read resuelto por fallback tradicional",
                )
                self.emit_progress(progress_callback, phase="block_read", message="Bloque detectado.")
                return block_context
            selfie_retry_reason = self._selfie_retry_reason(current_context, selfie_signals)
            if selfie_retry_reason is None:
                rebote_desde = None
            else:
                # La pantalla de selfie sigue pintada mientras el sitio valida:
                # solo es rechazo si se mantiene, y mas si aun hay carga.
                ahora = monotonic()
                if rebote_desde is None:
                    rebote_desde = ahora
                llevamos_ms = (ahora - rebote_desde) * 1000
                validando = self._processing_phase_visible(current_context) or any(processing_signals.values())
                if llevamos_ms < self._SELFIE_REBOUND_STABLE_MS or (validando and llevamos_ms < self._SELFIE_REBOUND_WAIT_MS):
                    self._wait_interval(page, self._BLOCK_WAIT_POLL_MS)
                    continue
                self._record_engine_resolution(
                    session,
                    None,
                    phase="return_to_selfie",
                    source="extension_fallback_polling",
                    note=f"selfie_retry:{fallback_reason}",
                )
                structural_sources = [
                    name
                    for name in ("file_input", "user_avatar", "continue_button", "selfie_form", "account_options")
                    if selfie_signals.get(name, False)
                ]
                textual_sources = [
                    name
                    for name in ("selfie_text", "account_options")
                    if selfie_signals.get(name, False)
                ]
                self.emit_progress(progress_callback, phase="selfie_retry_if_needed", message="Retorno a selfie detectado.")
                self.emit_progress(
                    progress_callback,
                    phase="selfie_retry_if_needed",
                    message=(
                        f"Motivo exacto del retry: {selfie_retry_reason}. "
                        f"Contexto usado: {context_description}. "
                        f"Senales selfie: {self._format_active_signals(selfie_signals)}. "
                        f"Senales bloque: {self._format_active_signals(block_signals)}."
                    ),
                )
                raise ErrorDeFlujo(
                    "photo_upload",
                    (
                        "Retorno a selfie detectado. "
                        f"user_avatar={'si' if selfie_signals['user_avatar'] else 'no'}, "
                        f"Continuar={'si' if selfie_signals['continue_button'] else 'no'}, "
                        f"texto_selfie={'si' if selfie_signals['selfie_text'] else 'no'}, "
                        "sin senales fuertes de bloque. "
                        f"Activadores deepfakescore estructurales: {', '.join(structural_sources) if structural_sources else 'ninguno'}. "
                        f"textuales: {', '.join(textual_sources) if textual_sources else 'ninguno'}."
                    ),
                    final_status="selfie_retry",
                )
            if self._processing_phase_visible(current_context):
                discarded = [name for name, enabled in block_signals.items() if enabled]
                self.emit_progress(progress_callback, phase="processing_loading_after_continue", message="Esperando validacion de selfie...")
                self.emit_progress(progress_callback, phase="processing_loading_after_continue", message="Esperando aparicion del bloque...")
                if discarded:
                    self.emit_progress(
                        progress_callback,
                        phase="processing_loading_after_continue",
                        message=f"Senales descartadas por prematuras mientras el iframe seguia validando/cargando: {', '.join(discarded)}.",
                    )
                self._wait_interval(page, self._BLOCK_WAIT_POLL_MS)
                continue
            if block_signals.get("schedule", False) and not self._has_strong_block_signal(block_context):
                self.emit_progress(
                    progress_callback,
                    phase="block_read",
                    message="Senal 'schedule' descartada por insuficiente para confirmar bloque.",
                )
            if block_context is not current_context and self._root_looks_like_block(current_context_text, block_context):
                self.emit_progress(
                    progress_callback,
                    phase="block_read",
                    message="Bloque detectado en contexto nuevo tras el retry. Se prioriza block_read normal.",
                )
            self._wait_interval(page, self._BLOCK_WAIT_POLL_MS)
        raise ErrorDeFlujo(
            "block_read",
            f"No aparecio la informacion del bloque despues de Continuar dentro del mismo iframe de {self.site_name}.",
            final_status="timeout",
        )

    def _selfie_retry_reason(self, root: Page | Frame | Locator, selfie_signals: dict[str, bool]) -> str | None:
        if self._has_strong_block_signal(root):
            return None
        if selfie_signals.get("user_avatar", False) and selfie_signals.get("continue_button", False) and (
            selfie_signals.get("selfie_text", False)
            or selfie_signals.get("file_input", False)
            or selfie_signals.get("selfie_form", False)
            or selfie_signals.get("account_options", False)
        ):
            return "user_avatar + Continuar + texto_selfie reaparecieron sin bloque real"
        return None

    def _resolve_block_context(self, page: Page, preferred_root: Page | Frame | Locator) -> Page | Frame | Locator | None:
        best_candidate: Page | Frame | Locator | None = None
        best_score = -1
        for candidate in self._iter_live_flow_context_candidates(page, preferred_root):
            candidate_text = self._normalized_root_text(candidate)
            if not self._has_strong_block_signal(candidate):
                continue
            if not self._root_looks_like_block(candidate_text, candidate):
                continue
            score = self._score_block_context(candidate)
            if score > best_score:
                best_score = score
                best_candidate = candidate
        return best_candidate

    def _iter_live_flow_context_candidates(self, page: Page, preferred_root: Page | Frame | Locator) -> list[Page | Frame | Locator]:
        candidates: list[Page | Frame | Locator] = []
        iframe_candidate = self._find_any_live_flow_frame(page)
        for candidate in (
            preferred_root,
            iframe_candidate,
        ):
            if candidate is None or not self._context_is_live(candidate):
                continue
            if any(existing is candidate for existing in candidates):
                continue
            candidates.append(candidate)
        if iframe_candidate is None:
            for candidate in (
                self._find_any_live_flow_modal(page),
                page,
            ):
                if candidate is None or not self._context_is_live(candidate):
                    continue
                if any(existing is candidate for existing in candidates):
                    continue
                candidates.append(candidate)
        return candidates

    def _resolve_current_flow_context(self, page: Page, previous_root: Page | Frame | Locator) -> Page | Frame | Locator:
        candidates: list[Page | Frame | Locator] = []
        if self._context_is_live(previous_root):
            candidates.append(previous_root)
        frame = self._find_any_live_flow_frame(page)
        if frame is not None:
            candidates.append(frame)
        elif not self._root_is_iframe_flow(previous_root):
            modal = self._find_any_live_flow_modal(page)
            if modal is not None:
                candidates.append(modal)
        best_candidate: Page | Frame | Locator = previous_root
        best_score = -1
        for candidate in candidates:
            score = self._score_live_flow_context(candidate)
            if score > best_score:
                best_score = score
                best_candidate = candidate
        return best_candidate

    def _score_block_context(self, root: Page | Frame | Locator) -> int:
        signals = self._collect_block_signals(root)
        score = 0
        for key, weight in (
            ("price_or_payment", 8),
            ("station", 8),
            ("duration", 7),
            ("schedule", 4),
            ("block_card", 7),
            ("final_button", 9),
        ):
            if signals.get(key, False):
                score += weight
        if not isinstance(root, Locator):
            frame_url = self._normalize_text((getattr(root, "url", "") or "").strip())
            if "paripe.io/imhere-light" in frame_url:
                score += 6
            elif "imhere" in frame_url:
                score += 3
        return score

    def _find_any_live_flow_modal(self, page: Page) -> Locator | None:
        best_modal: Locator | None = None
        best_score = 0
        for selector in self._selectors.modal_roots:
            roots = page.locator(selector)
            try:
                count = roots.count()
            except Exception:
                continue
            for index in range(count):
                candidate = roots.nth(index)
                if not self._is_visible(candidate):
                    continue
                score = self._score_live_flow_context(candidate)
                if score > best_score:
                    best_score = score
                    best_modal = candidate
        return best_modal

    def _find_any_live_flow_frame(self, page: Page) -> Frame | None:
        best_frame: Frame | None = None
        best_score = 0
        for frame in page.frames:
            if frame == page.main_frame:
                continue
            score = self._score_live_flow_context(frame)
            if score > best_score:
                best_score = score
                best_frame = frame
        return best_frame

    def _score_live_flow_context(self, root: Page | Frame | Locator) -> int:
        score = 0
        selfie_signals = self._collect_selfie_return_signals(root)
        block_signals = self._collect_block_signals(root)
        score += sum(2 for enabled in block_signals.values() if enabled)
        score += sum(2 for enabled in selfie_signals.values() if enabled)
        normalized_text = self._normalized_root_text(root)
        if self._contains_any(normalized_text, self._selectors.no_block_texts):
            score += 2
        if isinstance(root, Locator):
            score -= 6
        else:
            frame_url = self._normalize_text((getattr(root, "url", "") or "").strip())
            if "paripe.io/imhere-light" in frame_url:
                score += 12
            elif "imhere" in frame_url:
                score += 8
        return score

    def _context_is_live(self, root: Page | Frame | Locator) -> bool:
        if isinstance(root, Locator):
            try:
                return root.is_visible()
            except Exception:
                return False
        # Leer el texto no sirve de prueba: _normalized_root_text se traga el
        # error y un iframe ya retirado parecia vivo.
        is_detached = getattr(root, "is_detached", None)
        if callable(is_detached):
            try:
                return not is_detached()
            except Exception:
                return False
        return True

    def _root_is_iframe_flow(self, root: Page | Frame | Locator) -> bool:
        if isinstance(root, Locator):
            return False
        frame_url = self._normalize_text((getattr(root, "url", "") or "").strip())
        return "paripe.io/imhere-light" in frame_url or "imhere" in frame_url

    def _describe_live_flow_context(self, root: Page | Frame | Locator) -> str:
        if isinstance(root, Locator):
            return "modal/dom principal"
        frame_url = self._sin_token((getattr(root, "url", "") or "").strip())
        frame_title = self._frame_title(root)
        return f"iframe {frame_title or '-'} {frame_url or '-'}".strip()

    def _collect_selfie_return_signals(self, root: Page | Frame | Locator) -> dict[str, bool]:
        normalized_text = self._normalized_root_text(root)
        return {
            "file_input": self._count_selectors(root, ("input[type='file']", "input[accept*='image']")) > 0,
            "user_avatar": self._count_selectors(root, ("#user_avatar", 'input[id="user_avatar"]')) > 0,
            "continue_button": self._count_continue_buttons(root) > 0,
            "selfie_text": self._contains_any(normalized_text, self._selectors.selfie_instruction_texts),
            "account_options": self._contains_any(normalized_text, self._selectors.account_markers),
            "selfie_form": self._has_any_selector_now(root, self._selectors.selfie_form_selectors),
        }

    def _collect_processing_signals(self, root: Page | Frame | Locator) -> dict[str, bool]:
        normalized_text = self._normalized_root_text(root)
        return {
            "processing_text": self._contains_any(normalized_text, self._selectors.processing_texts),
            "processing_ui": self._has_any_selector_now(root, self._selectors.processing_selectors),
        }

    def _processing_phase_visible(self, root: Page | Frame | Locator) -> bool:
        if self._selfie_phase_visible(root):
            return False
        if self._has_strong_block_signal_raw(root):
            return False
        signals = self._collect_processing_signals(root)
        return any(signals.values())

    def _collect_block_signals(self, root: Page | Frame | Locator) -> dict[str, bool]:
        normalized_text = self._normalized_root_text(root)
        return {
            "price_or_payment": any(token in normalized_text for token in ("precio", "price", "valor", "monto", "pago")),
            "station": any(token in normalized_text for token in ("estacion", "station", "estacao", "punto", "point")),
            "schedule": any(token in normalized_text for token in ("hora", "time", "horario", "fecha", "schedule", "slot")),
            "duration": any(token in normalized_text for token in ("duracion", "duration", "horas", "hours")),
            "block_card": self._count_definition_terms(root) > 0,
            "final_button": self._count_final_submit_buttons(root) > 0,
        }

    def _has_strong_block_signal(self, root: Page | Frame | Locator) -> bool:
        return self._has_strong_block_signal_raw(root)

    def _has_strong_block_signal_raw(self, root: Page | Frame | Locator) -> bool:
        signals = self._collect_block_signals(root)
        primary_count = sum(
            1
            for key in ("price_or_payment", "station", "duration")
            if signals.get(key, False)
        )
        supporting_count = sum(
            1
            for key in ("schedule", "block_card", "final_button")
            if signals.get(key, False)
        )
        if primary_count >= 2:
            return True
        if signals.get("block_card", False) and primary_count >= 1 and supporting_count >= 2:
            return True
        return False


    def _selfie_signal_diagnostics(self, root: Page | Frame | Locator) -> dict[str, int | bool]:
        return {
            "file_inputs": self._count_selectors(root, ("input[type='file']", "input[accept*='image']")),
            "user_avatar": self._count_selectors(root, ("#user_avatar", 'input[id="user_avatar"]')) > 0,
            "continue_buttons": self._count_continue_buttons(root),
        }

    @staticmethod
    def _format_active_signals(signals: dict[str, bool]) -> str:
        active = [name for name, enabled in signals.items() if enabled]
        return ", ".join(active) if active else "sin senales activas"

    def _count_selectors(self, root: Page | Frame | Locator, selectors: tuple[str, ...]) -> int:
        total = 0
        for selector in selectors:
            try:
                total += root.locator(selector).count()
            except Exception:
                continue
        return total

    def _count_continue_buttons(self, root: Page | Frame | Locator) -> int:
        total = 0
        for text in self._selectors.continue_texts:
            for selector in (f'button:has-text("{text}")', f'[role="button"]:has-text("{text}")'):
                try:
                    total += root.locator(selector).count()
                except Exception:
                    continue
        return total

    @staticmethod
    def _retry_limit_reached(attempt: int, max_selfie_retries: int) -> bool:
        return max_selfie_retries > 0 and attempt >= max_selfie_retries

    @staticmethod
    def _format_retry_attempt_label(attempt: int, max_selfie_retries: int) -> str:
        if max_selfie_retries > 0:
            return f"{attempt} de {max_selfie_retries}"
        return f"{attempt} (sin limite)"

    def _read_block_data(self, root: Page | Frame | Locator, *, page: Page) -> tuple[str, str, str, str]:
        full_text = self._safe_root_text(root)
        pairs = self._extract_block_pairs(root, full_text=full_text)
        station_name = self._pick_detail_value(pairs, ("estacion", "station", "estacao", "punto", "point"))
        block_price = self._pick_detail_value(pairs, ("precio", "price", "valor", "monto", "pago"))
        block_time = self._read_schedule(root, page=page, pairs=pairs, full_text=full_text)
        duration = self._pick_detail_value(pairs, ("duracion", "duration", "horas", "hours"))
        missing_fields = [
            label
            for label, value in (
                ("estacion", station_name),
                ("precio", block_price),
                ("horario", block_time),
                ("duracion", duration),
            )
            if value == "N/A"
        ]
        if len(missing_fields) >= 3:
            raise ErrorDeFlujo(
                "block_read",
                "Aparecio el bloque, pero no se pudieron extraer sus datos de forma confiable. "
                f"Campos faltantes: {', '.join(missing_fields)}.",
            )
        return station_name, block_price, block_time, duration

    def _read_block_data_from_snapshot_text(self, snapshot_text: str) -> tuple[str, str, str, str]:
        pairs = self._extract_text_pairs(snapshot_text)
        block_price, station_name, block_time, duration = self._parse_block_snapshot_details(
            pairs,
            snapshot_text,
            payment_aliases=("precio", "price", "valor", "monto", "pago"),
            station_aliases=("estacion", "station", "estacao", "punto", "point"),
            schedule_aliases=("horario", "fecha", "hora", "time", "schedule", "slot"),
            duration_aliases=("duracion", "duration", "horas", "hours"),
        )
        return station_name, block_price, block_time, duration

    def _submit_final(
        self,
        root: Page | Frame | Locator,
        *,
        page: Page,
        progress_callback: ProgressCallback | None,
        session=None,
    ) -> Page | Frame | Locator:
        if self._final_submit_resolved():
            return root
        last_error = "El boton final 'He llegado' fue detectado, pero no respondio despues de varios intentos."
        resolution_reported = False
        page_url = self._safe_page_url(page)
        self._mark_phase_timing("final_click_started", source="_submit_final", url=page_url)
        self._record_run_stat("final_click_started", source="_submit_final", url=page_url)
        for attempt in range(1, 4):
            current_root = self._resolve_block_context(page, root) or root
            final_button_count = self._count_final_submit_buttons(current_root)
            button = self._find_final_submit_button(current_root)
            if button is None:
                raise ErrorDeFlujo("final_submit", f"Se leyo el bloque, pero no aparecio el boton final REAL 'He llegado' dentro del contenedor final de {self.site_name}.")
            button_visible = self._is_visible(button)
            button_enabled = self._locator_is_enabled(button)
            self.emit_progress(
                progress_callback,
                phase="final_submit",
                message=(
                    f"Diagnostico boton final. Intento {attempt}. "
                    f"Candidatos='He llegado' en contexto final: {final_button_count}. "
                    f"Elegido visible={'si' if button_visible else 'no'}. "
                    f"habilitado={'si' if button_enabled else 'no'}."
                ),
            )
            try:
                self._wait_for_enabled(
                    button,
                    timeout_ms=2_000,
                    phase="final_submit",
                    error_message=f"El boton final 'He llegado' sigue visible pero aun no esta habilitado en {self.site_name}.",
                )
                if not resolution_reported:
                    self._record_engine_resolution(session, None, phase="final_submit_ready", source="polling tradicional", note="final_submit")
                    self.emit_progress(
                        progress_callback,
                        phase="final_submit",
                        message="final_submit_ready resuelto por polling tradicional",
                    )
                    resolution_reported = True
                iframe_root = self._resolve_iframe_final_context(page, current_root)
                baseline_signature = self._result_signature(iframe_root)

                # UNA SOLA ACTIVACION POR CORRIDA.
                #
                # El flag se marca ANTES de despachar: un timeout de Playwright, o una
                # confirmacion que tarda, no prueban que el click no llegara al sitio.
                # Antes este bloque reintentaba hasta 3 veces y _click_locator_resilient
                # escalaba a force=True, Space y Enter, de modo que una sola corrida podia
                # activar "He llegado" hasta 12 veces y aceptar el bloque por duplicado.
                self._esperar_boton_pulsable(button, page=page)
                self._mark_final_submit_clicked()
                dispatch_error = self._dispatch_final_click_once(
                    button,
                    progress_callback=progress_callback,
                )
                dispatch_error_name = (
                    type(dispatch_error).__name__ if dispatch_error is not None else None
                )
                self._mark_phase_timing(
                    "final_click_done",
                    source="_submit_final_single_dispatch",
                    url=page_url,
                    dispatch_error=dispatch_error_name,
                )
                self._record_run_stat(
                    "final_click_done",
                    source="_submit_final_single_dispatch",
                    url=page_url,
                    dispatch_error=dispatch_error_name,
                )
                # La reaccion se verifica, pero su ausencia ya NO provoca otro click:
                # devuelve el contexto que haya para que _detect_final_result decida.
                return self._observe_final_submit_reaction(
                    iframe_root,
                    page=page,
                    baseline_signature=baseline_signature,
                    progress_callback=progress_callback,
                )
            except ErrorDeFlujo as exc:
                last_error = exc.message
                if self._final_submit_resolved():
                    # Ya se despacho: no se vuelve a intentar bajo ningun concepto.
                    raise
                self._wait_interval(page, self._POLL_MS)
        raise ErrorDeFlujo("final_submit", last_error)

    def _observe_final_submit_reaction(
        self,
        root: Page | Frame | Locator,
        *,
        page: Page,
        baseline_signature: str,
        progress_callback: ProgressCallback | None,
    ) -> Page | Frame | Locator:
        """Observa la reaccion al click final SIN volver a pulsar ni abortar.

        Sustituye a _validate_final_submit_reaction en la ruta de envio: alli su
        excepcion hacia que el bucle reintentara el click. Ahora la ausencia de
        reaccion solo se informa; la decision de exito o "no confirmado" es de
        _detect_final_result, que es quien puede leer la confirmacion real del sitio.
        """

        try:
            return self._validate_final_submit_reaction(
                root,
                page=page,
                baseline_signature=baseline_signature,
                progress_callback=progress_callback,
            )
        except ErrorDeFlujo as exc:
            self.emit_progress(
                progress_callback,
                phase="final_submit",
                message=(
                    "Sin reaccion confirmable tras el click final "
                    f"({exc.message}). No se reintenta el click: se espera la "
                    "confirmacion del sitio."
                ),
            )
            return self._resolve_iframe_final_context(page, root)

    def _validate_final_submit_reaction(
        self,
        root: Page | Frame | Locator,
        *,
        page: Page,
        baseline_signature: str,
        progress_callback: ProgressCallback | None,
    ) -> Page | Frame | Locator:
        deadline = monotonic() + 5.0
        while monotonic() < deadline:
            current_root = self._resolve_iframe_final_context(page, root)
            reaction = self._collect_final_iframe_state(current_root, baseline_signature=baseline_signature)
            self.emit_progress(
                progress_callback,
                phase="final_submit",
                message=(
                    "Validando reaccion del click final. "
                    f"modal_bloque_abierto={'si' if reaction['modal_still_open'] else 'no'}. "
                    f"boton_presente={'si' if reaction['button_present'] else 'no'}. "
                    f"boton_habilitado={'si' if reaction['button_enabled'] else 'no'}. "
                    f"cambio_dom={'si' if reaction['signature_changed'] else 'no'}. "
                    f"senal_iframe={reaction['signal'] or 'ninguna'}."
                ),
            )
            if reaction["signal"] == "success_text":
                return current_root
            if reaction["signal"] in {"button_missing", "button_disabled", "block_replaced"}:
                return current_root
            self._wait_interval(page, self._POLL_MS)
        raise ErrorDeFlujo(
            "final_submit",
            "El boton final 'He llegado' fue presionado, pero el modal final no cambio de estado de forma valida. El boton sigue visible o habilitado sin reaccion confirmable.",
        )

    def _detect_final_result(
        self,
        root: Page | Frame | Locator,
        *,
        page: Page,
        timeout_ms: int,
        station_name: str,
        block_price: str,
        block_time: str,
        block_duration: str,
        selfie_retry_count: int,
        deepfakescore_activated: bool,
        reserved_photo: ReservedPhoto | None,
        progress_callback: ProgressCallback | None,
        session=None,
    ) -> SiteExecutionResult:
        deadline = monotonic() + (timeout_ms / 1000)
        iframe_root = self._resolve_iframe_final_context(page, root)
        baseline_signature = self._result_signature(iframe_root)
        inferred_success_since: float | None = None
        fallback_reason = "phase_unknown"
        while monotonic() < deadline:
            self._raise_if_cancelled()
            current_root = self._resolve_iframe_final_context(page, iframe_root)
            root_text = self._normalized_root_text(current_root)
            reaction = self._collect_final_iframe_state(current_root, baseline_signature=baseline_signature)
            # Primero el error explicito del sitio: es la unica senal que no admite
            # interpretacion, y evaluarla despues permitia que una inferencia de
            # progreso ganara a un fallo declarado.
            if self._contains_any(root_text, self._selectors.final_failure_texts):
                raise ErrorDeFlujo(
                    "final_result",
                    f"Se presiono el boton final, pero {self.site_name} devolvio un error dentro del mismo iframe antes del resultado final.",
                )
            if (
                reaction["signal"] != "success_text"
                and (self._iframe_retirado(root) or self._iframe_retirado(iframe_root))
                and self._hay_exito_nuevo_en_pagina(page)
            ):
                reaction = {**reaction, "signal": "success_text"}
            if reaction["signal"] == "success_text":
                self._record_engine_resolution(
                    session,
                    None,
                    phase="final_result_ready",
                    source="extension_fallback_polling",
                    note=f"final_result:{fallback_reason}",
                )
                self.emit_progress(
                    progress_callback,
                    phase="final_result",
                    message="final_result_ready resuelto por fallback tradicional",
                )
                self.emit_progress(progress_callback, phase="final_result", message="Resultado final detectado en iframe.")
                return SiteExecutionResult(
                    success=True,
                    message=(
                        f"Proceso completado correctamente en {self.site_name}. "
                        f"Precio: {block_price}. Estacion: {station_name}. "
                        f"Horario: {block_time}. Duracion: {block_duration}."
                    ),
                    final_status="success",
                    phase="final_result",
                    station_name=station_name,
                    block_price=block_price,
                    block_time=block_time,
                    block_duration=block_duration,
                    selfie_retry_count=selfie_retry_count,
                    deepfakescore_retries=selfie_retry_count,
                    deepfakescore_activated=deepfakescore_activated,
                    reserved_photo_id=reserved_photo.photo_id if reserved_photo else None,
                )
            if self._contains_any(root_text, self._selectors.final_failure_texts):
                raise ErrorDeFlujo(
                    "final_result",
                    f"Se presiono el boton final, pero {self.site_name} devolvio un error dentro del mismo iframe antes del resultado final.",
                )
            self.emit_progress(
                progress_callback,
                phase="final_result",
                message=(
                    "Diagnostico final_result en iframe. "
                    f"modal_bloque_abierto={'si' if reaction['modal_still_open'] else 'no'}. "
                    f"boton_final_presente={'si' if reaction['button_present'] else 'no'}. "
                    f"boton_final_habilitado={'si' if reaction['button_enabled'] else 'no'}. "
                    f"cambio_dom={'si' if reaction['signature_changed'] else 'no'}. "
                    f"senal_iframe={reaction['signal'] or 'ninguna'}."
                ),
            )
            if reaction["signal"] in {"button_missing", "button_disabled", "block_replaced"}:
                # SENAL DE PROGRESO, NO DE EXITO.
                #
                # Que el boton desaparezca o se deshabilite, o que el DOM cambie,
                # significa que el sitio esta procesando: no que haya aceptado la
                # operacion. Antes bastaba con que la senal se sostuviera 1,5 s para
                # devolver success=True, asi que un bloque que se perdio (lo tomo
                # otro, fallo de red) quedaba registrado como completado con los
                # datos previos al click. Ahora se sigue esperando la confirmacion
                # positiva de final_success_texts hasta el deadline.
                if inferred_success_since is None:
                    inferred_success_since = monotonic()
                    self.emit_progress(progress_callback, phase="final_result", message=f"Cambio final detectado dentro del iframe. Senal usada: {reaction['signal']}. Esperando confirmacion del sitio...")
            else:
                inferred_success_since = None
            self._wait_interval(page, self._POLL_MS)
        # Ambiguo hasta el deadline: el click se despacho, el sitio no confirmo ni
        # rechazo. No se declara exito y no se vuelve a pulsar el boton. El operador
        # debe comprobar el bloque manualmente.
        raise ErrorDeFlujo(
            "final_result",
            f"Resultado no confirmado: se presiono 'He llegado' en {self.site_name} y no aparecio "
            "ni una confirmacion positiva ni un error del sitio dentro del tiempo de espera. "
            "El bloque PUEDE haberse tomado: revisalo en el sitio antes de reintentar.",
            final_status="unconfirmed",
        )

    def _iframe_retirado(self, root: Page | Frame | Locator) -> bool:
        return callable(getattr(root, "is_detached", None)) and not self._context_is_live(root)

    def _marcadores_de_exito_en_pagina(self, page: Page) -> set[str] | None:
        """Marcadores de exito presentes en la pagina principal; None si no se lee.

        Solo frases: una palabra suelta ("completado") sale tambien en el
        historial del panel y no confirma nada.
        """

        text = self._normalized_root_text(page)
        if not text:
            return None
        markers = (self._normalize_text(marker) for marker in self._selectors.final_success_texts)
        return {marker for marker in markers if " " in marker and marker in text}

    def _hay_exito_nuevo_en_pagina(self, page: Page) -> bool:
        previos = self._exitos_previos_en_pagina
        if previos is None:
            return False
        actuales = self._marcadores_de_exito_en_pagina(page)
        return actuales is not None and bool(actuales - previos)

    def _collect_final_iframe_state(
        self,
        root: Page | Frame | Locator,
        *,
        baseline_signature: str,
    ) -> dict[str, bool | str | None]:
        root_text = self._normalized_root_text(root)
        # Buscador SIN la guarda de "ya despachado": aqui solo se observa el DOM, no
        # se va a pulsar nada, y con la guarda button_present seria siempre False.
        final_button = self._find_final_submit_button_unguarded(root)
        button_present = final_button is not None
        button_enabled = final_button is not None and self._locator_is_enabled(final_button)
        modal_still_open = self._has_strong_block_signal(root) and self._root_looks_like_block(root_text, root)
        signature_changed = self._result_signature(root) != baseline_signature
        signal: str | None = None
        if self._contains_any(root_text, self._selectors.final_success_texts):
            signal = "success_text"
        elif signature_changed and not button_present:
            signal = "button_missing"
        elif signature_changed and button_present and not button_enabled:
            signal = "button_disabled"
        elif signature_changed and not modal_still_open:
            signal = "block_replaced"
        return {
            "button_present": button_present,
            "button_enabled": button_enabled,
            "modal_still_open": modal_still_open,
            "signature_changed": signature_changed,
            "signal": signal,
        }

    def _resolve_iframe_final_context(self, page: Page, previous_root: Page | Frame | Locator) -> Page | Frame | Locator:
        if self._root_is_iframe_flow(previous_root) and self._context_is_live(previous_root):
            return previous_root
        iframe_root = self._find_any_live_flow_frame(page)
        if iframe_root is not None:
            return iframe_root
        return previous_root

    def _has_any_action_card_now(self, page: Page) -> bool:
        candidates = self._action_card_candidates(page)
        count = candidates.count()
        for index in range(count):
            locator = candidates.nth(index)
            if not self._is_visible(locator):
                continue
            text = self._candidate_text(locator)
            if any(self._score_action_match(text, spec) > 0 for spec in self._get_supported_action_specs()):
                return True
        return False

    def _is_login_form_ready(self, page: Page) -> bool:
        return self._try_first_locator(page, self._selectors.login_phone, timeout_ms=250) is not None and self._try_first_locator(page, self._selectors.login_password, timeout_ms=250) is not None

    def _is_login_submit_available(self, page: Page) -> bool:
        submit = self._find_login_submit(page)
        if submit is None:
            return False
        try:
            disabled = submit.get_attribute("disabled")
            aria_disabled = submit.get_attribute("aria-disabled")
            return disabled is None and aria_disabled not in {"true", "True"}
        except Exception:
            return False

    def _action_card_candidates(self, page: Page) -> Locator:
        return page.locator(", ".join(self._selectors.action_card_candidates))

    def _first_locator(self, root: Page | Frame | Locator, selectors: tuple[str, ...], *, timeout_ms: int = 2_000) -> Locator:
        last_error: Exception | None = None
        for selector in selectors:
            locator = root.locator(selector).first
            try:
                locator.wait_for(state="visible", timeout=timeout_ms)
                return locator
            except Exception as exc:
                last_error = exc
        raise RuntimeError(f"Ningun selector coincidio. Ajuste manual requerido para {self.site_name}.") from last_error

    def _try_first_locator(self, root: Page | Frame | Locator, selectors: tuple[str, ...], *, timeout_ms: int = 700) -> Locator | None:
        for selector in selectors:
            locator = root.locator(selector).first
            try:
                locator.wait_for(state="visible", timeout=timeout_ms)
                return locator
            except Exception:
                continue
        return None

    def _find_photo_input(self, root: Page | Frame | Locator, *, timeout_ms: int, en_cada_vuelta: Callable[[], None] | None = None) -> Locator | None:
        deadline = monotonic() + (timeout_ms / 1000)
        while monotonic() < deadline:
            self._raise_if_cancelled()
            for selector in self._selectors.photo_inputs:
                locator = root.locator(selector).first
                try:
                    locator.wait_for(state="attached", timeout=250)
                    return locator
                except Exception:
                    continue
            if en_cada_vuelta is not None:
                en_cada_vuelta()
            self._wait_interval(root, self._POLL_MS)
        return None

    def _has_photo_input_now(self, root: Page | Frame | Locator) -> bool:
        for selector in self._selectors.photo_inputs:
            try:
                if root.locator(selector).count() > 0:
                    return True
            except Exception:
                continue
        return False

    def _fill_first(self, root: Page | Frame | Locator, selectors: tuple[str, ...], value: str) -> None:
        self._first_locator(root, selectors).fill(value)


    def _wait_for_enabled(self, locator: Locator, *, timeout_ms: int, phase: str, error_message: str) -> None:
        deadline = monotonic() + (timeout_ms / 1000)
        while monotonic() < deadline:
            try:
                disabled = locator.get_attribute("disabled")
                aria_disabled = locator.get_attribute("aria-disabled")
                if disabled is None and aria_disabled not in {"true", "True"}:
                    return
            except Exception:
                return
            self._wait_interval(locator, self._POLL_MS)
        raise ErrorDeFlujo(phase, error_message)

    def _click_locator_resilient(self, locator: Locator, *, phase: str, error_message: str) -> None:
        try:
            locator.wait_for(state="visible", timeout=1_000)
            locator.scroll_into_view_if_needed(timeout=1_000)
        except Exception:
            pass
        if phase == "final_submit":
            # El click final no escala nunca: force=True, Space y Enter tambien activan
            # el boton, asi que la escalada convertia un click no confirmado en varios
            # envios reales. Un unico intento, y el resultado lo decide la verificacion.
            try:
                locator.click(timeout=self.FINAL_CLICK_DISPATCH_TIMEOUT_MS)
            except Exception as exc:
                raise ErrorDeFlujo(phase, error_message) from exc
            return
        try:
            locator.click(timeout=1_500)
            return
        except Exception:
            pass
        # Un aviso del sitio (dialogo con fondo gris) se cierra, no se aparta:
        # ocultarlo lo dejaba abierto y la pagina ignoraba el click.
        if self._cerrar_dialogos_ajenos(locator, momento=phase):
            try:
                locator.click(timeout=1_500)
                return
            except Exception:
                pass
        # Antes de forzar nada: mirar si hay algo encima y apartarlo. Forzar
        # con un estorbo delante no es "insistir mas", es pulsar OTRA COSA.
        estorbo = self._apartar_lo_que_tape(locator)
        if estorbo is not None:
            self._record_timeline_event("estorbo_apartado", phase=phase, elemento=estorbo)
            self._record_run_stat("estorbo_apartado", phase=phase, elemento=estorbo)
            try:
                locator.click(timeout=1_500)
                return
            except Exception:
                pass
        try:
            locator.click(timeout=1_500, force=True)
            return
        except Exception:
            pass
        try:
            locator.press("Space")
            return
        except Exception:
            pass
        try:
            locator.press("Enter")
            return
        except Exception as exc:
            raise ErrorDeFlujo(phase, error_message) from exc

    def _click_locator_fast_or_resilient(self, locator: Locator, *, phase: str, error_message: str) -> None:
        try:
            locator.click(timeout=450)
            return
        except Exception:
            pass
        self._click_locator_resilient(locator, phase=phase, error_message=error_message)



    def _find_best_text_candidate(self, root: Page | Frame | Locator, texts: tuple[str, ...]) -> Locator | None:
        candidates = root.locator("button, [role='button'], [role='radio'], [role='option'], label, div")
        count = candidates.count()
        normalized_targets = tuple(self._normalize_text(text) for text in texts)
        best_locator: Locator | None = None
        best_score = 0
        for index in range(count):
            locator = candidates.nth(index)
            if not self._locator_is_clickable_candidate(locator):
                continue
            text = self._candidate_text(locator)
            score = 0
            for target in normalized_targets:
                if text == target:
                    score = max(score, 100)
                elif target and target in text:
                    score = max(score, 75)
            if score > best_score:
                best_score = score
                best_locator = locator
        return best_locator if best_score > 0 else None

    def _find_pre_selfie_context_now(self, page: Page, preferred_root=None) -> Page | Frame | Locator | None:
        labels = self._selectors.verification_start_texts + self._selectors.self_owner_continue_texts
        candidates = [preferred_root]
        candidates.extend(frame for frame in getattr(page, "frames", ()) if frame is not getattr(page, "main_frame", None))
        candidates.append(page)
        seen: set[int] = set()
        for candidate in candidates:
            if candidate is None or id(candidate) in seen:
                continue
            seen.add(id(candidate))
            if isinstance(candidate, Frame) and should_ignore_frame(candidate):
                continue
            for context in self._iter_pre_selfie_contexts(candidate):
                if self._has_photo_input_now(context):
                    return context
                if self._find_fast_text_button(context, labels) is not None:
                    return context
                # El dialogo del propietario se abre con "Enviar enlace al
                # dueno" desplegado: sin "Continuar con selfie" ni input. Se
                # reconoce por su titulo para no quedarse esperando delante.
                if self._has_any_text_now(context, self._titulos_del_propietario()):
                    return context
            if self._has_photo_input_now(candidate):
                return candidate
            if self._find_fast_text_button(candidate, labels) is not None:
                return candidate
        return None

    def _iter_pre_selfie_contexts(self, root: Page | Frame | Locator) -> list[Locator]:
        contexts: list[Locator] = []
        try:
            dialogs = root.locator(", ".join(self._selectors.modal_roots))
            count = dialogs.count()
            contexts.extend(dialogs.nth(index) for index in range(count - 1, -1, -1))
        except Exception:
            pass
        if isinstance(root, Locator):
            # Dentro de un elemento no hay ningun <body>: buscarlo no encuentra
            # nada y cuesta 400 ms de espera en cada vuelta.
            return contexts
        try:
            body = root.locator("body").first
            contexts.append(body)
        except Exception:
            pass
        return contexts

    def _resolve_pre_selfie_transition_root(self, page: Page, previous_root: Page | Frame | Locator) -> Page | Frame | Locator:
        ready_root = self._find_pre_selfie_context_now(page, previous_root)
        if ready_root is not None:
            return ready_root
        # A loading verification frame needs polling, not a scan for later block details.
        try:
            if isinstance(previous_root, Frame) and not previous_root.is_detached():
                return previous_root
            if isinstance(previous_root, Locator) and previous_root.count() > 0:
                return previous_root
        except Exception:
            pass
        if previous_root is page:
            return previous_root
        return self._resolve_current_flow_context(page, previous_root)

    def _find_fast_text_button(self, root: Page | Frame | Locator, texts: tuple[str, ...]) -> Locator | None:
        try:
            buttons = root.locator("button, [role='button'], a")
        except Exception:
            return None
        labels = [self._normalize_text(text) for text in texts]
        try:
            index = buttons.evaluate_all(
                """(nodes, labels) => {
                    const norm = (value) => (value || "")
                        .normalize("NFD")
                        .replace(/[\\u0300-\\u036f]/g, "")
                        .replace(/\\s+/g, " ")
                        .trim()
                        .toLowerCase();
                    let bestIndex = -1;
                    let bestScore = 0;
                    for (let index = 0; index < nodes.length; index += 1) {
                        const node = nodes[index];
                        const rect = node.getBoundingClientRect();
                        const style = window.getComputedStyle(node);
                        if (rect.width < 2 || rect.height < 2 || style.visibility === "hidden" || style.display === "none") {
                            continue;
                        }
                        const text = norm(node.innerText || node.textContent || node.getAttribute("aria-label"));
                        for (const label of labels) {
                            if (!label) continue;
                            const score = text === label ? 100 : (text.includes(label) ? 80 : 0);
                            if (score > bestScore) {
                                bestScore = score;
                                bestIndex = index;
                            }
                        }
                    }
                    return bestIndex;
                }""",
                labels,
            )
            if isinstance(index, int) and index >= 0:
                return buttons.nth(index)
        except Exception:
            pass
        return None








    def _require_photo_input(self, root: Page | Frame | Locator, *, timeout_ms: int, page: Page | None = None) -> Locator:
        lecturas_sin_bloque = 0
        main_page = page or (root.page if isinstance(root, Locator) else None)

        def cortar_si_no_hay_bloque() -> None:
            nonlocal lecturas_sin_bloque
            hay_aviso = self._has_any_text_now(root, self._selectors.no_block_texts) or (
                main_page is not None and self._has_any_text_now(main_page, self._selectors.no_block_texts)
            )
            lecturas_sin_bloque = lecturas_sin_bloque + 1 if hay_aviso else 0
            # Dos lecturas seguidas: un aviso de paso no corta la corrida.
            if lecturas_sin_bloque >= 2:
                raise ErrorDeFlujo(
                    "block_check",
                    f"No hay bloque disponible en {self.site_name} para la accion seleccionada.",
                    final_status="no_block",
                )

        file_input = self._find_photo_input(
            root,
            timeout_ms=min(timeout_ms, self._PHOTO_INPUT_WAIT_MS),
            en_cada_vuelta=cortar_si_no_hay_bloque,
        )
        if file_input is None:
            raise ErrorDeFlujo("photo_upload", "No se encontro el input file real dentro del frame correcto.")
        return file_input

    def _require_continue_button(self, root: Page | Frame | Locator) -> Locator:
        continue_button = self._find_best_text_candidate(root, self._selectors.continue_texts)
        if continue_button is None:
            raise ErrorDeFlujo("modal_continue", "No se pudo localizar el boton equivalente a 'Continuar' dentro del frame correcto.")
        return continue_button


    def _has_any_text_now(self, root: Page | Frame | Locator, texts: tuple[str, ...]) -> bool:
        return self._contains_any(self._normalized_root_text(root), texts)

    def _has_any_selector_now(self, root: Page | Frame | Locator, selectors: tuple[str, ...]) -> bool:
        for selector in selectors:
            try:
                if root.locator(selector).first.is_visible():
                    return True
            except Exception:
                continue
        return False

    def _score_action_match(self, normalized_text: str, action_spec: EspecificacionDeAccion) -> int:
        if not normalized_text:
            return 0
        if any(token in normalized_text for token in action_spec.forbidden_tokens):
            return 0
        score = 0
        for phrase in action_spec.phrases:
            normalized_phrase = self._normalize_text(phrase)
            if normalized_text == normalized_phrase:
                score = max(score, 100)
            elif normalized_phrase in normalized_text:
                score = max(score, 90)
        groups_matched = 0
        for group in action_spec.required_token_groups:
            normalized_group = tuple(self._normalize_text(token) for token in group)
            if any(token in normalized_text for token in normalized_group):
                groups_matched += 1
        if groups_matched == len(action_spec.required_token_groups):
            score = max(score, 80)
        return score

    def _candidate_text(self, locator: Locator) -> str:
        parts = [self._normalized_locator_text(locator)]
        for attribute in ("aria-label", "title", "alt", "data-testid"):
            try:
                value = locator.get_attribute(attribute)
            except Exception:
                value = None
            if value:
                parts.append(self._normalize_text(value))
        return " ".join(part for part in parts if part).strip()











    def _wait_for_uploaded_photo(self, root: Page | Frame | Locator, locator: Locator, *, original_filename: str, timeout_ms: int) -> bool:
        deadline = monotonic() + (timeout_ms / 1000)
        filename_marker = self._normalize_text(original_filename)
        while monotonic() < deadline:
            if self._locator_has_uploaded_file(locator):
                return True
            normalized_text = self._normalized_root_text(root)
            if filename_marker and filename_marker in normalized_text:
                return True
            # Aqui habia una tercera condicion: dar la foto por subida si existia
            # un boton "Continuar". Ese boton ya esta en pantalla ANTES de subir
            # nada, asi que confirmaba siempre. Si set_input_files fallaba en
            # silencio (React reemplaza el input, el sitio rechaza el archivo),
            # se pulsaba Continuar sin foto y el fallo aparecia mucho despues,
            # como retorno a selfie o timeout de bloque, con la foto ya gastada.
            #
            # Las dos pruebas que quedan miran el hecho, no el entorno: que el
            # input tenga un archivo, o que el nombre del archivo aparezca en la
            # pantalla.
            self._wait_interval(root, self._POLL_MS)
        return False

    def _wait_for_post_continue_change(self, root: Page | Frame | Locator, locator: Locator, *, timeout_ms: int) -> bool:
        deadline = monotonic() + (timeout_ms / 1000)
        while monotonic() < deadline:
            if not self._is_visible(locator):
                return True
            if not self._has_any_selector_now(root, self._selectors.photo_inputs):
                return True
            if self._contains_any(self._normalized_root_text(root), self._selectors.processing_done_markers):
                return True
            self._wait_interval(root, self._POLL_MS)
        return False



















    def _locator_has_uploaded_file(self, locator: Locator) -> bool:
        try:
            return bool(locator.evaluate("node => Boolean(node.files && node.files.length > 0)"))
        except Exception:
            return False

    def _normalized_root_text(self, root: Page | Frame | Locator) -> str:
        if isinstance(root, Locator):
            return self._normalized_locator_text(root)
        try:
            return self._normalize_text(root.locator("body").inner_text(timeout=400))
        except Exception:
            return ""

    def _safe_root_text(self, root: Page | Frame | Locator) -> str:
        if isinstance(root, Locator):
            try:
                return root.inner_text(timeout=400).strip()
            except Exception:
                return ""
        try:
            return root.locator("body").inner_text(timeout=400).strip()
        except Exception:
            return ""

    def _root_looks_like_block(self, normalized_text: str, root: Page | Frame | Locator) -> bool:
        if not normalized_text:
            return False
        signals = self._collect_block_signals(root)
        has_labels = any(token in normalized_text for token in ("estacion", "station", "estacao", "precio", "price", "valor", "horario", "hora", "duracion"))
        has_definition_pairs = self._count_definition_terms(root) > 0
        primary_count = sum(
            1
            for key in ("price_or_payment", "station", "duration")
            if signals.get(key, False)
        )
        supporting_count = sum(
            1
            for key in ("schedule", "block_card", "final_button")
            if signals.get(key, False)
        )
        if primary_count >= 2:
            return True
        if signals.get("block_card", False) and primary_count >= 1 and supporting_count >= 2:
            return True
        return has_labels and has_definition_pairs

    def _count_definition_terms(self, root: Page | Frame | Locator) -> int:
        try:
            return root.locator("dt").count()
        except Exception:
            return 0

    def _extract_block_pairs(self, root: Page | Frame | Locator, *, full_text: str) -> dict[str, str]:
        pairs = self._extract_definition_pairs(root)
        pairs.update(self._extract_text_pairs(full_text))
        return pairs

    def _extract_definition_pairs(self, root: Page | Frame | Locator) -> dict[str, str]:
        pairs: dict[str, str] = {}
        try:
            terms = root.locator("dt")
            count = terms.count()
        except Exception:
            return pairs
        for index in range(count):
            term = terms.nth(index)
            try:
                label = term.inner_text(timeout=300).strip()
                value = term.locator("xpath=following-sibling::dd[1]").inner_text(timeout=300).strip()
            except Exception:
                continue
            normalized_label = self._normalize_text(label)
            if normalized_label and value:
                pairs[normalized_label] = value
        return pairs

    def _extract_text_pairs(self, text: str) -> dict[str, str]:
        pairs: dict[str, str] = {}
        lines = [line.strip(" -:\t") for line in text.splitlines() if line.strip()]
        aliases = {
            "estacion": ("estacion", "station", "estacao", "punto", "point"),
            "precio": ("precio", "price", "valor", "monto", "pago"),
            "horario": ("horario", "hora", "time", "fecha", "schedule", "slot"),
            "duracion": ("duracion", "duration", "horas", "hours"),
        }
        for index, line in enumerate(lines):
            normalized_line = self._normalize_text(line)
            next_line = lines[index + 1] if index + 1 < len(lines) else ""
            if ":" in line:
                raw_label, raw_value = line.split(":", 1)
                normalized_line = self._normalize_text(raw_label)
                next_line = raw_value.strip()
            if not next_line:
                continue
            for canonical, variants in aliases.items():
                if canonical in pairs:
                    continue
                if any(self._normalize_text(variant) in normalized_line for variant in variants):
                    pairs[canonical] = next_line
                    break
        return pairs

    def _pick_detail_value(self, pairs: dict[str, str], aliases: tuple[str, ...]) -> str:
        for alias in aliases:
            if alias in pairs and pairs[alias]:
                return pairs[alias]
        for alias in aliases:
            normalized_alias = self._normalize_text(alias)
            for label, value in pairs.items():
                if normalized_alias in label and value:
                    return value
        return "N/A"

    def _read_schedule(
        self,
        root: Page | Frame | Locator,
        *,
        page: Page,
        pairs: dict[str, str],
        full_text: str,
    ) -> str:
        from_pairs = self._pick_detail_value(pairs, ("horario", "fecha", "hora", "time", "schedule", "slot"))
        if from_pairs != "N/A":
            return from_pairs
        for source in (root, page):
            try:
                texts = source.locator("p, span, div")
                count = min(texts.count(), 80)
            except Exception:
                count = 0
            for index in range(count):
                try:
                    text = texts.nth(index).inner_text(timeout=200).strip()
                except Exception:
                    continue
                normalized = self._normalize_text(text)
                if text and (":" in text or bool(re.search(r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b", text))) and not any(token in normalized for token in ("estacion", "station", "precio", "price")):
                    return text
        candidates = self._extract_schedule_candidates(full_text)
        return candidates[0] if candidates else "N/A"

    def _extract_schedule_candidates(self, text: str) -> list[str]:
        candidates: list[str] = []
        for line in [part.strip() for part in text.splitlines() if part.strip()]:
            normalized = self._normalize_text(line)
            has_time_signal = ":" in line or bool(re.search(r"\b(?:am|pm)\b", normalized))
            has_date_signal = bool(re.search(r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b", line))
            if has_time_signal or has_date_signal:
                candidates.append(line)
        return candidates

    def _find_final_submit_button(self, root: Page | Frame | Locator) -> Locator | None:
        # Tras despachar el click final nunca se devuelve otro boton: es la guarda de
        # raiz contra un segundo envio, la misma que ya tenia Paripe.
        if self._final_submit_resolved():
            return None
        return self._find_final_submit_button_unguarded(root)

    def _find_final_submit_button_unguarded(self, root: Page | Frame | Locator) -> Locator | None:
        """Localiza el boton final para OBSERVARLO, sin la guarda de un solo click.

        Solo debe usarse para leer el estado del DOM; para pulsar se usa siempre
        _find_final_submit_button.
        """

        candidates = root.locator("button, [role='button'], a")
        try:
            count = candidates.count()
        except Exception:
            return None
        best_button: Locator | None = None
        best_score = 0
        for index in range(count):
            button = candidates.nth(index)
            if not self._locator_is_clickable_candidate(button):
                continue
            text = self._candidate_text(button)
            score = 0
            if any(self._normalize_text(label) in text for label in self._selectors.final_submit_texts):
                score += 100
            if "continuar" in text or "continue" in text:
                score -= 80
            if score > best_score:
                best_score = score
                best_button = button
        return best_button if best_score > 0 else None

    def _count_final_submit_buttons(self, root: Page | Frame | Locator) -> int:
        candidates = root.locator("button, [role='button'], a")
        try:
            count = candidates.count()
        except Exception:
            return 0
        total = 0
        for index in range(count):
            button = candidates.nth(index)
            if not self._locator_is_clickable_candidate(button):
                continue
            text = self._candidate_text(button)
            score = 0
            if any(self._normalize_text(label) in text for label in self._selectors.final_submit_texts):
                score += 100
            if "continuar" in text or "continue" in text:
                score -= 80
            if score > 0:
                total += 1
        return total

    def _result_signature(self, root: Page | Frame | Locator) -> str:
        return self._normalized_root_text(root)[:800]


    def _normalized_locator_text(self, locator: Locator) -> str:
        try:
            raw_text = locator.inner_text(timeout=400)
        except Exception:
            return ""
        return self._normalize_text(raw_text)

    def _is_visible(self, locator: Locator) -> bool:
        try:
            return locator.is_visible()
        except Exception:
            return False

    def _locator_is_clickable_candidate(self, locator: Locator) -> bool:
        if not self._is_visible(locator):
            return False
        try:
            box = locator.bounding_box()
        except Exception:
            return True
        if box is None:
            return False
        return float(box.get("width") or 0) >= 2 and float(box.get("height") or 0) >= 2

    def _locator_is_enabled(self, locator: Locator) -> bool:
        try:
            return not locator.is_disabled()
        except Exception:
            return True

    @classmethod
    def _contains_any(cls, normalized_text: str, texts: tuple[str, ...]) -> bool:
        """Busca marcadores respetando los limites de palabra.

        Antes era subcadena pelada, y eso hacia que `"hora"` casara dentro de
        `"ahora"` -palabra que aparece hasta en los textos del propio boton
        Continuar ("Continuar ahora")-. Con eso, `_wait_for_post_continue_change`
        daba el paso por bueno en la primera vuelta sin que la pantalla hubiera
        cambiado, y las mismas senales contaminadas alimentaban la decision de
        "hay bloque", que es la que dispara el click rapido. El mismo defecto
        hacia que `"error"` casara dentro de `"sin errores"` y convirtiera en
        fallo una corrida buena.

        Las frases de varias palabras siguen por subcadena: ahi el riesgo de
        casar por accidente es despreciable.
        """

        for texto in texts:
            objetivo = cls._normalize_text(texto)
            if not objetivo:
                continue
            if " " in objetivo:
                if objetivo in normalized_text:
                    return True
            elif re.search(rf"\b{re.escape(objetivo)}\b", normalized_text):
                return True
        return False

    @staticmethod
    def _normalize_text(text: str) -> str:
        normalized = unicodedata.normalize("NFKD", text)
        ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
        compact = _WHITESPACE_RE.sub(" ", ascii_text).strip()
        return compact.lower()

    @staticmethod
    def _wait_interval(root: Page | Frame | Locator, milliseconds: int) -> None:
        if isinstance(root, Locator):
            root.page.wait_for_timeout(milliseconds)
        else:
            root.wait_for_timeout(milliseconds)


    @staticmethod
    def _record_engine_resolution(session, state: dict | None, *, phase: str, source: str, note: str) -> None:
        if session is None:
            return
        session.record_engine_phase_usage(phase=phase, source=source, note=note, state=state)
