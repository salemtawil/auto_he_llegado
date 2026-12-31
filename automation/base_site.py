from __future__ import annotations

import inspect
import json
import re

from contextlib import suppress

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import asdict
from time import monotonic
from typing import Any

from automation.flow_context import ActiveFlowContext, safe_root_text
from automation.flow_state_detector import FlowStateDetector, snapshot_to_dict

from core.models import LocalConfig, ProcessExecutionRequest, SiteExecutionResult

ProgressCallback = Callable[[str, str], None]

# Query y fragmento de una URL: ahi viaja el token de sesion (`?token=`).
_URL_CON_QUERY_RE = re.compile(r"(https?://[^\s?#'\"]*)[?#][^\s'\"]*")


def _a_texto_corto(valor) -> str | None:
    """La radiografia del selector, en una linea, para que quepa en el log."""

    try:
        return json.dumps(valor, ensure_ascii=False, default=str)[:800]
    except Exception:  # noqa: BLE001 - el log nunca puede ser el que falle
        return str(valor)[:800]


class BaseSite(ABC):
    site_name: str = ""
    # Grabador de diagnostico. None salvo que el agente marque la casilla en
    # su panel: cada captura cuesta un evaluate sobre la pagina real.
    _diagnostico = None
    _TIME_RANGE_RE = r"\b\d{1,2}:\d{2}\s*(?:am|pm)\s*-\s*\d{1,2}:\d{2}\s*(?:am|pm)\b"
    _DURATION_RE = r"\b\d+(?:[.,]\d+)?\s*(?:horas?|hours?|hrs?)\b"
    _FLOW_STATE_THROTTLE_S = 0.5

    def clone_for_run(self):
        return self

    def attach_run_context(self, run_context) -> None:
        self._process_run_context = run_context

    def _record_run_stat(self, event: str, **details: Any) -> None:
        run_context = getattr(self, "_process_run_context", None)
        if run_context is None:
            return
        if "url" in details:
            details["url"] = self._sin_token(details["url"])
        run_context.run_stats.record(event, details or None)

    @staticmethod
    def _sin_token(valor: Any) -> Any:
        """Quita query y fragmento de toda URL, tambien dentro de dicts y listas."""

        if isinstance(valor, dict):
            return {clave: BaseSite._sin_token(item) for clave, item in valor.items()}
        if isinstance(valor, list):
            return [BaseSite._sin_token(item) for item in valor]
        if isinstance(valor, str):
            return _URL_CON_QUERY_RE.sub(r"\1", valor)
        return valor

    @staticmethod
    def _safe_page_url(page: Any) -> str:
        return str(getattr(page, "url", "") or "")

    def _build_common_run_stats_payload(self) -> dict[str, Any]:
        run_context = getattr(self, "_process_run_context", None)
        if run_context is None:
            return {}
        return {
            "process_id": run_context.process_id,
            "page_name": run_context.page_name,
            "slot_id": getattr(run_context, "slot_id", None),
            "action_name": run_context.action_name,
            "execution_mode": run_context.execution_mode,
            "run_stats_timeline": run_context.run_stats.export_timeline(),
            "run_stats_summary": run_context.run_stats.build_common_timing_summary(),
            "run_stats_summary_text": run_context.run_stats.build_common_timing_summary_text(),
        }

    def _get_flow_state_detector(self) -> FlowStateDetector:
        detector = getattr(self, "_flow_state_detector", None)
        if detector is None:
            detector = FlowStateDetector()
            setattr(self, "_flow_state_detector", detector)
        return detector

    def _reset_flow_state_detector_debug(self) -> None:
        setattr(
            self,
            "_flow_state_detector_debug",
            {
                "last_state": None,
                "last_confidence": None,
                "last_reason": "",
                "last_source": "",
                "snapshots_count": 0,
                "state_transitions": [],
                "first_seen_by_state": {},
                "snapshots": [],
            },
        )
        setattr(self, "_flow_state_detector_last_recorded_at", None)

    def _build_flow_state_detector_export(self) -> dict[str, Any]:
        debug_state = getattr(self, "_flow_state_detector_debug", None) or {}
        return {
            "last_state": debug_state.get("last_state"),
            "last_confidence": debug_state.get("last_confidence"),
            "last_reason": debug_state.get("last_reason"),
            "last_source": debug_state.get("last_source"),
            "snapshots_count": debug_state.get("snapshots_count", 0),
            "state_transitions": list(debug_state.get("state_transitions") or []),
            "first_seen_by_state": dict(debug_state.get("first_seen_by_state") or {}),
            "snapshots": [self._sin_token(dict(item)) for item in debug_state.get("snapshots") or []],
        }

    def _preparar_diagnostico(self, request) -> None:
        """Enciende o apaga el grabador segun lo que pidio el agente."""

        if bool(getattr(request, "debug_enabled", False)):
            from services.diagnostic_recorder import DiagnosticRecorder

            self._diagnostico = DiagnosticRecorder()
            self._anotar("diagnostico_activado")
        else:
            self._diagnostico = None

    def _capturar(self, root, momento: str, **contexto) -> None:
        """Una foto del DOM, si el diagnostico esta encendido. Nunca lanza."""

        grabador = self._diagnostico
        if grabador is None or root is None:
            return
        with suppress(Exception):
            grabador.capturar(root, momento, **contexto)

    def _build_diagnostico_export(self) -> dict:
        grabador = self._diagnostico
        if grabador is None:
            return {"activo": False}
        datos = {"activo": True}
        with suppress(Exception):
            datos.update(grabador.exportar())
        return datos

    def _observe_flow_state(self, context, page, source: str):
        detector = self._get_flow_state_detector()
        run_context = getattr(self, "_process_run_context", None)
        process_id = getattr(run_context, "process_id", None)
        snapshot = detector.snapshot(
            site=self.site_name,
            process_id=process_id,
            context=context,
            page=page,
            source=source,
        )
        debug_state = getattr(self, "_flow_state_detector_debug", None)
        if debug_state is None:
            self._reset_flow_state_detector_debug()
            debug_state = getattr(self, "_flow_state_detector_debug")
        last_state = debug_state.get("last_state")
        now = monotonic()
        last_recorded_at = getattr(self, "_flow_state_detector_last_recorded_at", None)
        force_record = snapshot.state in {FlowStateDetector.FINAL_BUTTON_VISIBLE, FlowStateDetector.ERROR}
        state_changed = snapshot.state != last_state
        throttled = (
            last_recorded_at is not None
            and (now - float(last_recorded_at)) < self._FLOW_STATE_THROTTLE_S
            and not state_changed
            and not force_record
        )
        if throttled:
            return snapshot

        self._capturar(
            context if context is not None else page,
            f"detector:{snapshot.state}",
            origen=source,
            motivo=snapshot.reason,
        )
        snapshot_payload = snapshot_to_dict(snapshot)
        debug_state["last_state"] = snapshot.state
        debug_state["last_confidence"] = snapshot.confidence
        debug_state["last_reason"] = snapshot.reason
        debug_state["last_source"] = snapshot.source
        debug_state["snapshots_count"] = int(debug_state.get("snapshots_count", 0)) + 1
        first_seen_by_state = dict(debug_state.get("first_seen_by_state") or {})
        first_seen_by_state.setdefault(snapshot.state, snapshot.detected_at)
        debug_state["first_seen_by_state"] = first_seen_by_state
        if state_changed and last_state is not None:
            transitions = list(debug_state.get("state_transitions") or [])
            transitions.append(
                {
                    "from": last_state,
                    "to": snapshot.state,
                    "detected_at": snapshot.detected_at,
                    "source": snapshot.source,
                }
            )
            debug_state["state_transitions"] = transitions
        snapshots = list(debug_state.get("snapshots") or [])
        snapshots.append(snapshot_payload)
        debug_state["snapshots"] = snapshots[-50:]
        setattr(self, "_flow_state_detector_last_recorded_at", now)

        record_timeline_event = getattr(self, "_record_timeline_event", None)
        if callable(record_timeline_event):
            record_timeline_event(
                "flow_detector_state",
                state=snapshot.state,
                confidence=snapshot.confidence,
                reason=snapshot.reason,
                source=snapshot.source,
                signals=asdict(snapshot.signals),
                text_preview=snapshot.text_preview,
                context_type=snapshot.context_type,
            )
        self._record_run_stat(
            "flow_detector_state",
            state=snapshot.state,
            confidence=snapshot.confidence,
            reason=snapshot.reason,
            source=snapshot.source,
            signals=asdict(snapshot.signals),
            text_preview=snapshot.text_preview,
            context_type=snapshot.context_type,
        )
        return snapshot

    def _is_cancel_requested(self) -> bool:
        run_context = getattr(self, "_process_run_context", None)
        return bool(run_context is not None and run_context.cancel_event.is_set())

    def _raise_if_cancelled(self) -> None:
        if self._is_cancel_requested():
            raise RuntimeError("Proceso cancelado por cancel_event.")

    def _build_active_flow_context(
        self,
        *,
        page,
        root,
        source: str,
        stage: str,
        text_snapshot: str | None = None,
    ) -> ActiveFlowContext:
        return ActiveFlowContext(
            page=page,
            root=root,
            source=source,
            stage=stage,
            text_snapshot=text_snapshot if text_snapshot is not None else safe_root_text(root),
        )

    def _extract_time_range(self, text: str) -> str:
        import re

        match = re.search(self._TIME_RANGE_RE, text or "", re.IGNORECASE)
        return match.group(0).strip() if match is not None else "N/A"

    def _extract_duration_text(self, text: str) -> str:
        import re

        match = re.search(self._DURATION_RE, text or "", re.IGNORECASE)
        return match.group(0).strip() if match is not None else "N/A"

    def _looks_like_duration_text(self, text: str) -> bool:
        import re

        return re.search(self._DURATION_RE, text or "", re.IGNORECASE) is not None

    def _parse_block_snapshot_details(
        self,
        pairs: dict[str, str],
        full_text: str,
        *,
        payment_aliases: tuple[str, ...],
        station_aliases: tuple[str, ...],
        schedule_aliases: tuple[str, ...],
        duration_aliases: tuple[str, ...],
        hours_aliases: tuple[str, ...] = ("horas", "hours", "hrs"),
    ) -> tuple[str, str, str, str]:
        payment = self._pick_detail_value(pairs, payment_aliases)
        station = self._pick_detail_value(pairs, station_aliases)
        schedule = self._extract_time_range(full_text) or "N/A"
        if schedule == "N/A":
            schedule = self._pick_detail_value(pairs, schedule_aliases)
        if schedule != "N/A":
            schedule = schedule.replace("(He llegado)", "").strip()
        duration = "N/A"
        for alias_group in (hours_aliases, duration_aliases):
            candidate = self._pick_detail_value(pairs, alias_group)
            if candidate != "N/A" and self._looks_like_duration_text(candidate):
                duration = candidate
                break
        if duration == "N/A":
            duration = self._extract_duration_text(full_text)
        return payment, station, schedule, duration

    # ------------------------------------------------------------------
    # Ciclo de vida de la foto reservada
    # ------------------------------------------------------------------
    #
    # Tres casos distintos, con politicas distintas:
    #
    #   1. reservada y AUN NO subida  -> release_photo + borrar la copia temporal.
    #      La foto vuelve al pool: no se gasto.
    #   2. subida (o posiblemente subida) -> consume_photo + borrar la copia temporal.
    #      Es la politica de consumo que ya existia: el sitio pudo recibirla, asi que
    #      no puede reutilizarse.
    #   3. selfie del titular -> NO es una foto del pool. Nunca llega aqui, porque
    #      reserved_photo es None en ese camino.
    #
    # La limpieza corre exactamente una vez por photo_id (exito, error, timeout o
    # cancelacion) y nunca lanza: una excepcion aqui no puede sustituir al error
    # original, pero si deja un evento de diagnostico.

    # Cuanto se espera a que el worker de reserva en segundo plano termine antes de
    # dar por buena la decision de "no hay nada que liberar". Sin esta espera, una
    # salida rapida (p. ej. no_block a ~1,5 s) dejaba la reserva huerfana: el worker
    # la creaba despues de que el flujo ya hubiera decidido que no habia nada.
    BACKGROUND_PHOTO_SETTLE_TIMEOUT_S = 20.0

    def _photo_cleanup_registry(self) -> set[str]:
        registry = getattr(self, "_photo_cleanup_done_ids", None)
        if registry is None:
            registry = set()
            setattr(self, "_photo_cleanup_done_ids", registry)
        return registry

    def _reset_photo_cleanup_registry(self) -> None:
        setattr(self, "_photo_cleanup_done_ids", set())

    def _record_photo_cleanup_warning(self, action: str, photo_id: str, exc: Exception) -> None:
        record_event = getattr(self, "_record_timeline_event", None)
        if callable(record_event):
            with suppress(Exception):
                record_event(
                    "photo_cleanup_failed",
                    action=action,
                    photo_id=photo_id,
                    error=type(exc).__name__,
                )
        record_stat = getattr(self, "_record_run_stat", None)
        if callable(record_stat):
            with suppress(Exception):
                record_stat(
                    "photo_cleanup_failed",
                    action=action,
                    photo_id=photo_id,
                    error=type(exc).__name__,
                )

    def _cleanup_reserved_photo(
        self,
        reserved_photo,
        *,
        uploaded: bool,
        progress_callback=None,
    ) -> None:
        """Cierra la reserva segun si la foto pudo haber llegado al sitio.

        Idempotente por photo_id y sin propagar excepciones.
        """

        if reserved_photo is None:
            return
        photo_id = getattr(reserved_photo, "photo_id", None)
        if not photo_id:
            return
        registry = self._photo_cleanup_registry()
        if photo_id in registry:
            return
        registry.add(photo_id)

        action = "consume" if uploaded else "release"
        try:
            if uploaded:
                self._photo_service.consume_photo(photo_id)
            else:
                self._photo_service.release_photo(photo_id)
        except Exception as exc:  # noqa: BLE001 - nunca sustituye al error original
            self._record_photo_cleanup_warning(action, photo_id, exc)
            self.emit_progress(
                progress_callback,
                phase="photo_upload",
                message=(
                    f"No se pudo {'consumir' if uploaded else 'liberar'} la foto reservada "
                    f"({type(exc).__name__}). Quedara pendiente de limpieza."
                ),
            )
        try:
            self._photo_service.delete_local_copy(getattr(reserved_photo, "local_path", ""))
        except Exception as exc:  # noqa: BLE001
            self._record_photo_cleanup_warning("delete_local_copy", photo_id, exc)

    def _settle_background_photo(self, preparation):
        """Espera de forma acotada a que el worker de reserva termine.

        Devuelve la foto reservada si el worker llego a crearla. Resuelve la carrera
        en la que el flujo abandona la preparacion mientras reserve_photo sigue en
        vuelo: sin esto la reserva quedaba RESERVED para siempre.
        """

        if preparation is None or getattr(preparation, "consumed", False):
            return None
        ready_event = getattr(preparation, "ready_event", None)
        if ready_event is not None and not ready_event.is_set():
            with suppress(Exception):
                ready_event.wait(timeout=self.BACKGROUND_PHOTO_SETTLE_TIMEOUT_S)
        return getattr(preparation, "reserved_photo", None)

    # ------------------------------------------------------------------
    # Un unico despacho del click final
    # ------------------------------------------------------------------

    def _final_click_done_recorded(self) -> bool:
        timings = getattr(self, "_timing_first_by_event", None)
        return bool(timings) and "final_click_done" in timings

    def _mark_final_submit_clicked(self, *, clicked_at: float | None = None) -> None:
        """Registra que el click final ya se despacho. Irreversible en la corrida."""

        from time import monotonic as _monotonic

        setattr(self, "_final_submit_already_clicked", True)
        setattr(
            self,
            "_final_submit_fast_clicked_at",
            clicked_at if clicked_at is not None else _monotonic(),
        )

    def _final_submit_resolved(self) -> bool:
        """True en cuanto se despacho (o se intento despachar) el click final."""

        return bool(getattr(self, "_final_submit_already_clicked", False)) or self._final_click_done_recorded()


    # JS que mira QUE hay encima del centro de un elemento y lo neutraliza.
    # Sube hasta el contenedor flotante real, porque los chats suelen ser un
    # iframe dentro de un div con position:fixed, y ocultar solo el iframe deja
    # el div capturando los clicks igual.
    _JS_APARTAR_ESTORBO = r"""(el) => {
        const r = el.getBoundingClientRect();
        if (!r.width || !r.height) return null;
        const x = r.left + r.width / 2;
        const y = r.top + r.height / 2;
        const encima = document.elementFromPoint(x, y);
        if (!encima || encima === el || el.contains(encima) || encima.contains(el)) {
            return null;
        }
        let nodo = encima;
        for (let i = 0; i < 6 && nodo && nodo !== document.body; i++) {
            const pos = getComputedStyle(nodo).position;
            if (pos === 'fixed' || pos === 'sticky') break;
            nodo = nodo.parentElement;
        }
        const objetivo = (nodo && nodo !== document.body) ? nodo : encima;
        // Un dialogo NO se aparta: se cierra (_cerrar_dialogos_ajenos). Ocultar
        // su fondo gris lo deja abierto para la pagina, que ignora los clicks
        // de debajo: asi se quedo una corrida con la pantalla gris.
        if (objetivo.closest('[role="dialog"], [aria-modal="true"]')) return null;
        const clases = typeof objetivo.className === 'string'
            ? objetivo.className.trim().split(/\s+/).slice(0, 2).join('.')
            : '';
        const descripcion = objetivo.tagName.toLowerCase()
            + (objetivo.id ? '#' + objetivo.id : '')
            + (clases ? '.' + clases : '');
        objetivo.style.setProperty('pointer-events', 'none', 'important');
        objetivo.style.setProperty('visibility', 'hidden', 'important');
        return descripcion;
    }"""

    def _apartar_lo_que_tape(self, locator: Locator) -> str | None:
        """Oculta lo que este cubriendo el centro del elemento. Nunca lanza.

        El caso real: el chat del sitio recibe un mensaje, su burbuja crece y
        tapa el boton Continuar. El click normal falla -Playwright comprueba
        que el elemento reciba el puntero- y la escalada a force=True disparaba
        en esas coordenadas, o sea EN EL CHAT: se abria el chat y la corrida se
        quedaba ahi.

        Se usa visibility+pointer-events y no display:none a proposito: asi el
        estorbo deja de recibir clicks pero no se recoloca la pagina, y el
        boton sigue donde estaba.
        """

        try:
            return locator.evaluate(self._JS_APARTAR_ESTORBO)
        except Exception:  # noqa: BLE001 - apartar es un extra, nunca un bloqueo
            return None

    # ------------------------------------------------------------------
    # Dialogos ajenos al flujo (avisos del sitio)
    # ------------------------------------------------------------------
    #
    # El sitio abre a veces un aviso propio (un dialogo de Headless UI, con su
    # fondo gris a pantalla completa) justo despues del login o encima del
    # modal de la selfie. Mientras esta abierto, la pagina ignora todo lo de
    # debajo: el click en "He llegado" no hace nada y la espera de la foto no
    # avanza.
    #
    # Se cierra como lo cerraria una persona, y SOLO si no es el dialogo del
    # flujo. El modal de la selfie, el del bloque y el del iframe tienen la
    # misma X que el aviso, asi que lo que decide es el contenido: un dialogo
    # que tenga campo de foto, iframe o cualquier texto del flujo es del flujo
    # y no se toca. Ante la duda, no se cierra.
    #
    # Formas de cerrarlo, en orden: un boton que diga cerrar/entendido/mas
    # tarde (o con aria-label de cerrar), la X sin texto, y Escape solo si el
    # aviso es el dialogo de mas arriba (Escape cierra el de arriba, y no debe
    # ser nunca el del flujo). Hay avisos sin X que ignoran Escape (el del
    # horario de fin de ano, 2026-12-30: solo "Listo"), asi que en un aviso que
    # no parece del flujo tambien valen "Siguiente" y su unico boton. Nunca se
    # pulsa uno que pueda hacer algo: "Pagar ahora", "Aceptar", "Renovar"...

    # Dos excepciones a "cualquier texto del flujo es del flujo", ambas solo si
    # el dialogo no pide ningun dato y trae boton de cerrar:
    #
    # - El cartel "Verificacion facial por video" (diagnostico 2026-12-30): es
    #   propaganda, pero habla de fotos y verificacion. `.vp-stage` es su
    #   animacion, y lo delata tambien en otros idiomas.
    # - `antes_de_empezar`: si todavia no se pulso la accion, ningun dialogo
    #   puede ser del flujo, diga lo que diga. (Una carga en curso no se toca.)

    _JS_CERRAR_DIALOGOS_AJENOS = r"""(antesDeEmpezar) => {
        const normalizar = (t) => (t || '').normalize('NFD').replace(/[̀-ͯ]/g, '')
            .replace(/[\u2018\u2019\u02bc]/g, "'")
            .toLowerCase().replace(/\s+/g, ' ').trim();
        const DEL_FLUJO = /selfie|foto|photo|he llegado|llegue|i'?ve arrived|i'?m here|cheguei|continuar|continue|pago|estacion|station|bloque|block|duracion|verificaci|propietario|owner|cuenta prestada|cuenta propia|validamos|subiendo|cargando|instant|verific|valid|proces|loading|carregando|enviando|uploading|analiz|analis|aguarde|espera|\bwait|estacao|duracao|bloco|\bvalor\b|\bconta\b/;
        const CERRAR = /^(cerrar|close|entendido|ok|okay|vale|mas tarde|ahora no|no gracias|not now|later|x|×|✕|✖|listo|perfecto|genial|de acuerdo|ya entendi|omitir|saltar|done|got it|great|perfect|dismiss|skip|pronto|entendi|fechar|agora nao|mais tarde)$/;
        const AVANZAR = /^(siguiente|next|proximo|seguinte)$/;
        const HACE_ALGO = /pag|compr|renov|renew|suscri|subscri|assin|acept|accept|aceit|agree|activ|ativ|elimin|borr|delete|excluir|confirm|envi|send|submit|guard|save|salvar|cambi|change|mudar|upgrade|\bplan|\bpay|\bbuy|probar|\btry|descarg|download|baixar|instal|permit|allow|\bir\b|abrir|open|iniciar|start|cerrar sesion|log ?out|sair/;
        const etiqueta = (b) => normalizar(b.innerText).replace(/^[¡!¿?\s]+|[!?.\s]+$/g, '');
        const tieneTamano = (el) => {
            const r = el.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
        };
        // El div[role=dialog] del sitio no ocupa nada: todo su contenido es
        // position:fixed. Se mira el y sus hijos directos.
        const visible = (el) => {
            const s = getComputedStyle(el);
            if (s.visibility === 'hidden' || s.display === 'none') return false;
            return tieneTamano(el) || Array.from(el.children).some(tieneTamano);
        };
        const abiertos = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"]'))
            .filter((d) => !d.parentElement || !d.parentElement.closest('[role="dialog"], [aria-modal="true"]'))
            .filter((d) => d.getAttribute('data-headlessui-state') !== 'closed' && visible(d));
        const cerrados = [];
        abiertos.forEach((dialogo, indice) => {
            const texto = normalizar(dialogo.innerText);
            if (dialogo.querySelector('input[type="file"], iframe')) return;
            // Sin texto es un spinner o una carga del propio flujo: no se toca.
            if (!texto) return;
            // Dentro del iframe del flujo, un error es la respuesta del sitio y
            // la corrida tiene que leerlo.
            if (window !== window.top && /error|erro\b|fall|fail|falhou|intent|try again|tente|problem|no se pudo|no pudimos|invalid/.test(texto)) return;
            const pideDatos = dialogo.querySelector('input, select, textarea, video, [role="radio"], [role="switch"]');
            const esCartel = texto.includes('verificacion facial por video') || dialogo.querySelector('.vp-stage');
            const pareceDelFlujo = DEL_FLUJO.test(texto);
            const cargando = /cargando|loading|carregando|espere|aguarde|procesando|processing|\bwait/.test(texto);
            const permitido = esCartel || (antesDeEmpezar === true && !cargando);
            if (pareceDelFlujo && (pideDatos || !permitido)) return;
            const botones = Array.from(dialogo.querySelectorAll('button, [role="button"]')).filter(visible);
            let boton = botones.find((b) => CERRAR.test(etiqueta(b))
                || /cerrar|close|dismiss/.test(normalizar(b.getAttribute('aria-label'))));
            let metodo = boton ? 'boton:' + (normalizar(boton.innerText) || 'aria-label') : null;
            if (!boton) {
                boton = botones.find((b) => !normalizar(b.innerText) && b.querySelector('svg'));
                if (boton) metodo = 'x';
            }
            if (!boton && !pareceDelFlujo && !pideDatos) {
                boton = botones.find((b) => AVANZAR.test(etiqueta(b)));
                if (!boton && botones.length === 1 && !dialogo.querySelector('a[href]')
                    && etiqueta(botones[0]) && !HACE_ALGO.test(etiqueta(botones[0]))) {
                    boton = botones[0];
                }
                if (boton) metodo = 'boton:' + etiqueta(boton);
            }
            if (boton) {
                boton.click();
            } else if (pareceDelFlujo) {
                return;
            } else if (indice === abiertos.length - 1) {
                const tecla = { key: 'Escape', code: 'Escape', keyCode: 27, bubbles: true };
                (document.activeElement || document.body).dispatchEvent(new KeyboardEvent('keydown', tecla));
                metodo = 'escape';
            } else {
                metodo = null;
            }
            cerrados.push({ texto: (dialogo.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 300), metodo,
                botones: botones.map((b) => etiqueta(b) || b.getAttribute('aria-label') || 'icono').slice(0, 6).join(' | ') });
        });
        return cerrados;
    }"""

    @staticmethod
    def _pagina_de(raiz):
        """La Page de una raiz que puede ser Page, Frame o Locator."""

        pagina = getattr(raiz, "page", None)
        if pagina is not None and not callable(pagina):
            return pagina
        return raiz

    # "Auto He llegado" programa marcados automaticos: no es "He llegado".
    _AUTO_HE_LLEGADO = (
        "auto he llegado", "auto i'm here", "auto i've arrived",
        "auto i arrived", "auto eu cheguei", "auto cheguei",
    )
    # Si tras este rato no se abrio nada, el click de la accion se perdio.
    _REPETIR_ACCION_TRAS_S = 4.0
    _MAX_REPETICIONES_DE_ACCION = 3

    def _recuadros_del_flujo(self, pagina) -> list:
        """Iframes donde el sitio monta su flujo y puede sacar tambien avisos."""

        return []

    def _despejar_avisos_del_panel(self, page) -> None:
        """Cierra los avisos que salen al entrar, que a veces vienen en cadena."""

        for _ in range(8):
            if not self._cerrar_dialogos_ajenos(page, momento="panel", antes_de_empezar=True):
                return

    def _hay_dialogo_abierto(self, page) -> bool:
        try:
            return bool(
                page.evaluate(
                    """() => Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"]'))
                        .some((d) => d.getAttribute('data-headlessui-state') !== 'closed'
                            && getComputedStyle(d).display !== 'none')"""
                )
            )
        except Exception:  # noqa: BLE001 - ante la duda no se vuelve a pulsar
            return True

    def _cerrar_dialogos_ajenos(self, raiz, *, momento: str, antes_de_empezar: bool = False) -> int:
        """Cierra los avisos del sitio que no son el dialogo del flujo. Nunca lanza.

        Devuelve cuantos intento cerrar. Cada uno queda en la linea de tiempo
        CON SU TEXTO: es la unica forma de saber que avisos saca el sitio.
        """

        if raiz is None:
            return 0
        try:
            pagina = self._pagina_de(raiz)
            cerrados = pagina.evaluate(self._JS_CERRAR_DIALOGOS_AJENOS, antes_de_empezar) or []
        except Exception:  # noqa: BLE001 - cerrar avisos es un extra, nunca un bloqueo
            return 0
        if momento != "final_submit":
            with suppress(Exception):
                for recuadro in self._recuadros_del_flujo(pagina):
                    # Dentro del recuadro la accion ya empezo: regla estricta.
                    cerrados += recuadro.evaluate(self._JS_CERRAR_DIALOGOS_AJENOS, False) or []
        registrar_en_linea = getattr(self, "_record_timeline_event", None)
        for dialogo in cerrados:
            evento = "dialogo_ajeno_cerrado" if dialogo.get("metodo") else "dialogo_ajeno_sin_cierre"
            if callable(registrar_en_linea):
                registrar_en_linea(evento, momento=momento, **dialogo)
            self._record_run_stat(evento, momento=momento, **dialogo)
        if any(d.get("metodo") for d in cerrados):
            # Headless UI cierra con una transicion: hasta que acaba, el fondo
            # gris sigue capturando clicks.
            with suppress(Exception):
                pagina.wait_for_timeout(400)
        return len(cerrados)

    # ------------------------------------------------------------------
    # Selector "Cuenta prestada" / "Cuenta propia"
    # ------------------------------------------------------------------
    #
    # Aparece en dos sitios: en el panel de Paripe nada mas entrar, y en el
    # iframe de Compinche/Ready4Drive al pulsar "He llegado". El proceso solo
    # va bien con "Cuenta prestada".
    #
    # La regla de este bloque es la carga de la prueba: SOLO se pulsa cuando
    # hay prueba positiva de que el selector esta en "Cuenta propia". No basta
    # con "no parece estar en prestada". La version anterior hacia justo eso
    # -si no veia senales, daba por hecho propia y pulsaba- y asi se puede
    # voltear un selector que ya estaba bien, que es el peor resultado
    # posible: la corrida falla por culpa del arreglo. Cuando no se sabe, no
    # se toca, y se guarda una radiografia del control en el log para poder
    # decidirlo despues con datos en vez de con suposiciones.
    #
    # Hay DOS controles distintos segun el sitio:
    #
    # - Compinche/Ready4Drive, dentro del iframe: un `role="radiogroup"` de
    #   Headless UI con dos `role="radio"`. El elegido lleva
    #   `aria-checked="true"` y `data-checked` (vacio). Ojo con
    #   `aria-label="borrowed-account"`: esta en LAS DOS opciones, es el
    #   nombre del grupo y no distingue nada. Lo que distingue es el texto.
    # - Paripe, en el panel: un `role="switch"` con una etiqueta a cada lado.
    #   Ahi `aria-checked` del switch aparece INVERTIDO respecto a lo que se
    #   ve, asi que no decide nada: se miran las dos etiquetas y se exige que
    #   una, y solo una, de senales de estar activa.

    @staticmethod
    def _es_locator(root) -> bool:
        with suppress(Exception):
            from playwright.sync_api import Locator

            return isinstance(root, Locator)
        return type(root).__name__ == "Locator"

    def _evaluar_en_la_raiz(self, root, cuerpo_js: str, argumento):
        """Ejecuta `(doc, arg) => ...` sobre la raiz, sea Page, Frame o Locator.

        ESTO NO ES UN DETALLE. `locator.evaluate(fn, arg)` llama a
        `fn(elemento, arg)`, mientras que `page.evaluate(fn, arg)` llama a
        `fn(arg)`. Son dos firmas distintas y no hay una sola que valga para
        las dos. Un JS escrito para Page que acaba corriendo sobre un Locator
        recibe el ELEMENTO donde espera sus parametros: no falla, no lanza,
        simplemente no encuentra nada. Eso fue exactamente lo que hizo que
        "Omitir verificacion" se diera por ausente teniendola delante.
        """

        if self._es_locator(root):
            return root.evaluate(
                "(elemento, arg) => (" + cuerpo_js + ")(elemento.ownerDocument, arg)",
                argumento,
            )
        return root.evaluate("(arg) => (" + cuerpo_js + ")(document, arg)", argumento)

    _CUENTA_PRESTADA_RE = r"cuenta\s+prestada|borrowed\s+account|conta\s+emprestada"
    _CUENTA_PROPIA_RE = r"cuenta\s+propia|own\s+account|personal\s+account|conta\s+pr[oó]pria"

    _JS_ESTADO_DE_CUENTA = r"""(doc, [rePrestada, rePropia]) => {
        const prestada = new RegExp(rePrestada, 'i');
        const propia = new RegExp(rePropia, 'i');
        const texto = (e) => (((e && e.textContent) || '')).replace(/\s+/g, ' ').trim();
        const cajas = [...doc.querySelectorAll('div, section, fieldset')]
            .filter((d) => prestada.test(texto(d)) && propia.test(texto(d)));
        if (!cajas.length) return { encontrado: false, motivo: 'sin_caja' };
        // La mas interna: la que menos descendientes tiene sigue conteniendo
        // las dos etiquetas y el control, sin arrastrar media pagina.
        const masInterno = (lista) => {
            if (!lista.length) return null;
            const copia = [...lista];
            copia.sort((a, b) => a.querySelectorAll('*').length - b.querySelectorAll('*').length);
            return copia[0];
        };
        const caja = masInterno(cajas);
        // El checkbox "Permitirme subir una selfie del propietario" vive en
        // este mismo modal en Compinche. NO es el selector de cuenta, y
        // pulsarlo activaria una opcion que el agente no pidio. Se mira solo
        // su entorno inmediato: subir hasta el primer `div` traia la caja
        // entera y descartaba tambien el control bueno.
        const ambas = (t) => prestada.test(t) && propia.test(t);
        // El entorno propio del control: se sube mientras el ancestro siga
        // hablando de UN solo lado. En cuanto aparecen los dos textos ya es
        // la caja compartida, y su texto no dice nada de este control.
        const entorno = (e) => {
            let n = e;
            let mejor = e;
            while (n && n !== caja) {
                if (ambas(texto(n))) break;
                mejor = n;
                n = n.parentElement;
            }
            return mejor;
        };
        const vecinos = (e) => [e.previousElementSibling, e.nextElementSibling]
            .map((v) => (v && !ambas(texto(v)) ? texto(v) : ''))
            .join(' ');
        const esDelPropietario = (e) => {
            const cerca = entorno(e);
            const etiquetas = [e.getAttribute('aria-label'), e.getAttribute('name'), e.id]
                .filter(Boolean).join(' ');
            return /propietario|owner\s*selfie|titular/i.test(
                etiquetas + ' ' + texto(cerca) + ' ' + vecinos(cerca)
            );
        };
        const interruptor = [...caja.querySelectorAll('[role="switch"], input[type="checkbox"]')]
            .find((c) => !esDelPropietario(c)) || null;
        const candidatos = [...caja.querySelectorAll('button, label, [role="radio"], span, div')];
        const senales = (e) => {
            if (!e) return null;
            const clases = typeof e.className === 'string' ? e.className : '';
            return {
                tag: e.tagName,
                rol: e.getAttribute('role'),
                aria: e.getAttribute('aria-checked'),
                data: e.hasAttribute('data-checked') ? (e.getAttribute('data-checked') || '') : null,
                off: Boolean(e.disabled) || e.getAttribute('aria-disabled') === 'true',
                acento: /text-primary|font-semibold|font-bold|bg-primary/.test(clases),
                clases: clases.slice(0, 120),
                texto: texto(e).slice(0, 50),
            };
        };
        // Tri-estado a proposito: true, false o null ("no se sabe"). Null no
        // es false: confundirlos es lo que hacia pulsar a ciegas.
        const activo = (s) => {
            if (!s) return null;
            if (s.aria === 'true' || s.data !== null) return true;
            if (s.aria === 'false') return false;
            if (s.off || s.acento) return true;
            return null;
        };
        // De todos los elementos que hablan de un solo lado se elige el que
        // LLEVA la senal, no el mas interno. En el panel real la etiqueta es
        // un <span> sin nada dentro de un <button disabled> con la clase de
        // acento: quedarse con el span mas interno es quedarse justo con el
        // unico trozo que no dice nada.
        const elegir = (lista) => {
            if (!lista.length) return null;
            return lista.find((e) => activo(senales(e)) !== null) || masInterno(lista);
        };
        const ladoPrestada = elegir(
            candidatos.filter((b) => prestada.test(texto(b)) && !propia.test(texto(b)))
        );
        const ladoPropia = elegir(
            candidatos.filter((b) => propia.test(texto(b)) && !prestada.test(texto(b)))
        );
        const sPrestada = senales(ladoPrestada);
        const sPropia = senales(ladoPropia);
        const p = activo(sPrestada);
        const q = activo(sPropia);
        let estado = null;
        if (p === true && q !== true) estado = true;
        else if (q === true && p !== true) estado = false;
        else if (p === false && q === null) estado = false;
        else if (q === false && p === null) estado = true;
        return {
            encontrado: Boolean(ladoPrestada || ladoPropia),
            motivo: (ladoPrestada || ladoPropia) ? null : 'sin_lados',
            prestada: estado,
            aria: interruptor ? interruptor.getAttribute('aria-checked') : null,
            radiografia: {
                prestada: sPrestada,
                propia: sPropia,
                sw: senales(interruptor),
            },
        };
    }"""

    # Cuanto se espera a que el control refleje el cambio tras pulsarlo.
    CUENTA_SWITCH_TIMEOUT_MS = 2_500
    # Cuanto se espera a poder LEER el estado antes de decidir nada. El panel
    # de Paripe se pinta justo despues de entrar: si se mira demasiado pronto
    # las dos etiquetas estan ahi pero todavia sin deshabilitar ni pintar, y
    # entonces no hay forma de saber cual esta activa. Esperar a que el sitio
    # termine es la diferencia entre leer bien y pulsar a ciegas.
    CUENTA_LECTURA_TIMEOUT_MS = 3_000
    # Y cuanto se espera cuando NO hay ni rastro del selector. Tiene que ser
    # corto: este paso esta en el camino del boton de verificacion, y gastar
    # ahi el presupuesto largo retrasa el click varios segundos en pantallas
    # donde el selector sencillamente no existe, que son la mayoria.
    CUENTA_BUSQUEDA_TIMEOUT_MS = 300
    # Cuanto se espera a confirmar algo que probablemente no se puede
    # confirmar: una opcion dibujada como tarjeta no lleva estado que leer.
    CONFIRMACION_CORTA_MS = 600

    def _leer_estado_de_cuenta(self, root) -> dict:
        """En que lado esta el selector de cuenta. Nunca lanza.

        `prestada` es tri-estado: True, False o None cuando no se pudo
        determinar. Quien llame NO debe tratar None como False.
        """

        opcion = self._opcion_prestada_de_radiogrupo(root)
        if opcion is not None:
            aria = None
            with suppress(Exception):
                aria = opcion.get_attribute("aria-checked")
            return {
                "encontrado": True,
                "prestada": self._radio_esta_marcado(opcion),
                "aria": aria,
                "modo": "radio",
            }
        try:
            estado = self._evaluar_en_la_raiz(
                root,
                self._JS_ESTADO_DE_CUENTA,
                [self._CUENTA_PRESTADA_RE, self._CUENTA_PROPIA_RE],
            )
        except Exception as exc:  # noqa: BLE001 - si no se puede mirar, no hay paso que dar
            return {
                "encontrado": False,
                "motivo": f"error:{type(exc).__name__}",
                "modo": "switch",
            }
        if not isinstance(estado, dict):
            return {"encontrado": False, "motivo": "sin_respuesta", "modo": "switch"}
        estado["modo"] = "switch"
        return estado

    def _opcion_prestada_de_radiogrupo(self, root):
        """La tarjeta "Cuenta prestada" de un grupo de radios, o None."""

        return self._opcion_de_radiogrupo(root, self._CUENTA_PRESTADA_RE)

    @staticmethod
    def _patron_de_textos(textos) -> str:
        """Una expresion que encaja con cualquiera de esos textos.

        OJO: el texto de la pagina lleva tildes, asi que NO se puede construir
        este patron a partir del texto normalizado sin acentos; no encajaria
        con "verificacion". Por eso se escapan los textos tal cual vienen -la
        lista ya trae la version con tilde y la version sin ella- y lo unico
        que se afloja son los espacios, que el sitio puede partir en varios.
        """

        import re as _re

        sueltas = []
        for texto in textos:
            if not texto or not texto.strip():
                continue
            # `re.escape` escapa el espacio en unas versiones de Python y no
            # en otras, asi que se contemplan las dos formas.
            parte = _re.escape(texto.strip())
            sueltas.append(parte.replace(r"\ ", r"\s+").replace(" ", r"\s+"))
        return "|".join(sueltas)

    def _opcion_de_radiogrupo(self, root, patron: str):
        """La opcion de un `role="radio"` cuyo texto encaja con `patron`."""

        import re as _re

        with suppress(Exception):
            opcion = (
                root.locator('[role="radio"]')
                .filter(has_text=_re.compile(patron, _re.I))
                .first
            )
            if opcion.count() > 0:
                return opcion
        return None

    # Una opcion de una lista de la que hay que elegir una. No siempre es un
    # `role="radio"`: a veces es una `label` con su input dentro, y a veces
    # una tarjeta cualquiera. Se prueban los tres, del mas fiable al menos.
    # Del mas especifico al mas general. `button` va el ultimo y no sobra: en
    # el dialogo del propietario cada opcion es literalmente
    # <button type="button" aria-expanded="false" class="flex w-full ...">
    # con el circulo dibujado como un <span aria-hidden>. Sin el, la opcion no
    # se encuentra por ningun lado.
    _SELECTORES_DE_OPCION = (
        '[role="radio"]',
        "label",
        'li, [role="option"]',
        'button, [role="button"]',
    )

    def _localizar_opcion(self, root, patron: str):
        """Lo que hay que pulsar para elegir esa opcion, o None."""

        import re as _re

        expresion = _re.compile(patron, _re.I)
        for selector in self._SELECTORES_DE_OPCION:
            with suppress(Exception):
                opcion = root.locator(selector).filter(has_text=expresion).last
                if opcion.count() > 0:
                    return opcion
        # Nada de lo de arriba encaja cuando la opcion no es un control de
        # verdad sino una tarjeta: un <div> con texto dentro, sin rol, sin
        # input y sin label. Entonces hay que hacer lo que hace una persona:
        # buscar el texto y subir hasta el trozo que responde al raton.
        return self._localizar_tarjeta_pulsable(root, patron)

    # Atributo que se pone y se quita para poder apuntar desde Python al
    # elemento que eligio el JS. Es la unica forma que funciona por igual
    # sobre una Page, un Frame y un Locator; una ruta CSS absoluta no sirve
    # dentro de un Locator, que busca solo entre sus descendientes.
    _MARCA_DE_OPCION = "data-ahl-opcion"

    _JS_TARJETA_PULSABLE = r"""(doc, [patron, marca]) => {
        const expresion = new RegExp(patron, 'i');
        const texto = (e) => ((e && e.textContent) || '').replace(/\s+/g, ' ').trim();
        const pulsable = (e) => {
            try {
                const estilo = e.ownerDocument.defaultView.getComputedStyle(e);
                if (estilo.cursor === 'pointer') return true;
            } catch (_) { /* sin estilo no se sabe */ }
            return Boolean(
                e.onclick
                || e.getAttribute('tabindex') !== null
                || e.getAttribute('role')
                || ['BUTTON', 'A', 'LABEL', 'INPUT'].includes(e.tagName)
            );
        };
        const visible = (e) => {
            try {
                const caja = e.getBoundingClientRect();
                const estilo = e.ownerDocument.defaultView.getComputedStyle(e);
                return caja.width > 1 && caja.height > 1
                    && estilo.visibility !== 'hidden' && estilo.display !== 'none';
            } catch (_) { return false; }
        };
        // Marcas de una busqueda anterior: si quedaran, Python podria coger
        // la de antes en vez de esta.
        try {
            for (const viejo of doc.querySelectorAll('[' + marca + ']')) {
                viejo.removeAttribute(marca);
            }
        } catch (_) { /* da igual, se sigue */ }
        let todos = [];
        try { todos = [...doc.querySelectorAll('*')]; } catch (_) { return null; }
        const contienen = todos.filter((e) => expresion.test(texto(e)) && visible(e));
        if (!contienen.length) return null;
        contienen.sort((a, b) => a.querySelectorAll('*').length - b.querySelectorAll('*').length);
        // El mas interno, y ahi se queda. Subir buscando "el contenedor
        // pulsable" parece mejor y es peor: el contenedor de las TRES
        // opciones tambien contiene este texto y tambien responde al raton,
        // asi que la subida acababa pulsando la lista entera y el click caia
        // en la primera tarjeta. Lo que hace una persona es pulsar las
        // palabras; el click burbujea solo hasta quien lo escuche.
        const elegido = contienen[0];
        // La cadena de padres se devuelve para el diagnostico: si el sitio
        // cambia, ahi se ve la forma real sin tener que adivinarla.
        const cadena = [];
        let actual = elegido;
        while (actual && actual.nodeType === 1 && cadena.length < 4) {
            cadena.push({
                tag: actual.tagName,
                id: actual.id || null,
                rol: actual.getAttribute('role'),
                pulsable: pulsable(actual),
            });
            actual = actual.parentElement;
        }
        try { elegido.setAttribute(marca, '1'); } catch (_) { return null; }
        return {
            tag: elegido.tagName,
            id: elegido.id || null,
            rol: elegido.getAttribute('role'),
            clases: (typeof elegido.className === 'string' ? elegido.className : '').slice(0, 160),
            pulsable: pulsable(elegido),
            texto: texto(elegido).slice(0, 80),
            cadena: cadena,
        };
    }"""

    def _localizar_tarjeta_pulsable(self, root, patron: str):
        """La tarjeta que hay que pulsar cuando la opcion no es un control.

        Marca el elemento con un atributo propio y lo busca por el. Tocar el
        DOM del sitio no es gratis, pero el atributo no cambia nada de lo que
        la pagina hace ni de como se ve, y se quita en cuanto se usa. La
        alternativa -devolver una ruta CSS- no funciona cuando la raiz es un
        Locator, que busca solo entre sus descendientes.
        """

        ficha = None
        with suppress(Exception):
            ficha = self._evaluar_en_la_raiz(
                root, self._JS_TARJETA_PULSABLE, [patron, self._MARCA_DE_OPCION]
            )
        if not isinstance(ficha, dict):
            return None
        resumen = dict(ficha)
        resumen["cadena"] = _a_texto_corto(resumen.get("cadena"))
        self._anotar("opcion_encontrada_como_tarjeta", **resumen)
        with suppress(Exception):
            opcion = root.locator(f"[{self._MARCA_DE_OPCION}]").first
            if opcion.count() > 0:
                return opcion
        return None

    def _quitar_marca_de_opcion(self, root) -> None:
        """Deja la pagina como estaba. Nunca lanza."""

        with suppress(Exception):
            self._evaluar_en_la_raiz(
                root,
                "(doc, marca) => { for (const e of doc.querySelectorAll('[' + marca + ']'))"
                " e.removeAttribute(marca); }",
                self._MARCA_DE_OPCION,
            )

    def _opcion_esta_marcada(self, opcion):
        """True, False o None si no se pudo saber. None NO es False."""

        marcado = self._radio_esta_marcado(opcion)
        if marcado is not None:
            return marcado
        # El dialogo del propietario no usa aria-checked: sus opciones son
        # botones de acordeon y lo que cambia al elegirlas es aria-expanded.
        # No es lo mismo que "marcada", pero es la unica senal que da el
        # sitio de que el click surtio efecto.
        with suppress(Exception):
            expandido = opcion.get_attribute("aria-expanded")
            if expandido == "true":
                return True
            if expandido == "false":
                return False
        # Una `label` no lleva aria-checked: lo lleva su input.
        with suppress(Exception):
            entrada = opcion.locator('input[type="radio"], input[type="checkbox"]').first
            if entrada.count() > 0:
                return bool(entrada.is_checked())
        return None

    def _elegir_opcion(self, root, patron: str, *, evento: str) -> str:
        """Deja marcada la opcion que encaja con `patron`. NUNCA lanza.

        Misma regla que el selector de cuenta: solo se pulsa con prueba
        positiva de que NO esta marcada. Si no se sabe, se pulsa igual, porque
        aqui la opcion marcada de fabrica es otra -el sitio trae elegida
        "Enviar enlace al dueno"- y no elegir es quedarse parado. La
        diferencia con el selector de cuenta es esa: alli no tocar era seguro,
        aqui no tocar es no avanzar.

        Respuestas: "ausente", "ya_estaba", "elegida", "no_confirmado".
        """

        self._capturar(root, f"antes_de_{evento}", patron=patron)
        opcion = self._localizar_opcion(root, patron)
        if opcion is None:
            self._anotar(f"{evento}_ausente")
            return "ausente"
        antes = self._opcion_esta_marcada(opcion)
        if antes is True:
            self._anotar(f"{evento}_ya_estaba")
            return "ya_estaba"

        with suppress(Exception):
            self._click_locator_resilient(
                opcion,
                phase="account_selection",
                error_message=f"No se pudo elegir la opcion '{patron}'.",
            )

        # Si antes de pulsar no habia forma de saber si estaba marcada -una
        # tarjeta suelta no tiene aria-checked ni input- tampoco la va a
        # haber despues. Esperar los 2,5 s enteros seria tiempo tirado en
        # cada corrida.
        espera_ms = self.CUENTA_SWITCH_TIMEOUT_MS if antes is False else self.CONFIRMACION_CORTA_MS
        limite = monotonic() + espera_ms / 1000
        while monotonic() < limite:
            if self._opcion_esta_marcada(opcion) is True:
                self._anotar(f"{evento}_elegida")
                self._capturar(root, f"tras_{evento}", resultado="elegida")
                self._quitar_marca_de_opcion(root)
                return "elegida"
            with suppress(Exception):
                root.wait_for_timeout(100)
        # Se pulso y no se pudo confirmar. No se vuelve a pulsar: un segundo
        # click en una lista de opciones puede deseleccionar lo que acaba de
        # quedar bien. Lo dira la pantalla siguiente.
        #
        # Y "no confirmado" aqui no es lo mismo que en el selector de cuenta:
        # una tarjeta sin aria-checked ni input no tiene forma de decir que
        # esta elegida, asi que lo normal es acabar aqui habiendola pulsado
        # bien. Por eso no se trata como fallo.
        self._anotar(f"{evento}_no_confirmada")
        self._capturar(root, f"tras_{evento}", resultado="no_confirmado")
        self._quitar_marca_de_opcion(root)
        return "no_confirmado"

    # --- Verificacion del propietario por video ---------------------------
    #
    # El dialogo del propietario trae tres opciones de acordeon. La de video
    # ("Verificacion automatica de video") se despliega con su propio
    # "Continuar": activo si la cuenta ya tiene las 3 selfies del dueno
    # guardadas, apagado si no ("Guarda las 3 selfies para continuar"). Con
    # el boton activo se usa el video; apagado, se omite como siempre.
    #
    # El boton se busca DENTRO de la caja de la opcion de video, nunca en
    # todo el dialogo: "Continuar con selfie" es el de omitir, y la fila
    # "Elegir 3 fotos" abre el selector de archivos del sistema y no debe
    # pulsarse jamas.

    _PATRON_VIDEO_DEL_PROPIETARIO = (
        r"verificaci[oó]n\s+autom[aá]tica\s+de\s+v[ií]deo"
        r"|automatic\s+video\s+verification"
        r"|verifica[cç][aã]o\s+autom[aá]tica\s+de\s+v[ií]deo"
    )
    # Cuanto se espera a que el "Continuar" del video se pinte y se encienda
    # tras desplegar la opcion (las miniaturas llegan un poco despues).
    _BOTON_DEL_VIDEO_MS = 2_500
    # Si sale apagado con "Guarda las 3 selfies", basta con este margen.
    _BOTON_DEL_VIDEO_APAGADO_MS = 800
    # Tras pulsar "Continuar" en el video el sitio verifica al dueno antes de
    # pedir la selfie, y eso tarda de 3 a 4 minutos. 6 de margen.
    ESPERA_TRAS_VIDEO_MS = 360_000
    # Cada cuanto se avisa en el panel de que se sigue esperando.
    AVISO_ESPERA_VIDEO_S = 15
    # Cada cuanto se mira si ya salio la selfie durante esa espera larga.
    SONDEO_VIDEO_MS = 500

    def _mientras_verifica_el_video(self, raiz, *, empezo: float, ultimo_aviso: float, progress_callback) -> float:
        """Una vuelta de la espera larga del video. Devuelve el ultimo aviso.

        Cierra avisos ajenos del sitio (en 4 minutos pueden salir) y cada
        `AVISO_ESPERA_VIDEO_S` dice en el panel cuanto lleva, para que no
        parezca colgado.
        """

        self._cerrar_dialogos_ajenos(raiz, momento="espera_video")
        ahora = monotonic()
        if ahora - ultimo_aviso < self.AVISO_ESPERA_VIDEO_S:
            return ultimo_aviso
        segundos = int(ahora - empezo)
        self.emit_progress(
            progress_callback,
            phase="account_selection",
            message=f"Verificacion por video en curso ({segundos // 60}:{segundos % 60:02d}). Suele tardar 3-4 minutos.",
        )
        return ahora

    _JS_BOTON_DEL_VIDEO = r"""(doc, [patron, marca]) => {
        const titulo = new RegExp(patron, 'i');
        const texto = (e) => ((e && e.textContent) || '').replace(/\s+/g, ' ').trim();
        const visible = (e) => {
            try {
                const caja = e.getBoundingClientRect();
                const estilo = e.ownerDocument.defaultView.getComputedStyle(e);
                return caja.width > 1 && caja.height > 1
                    && estilo.visibility !== 'hidden' && estilo.display !== 'none';
            } catch (_) { return false; }
        };
        try {
            for (const viejo of doc.querySelectorAll('[' + marca + ']')) viejo.removeAttribute(marca);
        } catch (_) { /* se sigue */ }
        const opcion = [...doc.querySelectorAll('button, [role="button"]')]
            .find((b) => titulo.test(texto(b)));
        if (!opcion) return { estado: 'sin_opcion' };
        const caja = opcion.parentElement;
        if (!caja) return { estado: 'sin_caja' };
        const seguir = /^(continuar|continue|seguir|siguiente|next)\b/i;
        const boton = [...caja.querySelectorAll('button, [role="button"]')]
            .filter((b) => b !== opcion && !opcion.contains(b) && visible(b))
            .find((b) => seguir.test(texto(b)) && !/selfie/i.test(texto(b)));
        if (!boton) return { estado: 'sin_boton', expandida: opcion.getAttribute('aria-expanded') };
        const clases = typeof boton.className === 'string' ? boton.className : '';
        const pide_fotos = /guarda\s+las\s+(3|tres)\s+selfies|save\s+(the\s+)?(3|three)\s+selfies|salve\s+as\s+(3|tr[eê]s)\s+selfies/i
            .test(texto(caja));
        const apagado = Boolean(boton.disabled)
            || boton.getAttribute('aria-disabled') === 'true'
            || pide_fotos;
        if (apagado) {
            return { estado: 'apagado', pide_fotos: pide_fotos, disabled: Boolean(boton.disabled),
                     clases: clases.slice(0, 120) };
        }
        try { boton.setAttribute(marca, '1'); } catch (_) { return { estado: 'sin_marca' }; }
        return { estado: 'listo', texto: texto(boton).slice(0, 40) };
    }"""

    def _titulos_del_propietario(self) -> tuple[str, ...]:
        """Solo los TITULOS del dialogo del propietario, sin sus botones.

        "Continuar con selfie" y compania ya se buscan como botones; aqui
        interesa reconocer el dialogo aunque no muestre ninguno de ellos.
        """

        import re as _re

        return tuple(
            texto
            for texto in self._selectors.owner_verification_texts
            if _re.search(r"propietari|propriet|owner account", texto, _re.I)
        )

    def _estado_del_boton_del_video(self, root) -> dict:
        """{'estado': 'listo'|'apagado'|'sin_boton'|'sin_opcion'|...}. Nunca lanza."""

        with suppress(Exception):
            ficha = self._evaluar_en_la_raiz(
                root,
                self._JS_BOTON_DEL_VIDEO,
                [self._PATRON_VIDEO_DEL_PROPIETARIO, self._MARCA_DE_OPCION],
            )
            if isinstance(ficha, dict):
                return ficha
        return {"estado": "error"}

    def _intentar_verificacion_por_video(self, root, *, progress_callback=None) -> bool:
        """Elige la verificacion por video y pulsa su "Continuar" si esta activo.

        True solo si se pulso el "Continuar" del video. False en cualquier otro
        caso -sin opcion de video, boton apagado porque faltan las fotos, o
        no se encontro-, y entonces quien llama sigue omitiendo como siempre.
        Nunca lanza por no encontrar algo; solo el click en si puede fallar.
        """

        resultado = self._elegir_opcion(
            root, self._PATRON_VIDEO_DEL_PROPIETARIO, evento="verificacion_por_video"
        )
        if resultado == "ausente":
            return False

        empezo = monotonic()
        limite = empezo + self._BOTON_DEL_VIDEO_MS / 1000
        ficha: dict = {}
        while True:
            ficha = self._estado_del_boton_del_video(root)
            if ficha.get("estado") == "listo" or monotonic() >= limite:
                break
            # Apagado y pidiendo las 3 selfies es una respuesta, no un "aun
            # no ha cargado": tras un margen corto se pasa a omitir.
            if (
                ficha.get("estado") == "apagado"
                and ficha.get("pide_fotos")
                and monotonic() - empezo >= self._BOTON_DEL_VIDEO_APAGADO_MS / 1000
            ):
                break
            # Un Locator no tiene wait_for_timeout; su pagina si.
            esperar = getattr(root, "wait_for_timeout", None) or getattr(
                getattr(root, "page", None), "wait_for_timeout", None
            )
            with suppress(Exception):
                esperar(150)

        self._capturar(root, "boton_del_video", **{k: v for k, v in ficha.items() if k != "texto"})
        if ficha.get("estado") != "listo":
            self._quitar_marca_de_opcion(root)
            self._anotar("verificacion_por_video_no_disponible", **ficha)
            self.emit_progress(
                progress_callback,
                phase="account_selection",
                message="Verificacion por video sin fotos del dueno: se omite la verificacion.",
            )
            return False

        boton = root.locator(f"[{self._MARCA_DE_OPCION}]").first
        self.emit_progress(
            progress_callback,
            phase="account_selection",
            message="Verificacion del propietario: usando la verificacion automatica de video.",
        )
        try:
            self._click_locator_fast_or_resilient(
                boton,
                phase="account_selection",
                error_message="No se pudo presionar 'Continuar' en la verificacion por video.",
            )
        finally:
            self._quitar_marca_de_opcion(root)
        self._anotar("verificacion_por_video_continuar")
        return True

    @staticmethod
    def _radio_esta_marcado(opcion):
        """True, False o None si no se pudo saber. None NO es False."""

        with suppress(Exception):
            # Headless UI lo pone vacio (`data-checked=""`), asi que vale con
            # que exista: comparar contra "true" daria siempre falso.
            if opcion.get_attribute("data-checked") is not None:
                return True
        aria = None
        with suppress(Exception):
            aria = opcion.get_attribute("aria-checked")
        if aria == "true":
            return True
        if aria == "false":
            return False
        return None

    def _esperar_estado_de_cuenta(self, root, *, busqueda_ms: int | None = None) -> dict:
        """Lee el selector hasta poder decir en que lado esta, o se rinde.

        Devuelve la primera lectura concluyente; si no la hay, la ultima que
        consiguio, para que quede en el log tal cual se vio.
        """

        ahora = monotonic()
        # Dos presupuestos: uno corto para encontrarlo y otro largo para
        # leerlo. Mientras no aparezca se espera poco, porque lo normal es
        # que no este; en cuanto aparece se le da tiempo a terminar de
        # pintarse, que es cuando merece la pena esperar.
        if busqueda_ms is None:
            busqueda_ms = self.CUENTA_BUSQUEDA_TIMEOUT_MS
        limite = ahora + busqueda_ms / 1000
        largo = ahora + self.CUENTA_LECTURA_TIMEOUT_MS / 1000
        ultimo: dict = {"encontrado": False, "motivo": "sin_lectura"}
        while True:
            ultimo = self._leer_estado_de_cuenta(root)
            if ultimo.get("encontrado"):
                if ultimo.get("prestada") is not None:
                    return ultimo
                limite = largo
            if monotonic() >= limite:
                return ultimo
            with suppress(Exception):
                root.wait_for_timeout(150)

    def _asegurar_cuenta_prestada(
        self, root, *, progress_callback=None, busqueda_ms: int | None = None
    ) -> str:
        """Intenta dejar el selector en 'Cuenta prestada'. NUNCA lanza.

        Respuestas: "ausente" (no hay selector en esta pantalla, que es lo
        normal en la mayoria de pasos), "ya_estaba", "indeterminado" (esta,
        pero no se pudo leer en que lado), "cambiado" y "no_confirmado".

        Lo importante es lo que NO hace: no tumba la corrida. La primera
        version lanzaba si no conseguia confirmar el cambio, y eso convirtio
        en fallo seguro un flujo que antes funcionaba sin tocar el selector.
        Un paso de conveniencia no puede ser la causa de que una corrida
        muera: si no se puede confirmar, se avisa, se deja anotado que leyo y
        el flujo sigue. Si de verdad hacia falta la cuenta prestada, el sitio
        lo dira mas adelante con su propio error, que es informacion real; si
        la lectura estaba equivocada, la corrida se salva.
        """

        estado = self._esperar_estado_de_cuenta(root, busqueda_ms=busqueda_ms)
        self._capturar(root, "selector_de_cuenta", **self._detalles(estado))
        if not estado.get("encontrado"):
            # Se anota aunque no haya nada: distinguir "no hay selector en esta
            # pantalla" de "lo hay y no lo vi" es justo lo que hace falta para
            # diagnosticar, y desde fuera las dos se parecen al silencio.
            self._anotar("cuenta_selector_ausente", **self._detalles(estado))
            return "ausente"
        marcado = estado.get("prestada")
        if marcado is True:
            self._record_run_stat("cuenta_prestada_ya_activa", **self._detalles(estado))
            return "ya_estaba"
        if marcado is None:
            # No se sabe en que lado esta. No se toca: pulsar a ciegas puede
            # voltear un selector que ya estaba en prestada y tumbar una
            # corrida que iba bien. Queda la radiografia en el log.
            self._anotar("cuenta_estado_indeterminado", **self._detalles(estado))
            self.emit_progress(
                progress_callback,
                phase="account_selection",
                message=(
                    "No se pudo leer en que lado esta el selector de cuenta."
                    " Se deja como esta para no empeorarlo."
                ),
            )
            return "indeterminado"

        self._anotar("cuenta_en_propia_detectada", **self._detalles(estado))
        self.emit_progress(
            progress_callback,
            phase="account_selection",
            message="El selector parece estar en 'Cuenta propia'. Cambiando a 'Cuenta prestada'...",
        )
        control = self._localizar_control_de_cuenta(root)
        if control is None:
            self._anotar("cuenta_sin_control", **self._detalles(estado))
            self.emit_progress(
                progress_callback,
                phase="account_selection",
                message=(
                    "No se encontro el control para cambiar la cuenta. Se sigue"
                    " sin tocarlo."
                ),
            )
            return "no_confirmado"

        with suppress(Exception):
            self._click_locator_resilient(
                control,
                phase="account_selection",
                error_message="No se pudo pulsar el control de cuenta prestada/propia.",
            )

        limite = monotonic() + self.CUENTA_SWITCH_TIMEOUT_MS / 1000
        ultimo = estado
        while monotonic() < limite:
            ultimo = self._leer_estado_de_cuenta(root)
            if ultimo.get("prestada") is True:
                self._anotar("cuenta_prestada_activada", **self._detalles(ultimo))
                self.emit_progress(
                    progress_callback,
                    phase="account_selection",
                    message="Selector puesto en 'Cuenta prestada'.",
                )
                return "cambiado"
            with suppress(Exception):
                root.wait_for_timeout(100)

        # No se pudo confirmar. Se anota TODO lo que se leyo -antes y despues-
        # porque la causa mas probable es que la lectura del estado este
        # equivocada para esta pantalla, y sin esos datos no hay forma de
        # saberlo desde fuera.
        self._anotar(
            "cuenta_prestada_no_confirmada",
            antes=self._detalles(estado),
            despues=self._detalles(ultimo),
        )
        self.emit_progress(
            progress_callback,
            phase="account_selection",
            message=(
                "No se pudo confirmar que el selector quedara en 'Cuenta"
                " prestada'. La corrida sigue: si el sitio lo necesita, lo dira."
            ),
        )
        return "no_confirmado"

    @staticmethod
    def _detalles(estado: dict) -> dict:
        """Lo que se leyo del selector, para el log. Sin el no hay diagnostico."""

        radiografia = estado.get("radiografia")
        if radiografia is not None and not isinstance(radiografia, str):
            radiografia = _a_texto_corto(radiografia)
        return {
            "modo": estado.get("modo"),
            "prestada": estado.get("prestada"),
            "aria": estado.get("aria"),
            "encontrado": estado.get("encontrado"),
            "motivo": estado.get("motivo"),
            "radiografia": radiografia,
        }

    def _anotar(self, evento: str, **detalles) -> None:
        """Deja el evento en la linea de tiempo y en las estadisticas."""

        registrar = getattr(self, "_record_timeline_event", None)
        if callable(registrar):
            with suppress(Exception):
                registrar(evento, **detalles)
        with suppress(Exception):
            self._record_run_stat(evento, **detalles)

    def _localizar_control_de_cuenta(self, root):
        """Lo que hay que pulsar para quedarse en "Cuenta prestada".

        En un grupo de radios es la tarjeta misma; en un switch, el switch.
        """

        import re as _re

        opcion = self._opcion_prestada_de_radiogrupo(root)
        if opcion is not None:
            return opcion

        with suppress(Exception):
            caja = (
                root.locator("div")
                .filter(has_text=_re.compile(self._CUENTA_PRESTADA_RE, _re.I))
                .filter(has_text=_re.compile(self._CUENTA_PROPIA_RE, _re.I))
                .last
            )
            interruptor = (
                caja.locator('[role="switch"], input[type="checkbox"]')
                # Mismo motivo que en el JS: el checkbox de la selfie del
                # propietario esta en el mismo modal y no es este control.
                .filter(has_not_text=_re.compile("propietario|titular|owner", _re.I))
                .first
            )
            if interruptor.count() > 0:
                return interruptor
        with suppress(Exception):
            suelto = root.locator('[role="switch"]').first
            if suelto.count() > 0:
                return suelto
        return None

    def _dispatch_final_click_once(self, button, *, progress_callback=None) -> Exception | None:
        """Despacha el click final exactamente una vez.

        Devuelve la excepcion si Playwright no lo confirmo, y NUNCA reintenta: un
        timeout no prueba que el click no llegara al sitio, y force=True, press() o
        evaluate("node.click()") habrian activado el boton una segunda vez.
        """

        try:
            button.click(timeout=self.FINAL_CLICK_DISPATCH_TIMEOUT_MS)
        except Exception as exc:  # noqa: BLE001 - puede haber llegado igualmente
            self.emit_progress(
                progress_callback,
                phase="final_submit",
                message=(
                    "El click final se despacho pero Playwright no lo confirmo "
                    f"({type(exc).__name__}). No se reintenta: se verifica el resultado."
                ),
            )
            return exc
        return None

    # Presupuesto para despachar el click final. Se mide una sola vez: si expira,
    # NO se reintenta, porque el click puede haber llegado al sitio igualmente.
    FINAL_CLICK_DISPATCH_TIMEOUT_MS = 2_000
    # Presupuesto para esperar a que el boton final quede visible/habilitado. Esta
    # espera SI es reintentable: ocurre antes de enviar nada al sitio.
    FINAL_CLICK_READY_TIMEOUT_MS = 1_500
    # Cuanto se sondea, ANTES de marcar nada, a que el boton final se pueda
    # pulsar (habilitado y sin nada encima). Nada se ha enviado todavia.
    FINAL_CLICK_CLICKABLE_TIMEOUT_S = 15.0
    FINAL_CLICK_TRIAL_TIMEOUT_MS = 800
    FINAL_CLICK_TRIAL_PAUSE_MS = 250
    MENSAJE_BOTON_NO_PULSABLE = "El botón 'He llegado' está deshabilitado o tapado; no se pulsó."

    @staticmethod
    def _admite_trial(button) -> bool:
        """Solo un click con parametro `trial` explicito sirve para ensayar sin pulsar."""

        try:
            return "trial" in inspect.signature(button.click).parameters
        except (AttributeError, TypeError, ValueError):
            return False

    def _error_boton_no_pulsable(self) -> Exception:
        # Importado aqui: sitio_de_bloques importa este modulo. Sus `except`
        # convierten este error en `failed` en fase final_submit.
        from automation.sitio_de_bloques import ErrorDeFlujo

        return ErrorDeFlujo("final_submit", self.MENSAJE_BOTON_NO_PULSABLE)

    def _esperar_boton_pulsable(self, button, *, page=None) -> None:
        """Comprueba con `trial=True` (no pulsa) que el click final puede salir.

        Sin esto se marcaba la corrida como pulsada y el click expiraba contra un
        boton deshabilitado o tapado: cero clicks y minutos de espera. Lanza si
        no hay forma; como no se despacho nada, es seguro reintentar la corrida.
        """

        if not self._admite_trial(button):
            return
        limite = monotonic() + self.FINAL_CLICK_CLICKABLE_TIMEOUT_S
        while True:
            self._raise_if_cancelled()
            try:
                button.click(trial=True, timeout=self.FINAL_CLICK_TRIAL_TIMEOUT_MS)
                return
            except Exception:  # noqa: BLE001 - todavia no se puede pulsar
                pass
            if monotonic() >= limite:
                raise self._error_boton_no_pulsable()
            self._cerrar_dialogos_ajenos(page if page is not None else button, momento="final_submit")
            self._apartar_lo_que_tape(button)
            with suppress(Exception):
                page.wait_for_timeout(self.FINAL_CLICK_TRIAL_PAUSE_MS)

    def _try_fast_click_final_from_flow_context(
        self,
        page,
        context,
        progress_callback: ProgressCallback | None,
        *,
        source: str,
    ) -> bool:
        if context is None:
            return False
        if not hasattr(context, "locator"):
            return False
        page_url = self._safe_page_url(page)
        looks_like_body = getattr(self, "_looks_like_body_context", None)
        if callable(looks_like_body) and looks_like_body(context):
            self.emit_progress(progress_callback, phase="block_read", message="dashboard/body descartado como contexto principal")
            return False
        find_button = getattr(self, "_find_final_submit_button", None)
        if not callable(find_button):
            return False
        try:
            button = find_button(context, page=page)
        except TypeError:
            button = find_button(context)
        if button is None:
            return False
        context_has_block_details = getattr(self, "_context_has_block_details", None)
        if callable(context_has_block_details) and not context_has_block_details(context):
            return False
        capture_snapshot = getattr(self, "_capture_block_snapshot_text", None)
        snapshot_text = capture_snapshot(context, page) if callable(capture_snapshot) else safe_root_text(context)
        setattr(self, "_latest_block_snapshot_text", snapshot_text)
        set_active_flow_context = getattr(self, "_set_active_flow_context", None)
        if callable(set_active_flow_context):
            set_active_flow_context(context, page=page, source=source)
        remember_candidate = getattr(self, "_remember_final_button_candidate", None)
        if callable(remember_candidate):
            remember_candidate(context=context, button=button, page=page, source=source)
        self._mark_phase_timing("block_visual_detected", source=source, url=page_url)
        self._record_run_stat("block_visual_detected", source=source, url=page_url)
        self._esperar_boton_pulsable(button, page=page)
        self.emit_progress(progress_callback, phase="final_submit", message="bloque detectado por boton final: click inmediato")
        self._mark_phase_timing("final_click_started", source=source, url=page_url)
        self._record_run_stat("final_click_started", source=source, url=page_url)

        # UNA SOLA ACTIVACION POR CORRIDA.
        #
        # El flag se marca ANTES de despachar, no despues: un timeout de Playwright
        # no prueba que el click no llegara al sitio. El patron anterior
        # (click -> click(force=True) -> evaluate("node.click()")) podia enviar el
        # bloque tres veces cuando el primer click si llego pero la comprobacion
        # post-click expiro por una navegacion o un detach del iframe.
        from time import monotonic

        dispatch_at = monotonic()
        setattr(self, "_final_submit_already_clicked", True)
        setattr(self, "_final_submit_fast_clicked_at", dispatch_at)
        mark_clicked = getattr(self, "_mark_final_submit_clicked", None)
        if callable(mark_clicked):
            mark_clicked(clicked_at=dispatch_at)

        dispatch_error: Exception | None = None
        try:
            button.click(timeout=self.FINAL_CLICK_DISPATCH_TIMEOUT_MS)
        except Exception as exc:  # noqa: BLE001 - puede haber llegado igualmente
            dispatch_error = exc

        self._mark_phase_timing(
            "final_click_done",
            source=source,
            url=page_url,
            dispatch_error=type(dispatch_error).__name__ if dispatch_error is not None else None,
        )
        self._record_run_stat(
            "final_click_done",
            source=source,
            url=page_url,
            dispatch_error=type(dispatch_error).__name__ if dispatch_error is not None else None,
        )
        if dispatch_error is None:
            self.emit_progress(
                progress_callback,
                phase="final_submit",
                message="boton final presionado directamente desde contexto activo",
            )
        else:
            # No se reintenta: se deja que la deteccion de resultado decida.
            self.emit_progress(
                progress_callback,
                phase="final_submit",
                message=(
                    "El click final se despacho pero Playwright no lo confirmo "
                    f"({type(dispatch_error).__name__}). No se reintenta: se verifica el resultado."
                ),
            )
        return True

    @abstractmethod
    def execute(
        self,
        request: ProcessExecutionRequest,
        *,
        local_config: LocalConfig,
        progress_callback: ProgressCallback | None = None,
    ) -> SiteExecutionResult:
        raise NotImplementedError

    @staticmethod
    def emit_progress(
        progress_callback: ProgressCallback | None,
        *,
        phase: str,
        message: str,
    ) -> None:
        if progress_callback is not None:
            progress_callback(phase, message)
