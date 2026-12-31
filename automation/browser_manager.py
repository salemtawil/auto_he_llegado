from __future__ import annotations

from dataclasses import dataclass
import logging
import os
from pathlib import Path
import shutil
import signal
import subprocess
import threading
from time import time
from contextlib import suppress
import weakref

from config.settings import Settings, get_settings

_LOGGER = logging.getLogger(__name__)

# psutil solo se usa para SABER si a un driver todavia le cuelga un navegador.
# Matar no lo necesita. Si falta, la limpieza al cerrar la app sigue completa y
# lo unico que se pierde es detectar que el operador cerro la ventana a mitad.
try:  # pragma: no cover - depende del entorno
    import psutil
except Exception:  # noqa: BLE001
    psutil = None


def _browser_process_names() -> tuple[str, ...]:
    """Fragmentos de nombre, NO nombres exactos.

    El nombre real del proceso del navegador cambia por plataforma y por canal:

        Windows   chrome.exe
        macOS     Google Chrome                 (el del sistema)
        macOS     Google Chrome for Testing     (el que trae Playwright)

    La comparacion por igualdad dejaba fuera los dos de macOS, y eso no era un
    detalle cosmetico: browser_still_attached devolvia False ("no hay
    navegador") con el navegador delante, y el vigilante mataba la sesion del
    agente a los 5 segundos de abrirla. Paso de verdad en el Mac Mini el
    2026-10-17 (run_id=1, pid=1625).

    Buscar por fragmento no corre el riesgo de alcanzar a un proceso ajeno
    porque solo se mira entre los hijos de NUESTRO driver.
    """

    return ("chrome", "chromium", "msedge", "edge")


def _parece_navegador(child: object) -> bool:
    """Si ese hijo del driver es un navegador. Nunca lanza.

    Mira el nombre y, por si psutil lo devuelve truncado (en macOS el nombre
    del proceso se corta), tambien el nombre del ejecutable.
    """

    etiquetas: list[str] = []
    with suppress(Exception):
        etiquetas.append(child.name() or "")
    with suppress(Exception):
        etiquetas.append(Path(child.exe() or "").name)
    fragmentos = _browser_process_names()
    for etiqueta in etiquetas:
        texto = etiqueta.lower()
        if any(fragmento in texto for fragmento in fragmentos):
            return True
    return False


def capture_driver_pid(playwright: object) -> int | None:
    """PID del proceso driver de Playwright (node), o None.

    ATENCION: usa atributos privados de Playwright. El proyecto fija
    playwright>=1.52,<2.0; si una version mueve esta ruta, esto devuelve None y
    la app sigue funcionando, solo que sin poder matar drivers huerfanos.
    Verificado en playwright 1.63.
    """

    for path in (
        ("_impl_obj", "_connection", "_transport", "_proc"),
        ("_connection", "_transport", "_proc"),
    ):
        current = playwright
        for attribute in path:
            current = getattr(current, attribute, None)
            if current is None:
                break
        pid = getattr(current, "pid", None)
        if isinstance(pid, int) and pid > 0:
            return pid
    return None


def browser_still_attached(driver_pid: int | None) -> bool | None:
    """True si al driver le cuelga algun navegador, False si no, None si no se sabe.

    None significa "sin psutil, no puedo saberlo": quien llama NO debe matar
    nada en ese caso, para no cerrarle el navegador al operador por error.
    """

    if driver_pid is None:
        # No se pudo capturar el PID (API privada de Playwright movida). Eso es
        # "no lo se", NO "no hay navegador": devolver False aqui hacia que el
        # vigilante matase sesiones VIVAS.
        return None
    if psutil is None:
        return None
    try:
        process = psutil.Process(driver_pid)
        if process.status() == psutil.STATUS_ZOMBIE:
            return False
        hijos = process.children(recursive=True)
        for child in hijos:
            if _parece_navegador(child):
                return True
        if hijos:
            # Al driver le cuelga descendencia, pero ninguna se reconoce como
            # navegador. Eso es "no lo se", NO "no hay navegador": confundir
            # las dos cosas es exactamente lo que mataba sesiones vivas cuando
            # el nombre del proceso no estaba en la lista. Con esta guarda, el
            # dia que cambie un nombre o aparezca otra plataforma el fallo es
            # "no se limpia un huerfano", no "se mata al agente a media faena".
            return None
        return False
    except psutil.NoSuchProcess:
        # El driver ya no existe: no queda navegador que proteger.
        return False
    except psutil.Error:
        # AccessDenied, TimeoutExpired... son "no lo se", no "no hay nada".
        return None


def driver_process_alive(pid: int | None) -> bool:
    """True solo si ese PID sigue siendo NUESTRO driver, vivo.

    Comprueba la identidad (hijo directo de este proceso y no zombie) para no
    matar a un proceso ajeno que haya reutilizado el PID despues de que
    playwright.stop() liberase el original. Sin psutil devuelve False: mas vale
    no rematar que matar a ciegas.
    """

    if not pid or pid <= 0 or psutil is None:
        return False
    try:
        process = psutil.Process(pid)
        if process.status() == psutil.STATUS_ZOMBIE:
            return False
        return process.ppid() == os.getpid()
    except psutil.Error:
        return False


def kill_process_tree(pid: int | None) -> bool:
    """Mata el proceso y toda su descendencia. No necesita psutil.

    Matar el driver arrastra al navegador que lanzo, asi que basta con esto
    para dejar la maquina limpia.
    """

    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            # /T mata el arbol de ESE pid y solo de ese: no afecta a otra
            # corrida simultanea, que tiene su propio driver.
            completed = subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            # taskkill devuelve != 0 si el proceso ya no existia: informar True
            # en ese caso hacia que el recuento y el log mintiesen.
            return completed.returncode == 0
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("No se pudo terminar el proceso %s: %s", pid, exc)
            return False
    killed = False
    if psutil is not None:
        try:
            process = psutil.Process(pid)
            for child in process.children(recursive=True):
                with suppress(Exception):
                    child.kill()
            process.kill()
            with suppress(Exception):
                process.wait(timeout=5)
            killed = True
        except psutil.NoSuchProcess:
            return False
        except psutil.Error as exc:
            _LOGGER.warning("No se pudo terminar el arbol de %s: %s", pid, exc)
    if not killed:
        try:
            os.kill(pid, signal.SIGKILL)
            killed = True
        except ProcessLookupError:
            return False
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("No se pudo terminar el proceso %s: %s", pid, exc)
            return False
    # Evita dejar zombies: el driver es hijo directo de este proceso.
    with suppress(Exception):
        os.waitpid(pid, os.WNOHANG)
    return killed


# Cuenta exacta de sesiones vivas en memoria. Es un WeakSet: una sesion sale de
# aqui sola en cuanto el recolector la libera, asi que si el numero sube corrida
# tras corrida es que ALGUIEN sigue guardando una referencia. Y una sesion viva
# sostiene Playwright entero -conexion, buffers del protocolo, navegador,
# contexto y pagina-, que es mucha memoria por corrida.
_SESIONES_VIVAS: "weakref.WeakValueDictionary[int, object]" = weakref.WeakValueDictionary()


def sesiones_vivas_en_memoria() -> int:
    """Cuantos objetos de sesion siguen sin reciclarse. -1 si no se puede saber."""

    try:
        return len(_SESIONES_VIVAS)
    except Exception:  # noqa: BLE001
        return -1


@dataclass
class BrowserSession:
    playwright: object
    browser: object
    context: object
    page: object
    keep_open: bool = False
    run_id: int = 0
    profile_dir: str | None = None
    cleanup_profile_dir: bool = False
    disconnect_only: bool = False
    _closed: bool = False
    _engine_phase_lock: object | None = None
    _engine_phase_history: list[dict] | None = None
    _owner_thread_ident: int | None = None
    # Hilo que creo la sesion. Cuando muere, la corrida termino: es un dato,
    # no una suposicion, y por eso sirve para decidir cuando una sesion que se
    # dejo abierta ya no la esta mirando nadie.
    _owner_thread: object | None = None
    # Momento en que se vio por primera vez que la corrida habia terminado.
    _abandoned_since: float | None = None
    # Navegador que abrio el agente a mano desde la interfaz. Su hilo muere en
    # cuanto termina de navegar, asi que para el vigilante seria una corrida
    # abandonada y lo cerraria a los 15 minutos mientras el agente lo usa. Solo
    # lo cierra el boton "Navegadores" o la salida de la app.
    operator_owned: bool = False
    # PID del driver de Playwright. Es la UNICA via de cierre desde otro hilo:
    # la API sync queda atada al hilo que la arranco, asi que cuando el hilo de
    # la corrida muere, page/context/browser/playwright son inservibles.
    _driver_pid: int | None = None

    def __post_init__(self) -> None:
        self._engine_phase_lock = threading.Lock()
        self._engine_phase_history = []
        if self._driver_pid is None:
            self._driver_pid = capture_driver_pid(self.playwright)
        # Playwright's sync API is bound to the thread that started the driver:
        # calling page/frame methods from any other thread raises. Diagnostics run
        # from the UI must check this before touching the live session.
        self._owner_thread_ident = threading.get_ident()
        self._owner_thread = threading.current_thread()
        with suppress(Exception):
            _SESIONES_VIVAS[id(self)] = self

    def run_is_still_running(self) -> bool:
        """True mientras el hilo que creo la sesion siga vivo.

        Si no se sabe, se responde True: nunca cerrar por duda.
        """

        hilo = self._owner_thread
        if hilo is None:
            return True
        try:
            return bool(hilo.is_alive())
        except Exception:  # noqa: BLE001
            return True

    def is_owned_by_current_thread(self) -> bool:
        """True when the caller may use this session's Playwright objects."""

        return self._owner_thread_ident == threading.get_ident()

    def close(self) -> None:
        self._close_internal(force=False)

    def shutdown(self) -> None:
        self._close_internal(force=True)

    def clear_auth_state(self, page: object | None = None) -> dict[str, object]:
        report: dict[str, object] = {
            "cookies_cleared": False,
            "local_storage_cleared": False,
            "session_storage_cleared": False,
            "indexeddb_cleared": False,
            "cache_storage_cleared": False,
            "service_workers_unregistered": False,
            "origin": None,
        }
        with suppress(Exception):
            self.context.clear_cookies()
            report["cookies_cleared"] = True
        target_page = page or self.page
        target_url = str(getattr(target_page, "url", "") or "")
        if not target_url.startswith(("http://", "https://")):
            return report
        report["origin"] = target_url
        with suppress(Exception):
            storage_report = target_page.evaluate(
                """async () => {
                    const result = {
                        local_storage_cleared: false,
                        session_storage_cleared: false,
                        indexeddb_cleared: false,
                        cache_storage_cleared: false,
                        service_workers_unregistered: false,
                    };
                    try {
                        window.localStorage?.clear();
                        result.local_storage_cleared = true;
                    } catch (_error) {}
                    try {
                        window.sessionStorage?.clear();
                        result.session_storage_cleared = true;
                    } catch (_error) {}
                    try {
                        if ("serviceWorker" in navigator) {
                            const registrations = await navigator.serviceWorker.getRegistrations();
                            await Promise.all(registrations.map((registration) => registration.unregister()));
                            result.service_workers_unregistered = true;
                        }
                    } catch (_error) {}
                    try {
                        if ("caches" in window) {
                            const keys = await caches.keys();
                            await Promise.all(keys.map((key) => caches.delete(key)));
                            result.cache_storage_cleared = true;
                        }
                    } catch (_error) {}
                    try {
                        if (indexedDB && typeof indexedDB.databases === "function") {
                            const databases = await indexedDB.databases();
                            await Promise.all(
                                (databases || [])
                                    .map((item) => item && item.name)
                                    .filter(Boolean)
                                    .map(
                                        (name) =>
                                            new Promise((resolve) => {
                                                try {
                                                    const request = indexedDB.deleteDatabase(name);
                                                    request.onsuccess = () => resolve(true);
                                                    request.onerror = () => resolve(false);
                                                    request.onblocked = () => resolve(false);
                                                } catch (_error) {
                                                    resolve(false);
                                                }
                                            }),
                                    ),
                            );
                            result.indexeddb_cleared = true;
                        }
                    } catch (_error) {}
                    return result;
                }"""
            )
            if isinstance(storage_report, dict):
                report.update(storage_report)
        return report

    def record_engine_phase_usage(
        self,
        *,
        phase: str,
        source: str,
        note: str | None = None,
        state: dict | None = None,
    ) -> None:
        entry = {
            "phase": phase,
            "source": source,
            "note": note,
            "observedAt": str(int(time() * 1000)),
            "frameRole": (state or {}).get("frameRole"),
            "frameUrl": (state or {}).get("frameUrl"),
        }
        with self._engine_phase_lock:
            self._engine_phase_history = self._engine_phase_history or []
            self._engine_phase_history.append(entry)
            self._engine_phase_history = self._engine_phase_history[-10:]

    def get_engine_phase_history(self) -> list[dict]:
        """Copia de las ultimas fases resueltas, para exportar el diagnostico."""

        with self._engine_phase_lock:
            return [dict(entrada) for entrada in (self._engine_phase_history or [])]

    @property
    def driver_pid(self) -> int | None:
        return self._driver_pid

    @property
    def is_closed(self) -> bool:
        return self._closed

    def browser_still_open(self) -> bool | None:
        """True/False si se sabe; None si no se puede determinar (sin psutil)."""

        return browser_still_attached(self._driver_pid)

    def kill_driver(self) -> bool:
        """Cierre de ultimo recurso, valido desde CUALQUIER hilo.

        Matar el driver arrastra al navegador. Se usa cuando el hilo propietario
        ya murio y Playwright no se puede tocar.

        Si no hay PID que matar, NO se marca la sesion como cerrada ni se borra
        el perfil: hacerlo dejaba un navegador vivo marcado como cerrado, fuera
        del alcance de shutdown_all y con su perfil borrado por debajo.
        """

        if self._driver_pid is None:
            return False
        killed = kill_process_tree(self._driver_pid)
        if not killed:
            return False
        self._closed = True
        if self.cleanup_profile_dir and self.profile_dir:
            with suppress(Exception):
                shutil.rmtree(self.profile_dir, ignore_errors=True)
        return True

    def _close_internal(self, *, force: bool) -> None:
        if self._closed:
            return
        if self.keep_open and not force:
            # La sesion sigue viva a proposito. NO se marca cerrada: hacerlo
            # convertia cualquier shutdown(force=True) posterior en un no-op y
            # dejaba el navegador fuera de todo alcance.
            return
        if not self.is_owned_by_current_thread():
            # Playwright lanzaria "cannot switch to a different thread". La via
            # por PID es la unica que funciona aqui.
            self.kill_driver()
            return
        self._closed = True
        if self.disconnect_only:
            # El Chrome es del operador y se queda; solo se suelta el driver.
            with suppress(Exception):
                self.playwright.stop()
            if driver_process_alive(self._driver_pid):
                kill_process_tree(self._driver_pid)
            return
        with suppress(Exception):
            self.page.close()
        with suppress(Exception):
            self.context.close()
        with suppress(Exception):
            if self.browser is not None:
                self.browser.close()
        with suppress(Exception):
            self.playwright.stop()
        # stop() normalmente se lleva el driver. Solo se remata si sobrevivio y
        # sigue siendo el nuestro: un kill ciego por PID puede alcanzar a otro
        # proceso que lo haya reutilizado.
        if driver_process_alive(self._driver_pid):
            kill_process_tree(self._driver_pid)
        if self.cleanup_profile_dir and self.profile_dir:
            with suppress(Exception):
                shutil.rmtree(self.profile_dir, ignore_errors=True)

    def _browser_executable(self) -> str | None:
        browser_type = getattr(self.browser, "browser_type", None)
        executable_path = getattr(browser_type, "executable_path", None)
        if callable(executable_path):
            with suppress(Exception):
                value = executable_path()
                return str(value) if value else None
        if executable_path:
            return str(executable_path)
        return None


class BrowserManager:
    _BROWSER_CHANNEL = "chrome"
    _DEFAULT_WINDOW_WIDTH = 1440
    _DEFAULT_WINDOW_HEIGHT = 960
    # Suelo: por debajo de esto el sitio pasa a su diseno movil, que es otro
    # HTML y romperia todos los selectores de las automatizaciones.
    _MIN_WINDOW_WIDTH = 900
    _MIN_WINDOW_HEIGHT = 600
    _sessions: list[BrowserSession] = []
    _sessions_lock = threading.Lock()
    _REAPER_INTERVAL_SECONDS = 5.0

    # Cuanto se deja viva una sesion que quedo abierta a proposito despues de
    # que su corrida terminara. El navegador se deja abierto para que el agente
    # vea el resultado; pasado este rato ya lo vio, y lo unico que hace es
    # comerse la RAM. Playwright mantiene vivo el proceso del navegador aunque
    # se cierre la ventana, asi que sin esto no se libera hasta cerrar la app.
    _ABANDONED_SESSION_TTL_SECONDS = 900.0
    _REAPER_JOIN_TIMEOUT_SECONDS = 5.0
    _reaper_thread: threading.Thread | None = None
    _reaper_stop: threading.Event | None = None
    _reaper_lock = threading.Lock()
    _current_run_id: int = 0

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()

    @staticmethod
    def _abort_launch(
        playwright: object,
        *,
        browser: object | None = None,
        context: object | None = None,
        profile_dir: object | None = None,
    ) -> None:
        """Deshace un lanzamiento a medias: nada queda huerfano ni sin registrar."""

        # El PID se captura ANTES de stop(): despues, stop() ya libero el
        # proceso y el PID podria pertenecer a otro programa.
        driver_pid = capture_driver_pid(playwright)
        with suppress(Exception):
            if context is not None:
                context.close()
        with suppress(Exception):
            if browser is not None:
                browser.close()
        with suppress(Exception):
            playwright.stop()
        # Remate solo si stop() no se llevo el driver y sigue siendo el nuestro.
        if driver_process_alive(driver_pid):
            kill_process_tree(driver_pid)
        if profile_dir is not None:
            with suppress(Exception):
                shutil.rmtree(profile_dir, ignore_errors=True)

    def open_clean_session(
        self,
        *,
        keep_open: bool = False,
        operator_owned: bool = False,
        window_size: tuple[int, int] | None = None,
        zoom_percent: int | None = None,
    ) -> BrowserSession:
        run_id = self.current_run_id()
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError(
                "Playwright no esta instalado. Ejecuta 'pip install -r requirements.txt' "
                "y asegúrate de tener Google Chrome instalado."
            ) from exc

        browser_channel = self._BROWSER_CHANNEL
        # Todo lo que puede rechazar la configuracion va ANTES de arrancar el
        # driver: si fallaba despues, quedaba un node.exe huerfano por intento.
        chrome_executable_path = self._get_optional_real_chrome_executable_path()
        browser_launch_args = self._build_browser_launch_args(
            window_size=window_size,
            zoom_percent=zoom_percent,
        )
        self._emit_launch_diagnostics(args=browser_launch_args)
        playwright = sync_playwright().start()
        try:
            launch_kwargs = {
                "headless": False,
                "args": browser_launch_args,
            }
            if chrome_executable_path is not None:
                launch_kwargs["executable_path"] = str(chrome_executable_path)
            else:
                launch_kwargs["channel"] = browser_channel
            browser = playwright.chromium.launch(**launch_kwargs)
        except Exception as exc:
            playwright.stop()
            raise RuntimeError(
                "No se pudo abrir Google Chrome. Verifica que Google Chrome esté instalado "
                "y disponible para Playwright."
            ) from exc
        # new_context/new_page estaban fuera de toda proteccion: si fallaban,
        # el browser ya lanzado y el driver quedaban huerfanos y sin
        # registrar, fuera del alcance de shutdown_all y del vigilante.
        try:
            context = browser.new_context(
                ignore_https_errors=True,
                no_viewport=True,
            )
            page = context.new_page()
        except Exception:
            self._abort_launch(playwright, browser=browser)
            raise

        session = BrowserSession(
            playwright=playwright,
            browser=browser,
            context=context,
            page=page,
            keep_open=keep_open,
            operator_owned=operator_owned,
            run_id=run_id,
        )
        browser_executable_actual = session._browser_executable()
        if browser_executable_actual is None and chrome_executable_path is not None:
            browser_executable_actual = str(chrome_executable_path)
        print(f"Launching browser mode=traditional configured_executable={str(chrome_executable_path) if chrome_executable_path is not None else '--'}")
        print(f"Traditional browser actual={browser_executable_actual or '--'}")
        self._register_session(session)
        return session

    @classmethod
    def shutdown_all(cls) -> None:
        """Cierra todo al salir de la app. No puede fallar en silencio.

        Si el hilo propietario ya murio, Playwright es inalcanzable, asi que el
        cierre se hace matando el driver por PID.
        """

        cls._stop_reaper()
        with cls._sessions_lock:
            sessions = list(cls._sessions)
            cls._sessions = []
        for session in sessions:
            try:
                session.shutdown()
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning(
                    "Fallo el cierre ordenado de una sesion (run_id=%s): %s",
                    session.run_id,
                    exc,
                )
            # Red de seguridad, pero NO un kill ciego: solo si el driver
            # sobrevivio al cierre y sigue siendo el nuestro.
            if driver_process_alive(session.driver_pid):
                kill_process_tree(session.driver_pid)

    # ------------------------------------------------------------------
    # Vigilante: un unico hilo demonio que detecta navegadores que el
    # operador ya cerro y mata su driver, que de otro modo quedaria vivo
    # para siempre. No toca Playwright, asi que es inmune a la afinidad de
    # hilo de la API sync.
    # ------------------------------------------------------------------

    @classmethod
    def _ensure_reaper_started(cls) -> None:
        if psutil is None:
            return  # sin psutil no se puede distinguir abierto de cerrado
        with cls._reaper_lock:
            if cls._reaper_thread is not None and cls._reaper_thread.is_alive():
                return
            cls._reaper_stop = threading.Event()
            cls._reaper_thread = threading.Thread(
                target=cls._reaper_loop,
                name="browser-session-reaper",
                daemon=True,
            )
            cls._reaper_thread.start()

    @classmethod
    def _stop_reaper(cls) -> None:
        with cls._reaper_lock:
            stop_event = cls._reaper_stop
            thread = cls._reaper_thread
            cls._reaper_thread = None
        if stop_event is not None:
            stop_event.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=cls._REAPER_JOIN_TIMEOUT_SECONDS)

    @classmethod
    def _reaper_loop(cls) -> None:
        stop_event = cls._reaper_stop
        while stop_event is not None and not stop_event.wait(cls._REAPER_INTERVAL_SECONDS):
            try:
                cls.reap_orphan_sessions()
            except Exception as exc:  # noqa: BLE001 - el vigilante nunca muere
                _LOGGER.warning("El vigilante de sesiones fallo una ronda: %s", exc)

    @classmethod
    def _cerrar_si_caduco(cls, session: BrowserSession) -> bool:
        """Cierra una sesion cuya corrida acabo hace rato. Devuelve si la cerro.

        Solo mira sesiones cuyo HILO DE CORRIDA ya murio: una automatizacion
        trabajando nunca entra aqui, por larga que sea. No es una heuristica
        que adivine si el agente sigue mirando; es el dato de cuando acabo el
        trabajo.
        """

        if session.operator_owned:
            session._abandoned_since = None
            return False
        if session.run_is_still_running():
            session._abandoned_since = None
            return False
        ahora = time()
        if session._abandoned_since is None:
            session._abandoned_since = ahora
            return False
        if ahora - session._abandoned_since < cls._ABANDONED_SESSION_TTL_SECONDS:
            return False
        if not session.kill_driver():
            return False
        _LOGGER.info(
            "Navegador liberado por inactividad (run_id=%s, pid=%s): su corrida "
            "termino hace mas de %.0f minutos.",
            session.run_id,
            session.driver_pid,
            cls._ABANDONED_SESSION_TTL_SECONDS / 60,
        )
        cls._unregister_session(session)
        return True

    @classmethod
    def close_all_browsers(cls, *, respetar_corridas: bool = False) -> tuple[int, int]:
        """Cierra sesiones AHORA y deja el vigilante en marcha.

        Es lo que hay detras del boton de la app. A diferencia de
        shutdown_all(), que se usa al salir, aqui no se para el vigilante:
        la app sigue funcionando y las proximas corridas necesitan que vigile.

        Con `respetar_corridas` no se tocan los navegadores de corridas vivas.
        Con cuatro paneles independientes, el boton cerraba tambien el Chrome
        de los procesos que estaban trabajando en otros paneles y los mataba a
        todos de golpe. El navegador que el agente abrio a mano SI se cierra:
        su hilo ya termino, que es justo lo que el boton viene a limpiar.

        Devuelve (cerradas, respetadas).
        """

        with cls._sessions_lock:
            sessions = list(cls._sessions)
        cerradas = 0
        respetadas = 0
        for session in sessions:
            if respetar_corridas:
                try:
                    en_marcha = session.run_is_still_running() and not session.operator_owned
                except Exception:  # noqa: BLE001 - ante la duda, no se cierra
                    en_marcha = True
                if en_marcha:
                    respetadas += 1
                    continue
            try:
                if session.kill_driver():
                    cerradas += 1
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("No se pudo cerrar una sesion: %s", exc)
            finally:
                # Si no se pudo cerrar sigue registrada: shutdown_all() y el
                # vigilante todavia pueden alcanzarla.
                if session.is_closed:
                    cls._unregister_session(session)
        _LOGGER.info(
            "Cierre manual de navegadores: %s liberados, %s respetados por estar en uso.",
            cerradas,
            respetadas,
        )
        return cerradas, respetadas

    @classmethod
    def reap_orphan_sessions(cls) -> int:
        """Mata los drivers cuyo navegador ya no existe. Devuelve cuantos.

        Un navegador que el operador sigue teniendo abierto NO se toca, ni
        tampoco una sesion cuyo estado no se pueda determinar.
        """

        with cls._sessions_lock:
            sessions = list(cls._sessions)
        reaped = 0
        for session in sessions:
            if session.is_closed:
                cls._unregister_session(session)
                continue
            if session.disconnect_only:
                continue  # el Chrome del operador no lo gestionamos nosotros
            if cls._cerrar_si_caduco(session):
                reaped += 1
                continue
            still_open = session.browser_still_open()
            if still_open is None or still_open:
                continue
            if session.kill_driver():
                reaped += 1
                _LOGGER.info(
                    "Driver huerfano eliminado (run_id=%s, pid=%s): el navegador ya estaba cerrado.",
                    session.run_id,
                    session.driver_pid,
                )
            cls._unregister_session(session)
        return reaped

    @classmethod
    def get_latest_session(cls) -> BrowserSession | None:
        # TODO(parallelism): this helper is intentionally "latest run" only. Replace with lookup by process_id/run_id
        # before enabling multiple active processes at the same time.
        with cls._sessions_lock:
            current_run_id = cls._current_run_id
            for session in reversed(cls._sessions):
                if session.run_id == current_run_id:
                    return session
            return None

    @classmethod
    def begin_new_run(cls) -> int:
        with cls._sessions_lock:
            cls._current_run_id += 1
            return cls._current_run_id

    @classmethod
    def current_run_id(cls) -> int:
        with cls._sessions_lock:
            return cls._current_run_id

    def _get_configured_chrome_executable_path(self) -> Path:
        executable_path = getattr(self._settings, "chrome_executable_path", None)
        if executable_path is None:
            raise RuntimeError(
                "AUTO_HE_LLEGADO_CHROME_EXECUTABLE_PATH no esta configurado."
            )
        resolved = executable_path.expanduser().resolve()
        if not resolved.exists():
            raise RuntimeError(
                "AUTO_HE_LLEGADO_CHROME_EXECUTABLE_PATH does not exist: "
                f"{resolved}"
            )
        if not self._is_real_google_chrome_executable(str(resolved)):
            raise RuntimeError(
                "AUTO_HE_LLEGADO_CHROME_EXECUTABLE_PATH debe ser Google Chrome real, no el Chromium de Playwright: "
                f"{resolved}"
            )
        return resolved

    def _get_optional_real_chrome_executable_path(self) -> Path | None:
        executable_path = getattr(self._settings, "chrome_executable_path", None)
        if executable_path in (None, ""):
            return None
        return self._get_configured_chrome_executable_path()

    @staticmethod
    def _is_playwright_bundled_chromium(executable_path: str | None) -> bool:
        normalized = str(executable_path or "").replace("/", "\\").lower()
        return "ms-playwright" in normalized or "chromium" in normalized

    @classmethod
    def _is_real_google_chrome_executable(cls, executable_path: str | None) -> bool:
        if not executable_path:
            return False
        candidate = Path(executable_path).expanduser()
        if not candidate.exists():
            return False
        normalized = str(candidate).replace("/", "\\").lower()
        if cls._is_playwright_bundled_chromium(normalized):
            return False
        executable_name = candidate.name.lower()
        if executable_name == "chrome.exe":
            return True
        if executable_name == "google chrome":
            return "google chrome.app" in str(candidate).lower()
        return False

    @classmethod
    def _build_browser_launch_args(
        cls,
        extra_args: list[str] | None = None,
        *,
        window_size: tuple[int, int] | None = None,
        zoom_percent: int | None = None,
    ) -> list[str]:
        ancho, alto = window_size or (cls._DEFAULT_WINDOW_WIDTH, cls._DEFAULT_WINDOW_HEIGHT)
        args = [
            f"--window-size={max(int(ancho), cls._MIN_WINDOW_WIDTH)},"
            f"{max(int(alto), cls._MIN_WINDOW_HEIGHT)}",
            "--window-position=40,40",
        ]
        escala = cls._escala_de_zoom(zoom_percent)
        if escala is not None:
            # Es el zoom del navegador: al 63% cabe mas pagina en la misma
            # ventana, que es justo lo que permite achicarla sin perder de
            # vista los botones. Playwright sigue trabajando en pixeles CSS,
            # asi que los clicks no se descolocan.
            args.append(f"--force-device-scale-factor={escala}")
        if extra_args:
            args.extend(extra_args)
        return args

    @classmethod
    def _escala_de_zoom(cls, zoom_percent: int | None) -> float | None:
        """Convierte un zoom en porcentaje al factor de escala, o None.

        Fuera de 25-200 no se aplica nada: un valor absurdo en la
        configuracion no puede dejar al agente con un navegador inusable.
        """

        if zoom_percent is None:
            return None
        try:
            porcentaje = int(zoom_percent)
        except (TypeError, ValueError):
            return None
        if porcentaje == 100 or not (25 <= porcentaje <= 200):
            return None
        return round(porcentaje / 100, 4)

    @staticmethod
    def _emit_launch_diagnostics(*, args: list[str]) -> None:
        print("Launching Chrome")
        print(f"args={args}")

    @classmethod
    def _register_session(cls, session: BrowserSession) -> None:
        original_close = session.close
        original_shutdown = session.shutdown

        def close_and_unregister() -> None:
            try:
                original_close()
            finally:
                # Solo se desregistra si realmente se cerro. Antes se hacia en
                # el finally pasara lo que pasara, asi que una sesion con
                # keep_open=True salia de la lista sin haberse cerrado y
                # shutdown_all() ya no podia alcanzarla nunca.
                if session.is_closed:
                    cls._unregister_session(session)

        def shutdown_and_unregister() -> None:
            try:
                original_shutdown()
            finally:
                if session.is_closed:
                    cls._unregister_session(session)

        session.close = close_and_unregister
        session.shutdown = shutdown_and_unregister
        with cls._sessions_lock:
            cls._sessions.append(session)
        cls._ensure_reaper_started()

    @classmethod
    def _unregister_session(cls, session: BrowserSession) -> None:
        with cls._sessions_lock:
            cls._sessions = [item for item in cls._sessions if item is not session]
