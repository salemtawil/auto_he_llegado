from automation.browser_manager import BrowserManager, BrowserSession
from config.settings import Settings
from pathlib import Path
from types import SimpleNamespace


class StubPage:
    def __init__(self, value=None, *, frames=None, main_frame=None) -> None:
        self._value = value
        self.frames = frames or []
        self.main_frame = main_frame

    def evaluate(self, expression, *args):
        if callable(self._value):
            return self._value(expression, *args)
        return self._value


class StubFrame:
    def __init__(self, value=None, *, url=None, name=None, parent_frame=None, is_detached=False) -> None:
        self._value = value
        self.url = url
        self.name = name
        self.parent_frame = parent_frame
        self._is_detached = is_detached

    def evaluate(self, expression, *args):
        if callable(self._value):
            return self._value(expression, *args)
        return self._value

    def is_detached(self):
        return self._is_detached


def build_settings(
    tmp_path,
    *,
    chrome_executable_path=None,
) -> Settings:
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
        chrome_executable_path=chrome_executable_path,
    )


def test_browser_manager_requires_valid_chrome_executable_path(tmp_path) -> None:
    manager = BrowserManager(
        settings=build_settings(
            tmp_path,
            chrome_executable_path=tmp_path / "missing-chrome.exe",
        )
    )

    try:
        manager._get_configured_chrome_executable_path()  # noqa: SLF001
    except RuntimeError as exc:
        assert "AUTO_HE_LLEGADO_CHROME_EXECUTABLE_PATH does not exist" in str(exc)
    else:
        raise AssertionError("Expected invalid chrome executable path to raise.")


def test_browser_manager_optional_real_chrome_executable_path_uses_configured_value(tmp_path) -> None:
    executable_path = tmp_path / "Program Files" / "Google" / "Chrome" / "Application" / "chrome.exe"
    executable_path.parent.mkdir(parents=True)
    executable_path.write_text("", encoding="utf-8")
    manager = BrowserManager(
        settings=build_settings(
            tmp_path,
            chrome_executable_path=executable_path,
        )
    )

    resolved = manager._get_optional_real_chrome_executable_path()  # noqa: SLF001

    assert resolved == executable_path.resolve()


def test_browser_manager_optional_real_chrome_executable_path_returns_none_when_unset(tmp_path) -> None:
    manager = BrowserManager(settings=build_settings(tmp_path))

    assert manager._get_optional_real_chrome_executable_path() is None  # noqa: SLF001


def test_browser_manager_optional_real_chrome_executable_path_returns_none_when_setting_missing(tmp_path) -> None:
    legacy_settings = SimpleNamespace(
        project_root=tmp_path,
        local_data_dir=tmp_path / "local_data",
    )
    manager = BrowserManager(settings=legacy_settings)

    assert manager._get_optional_real_chrome_executable_path() is None  # noqa: SLF001


def test_browser_manager_optional_real_chrome_executable_path_returns_none_when_empty(tmp_path) -> None:
    legacy_settings = SimpleNamespace(
        project_root=tmp_path,
        local_data_dir=tmp_path / "local_data",
        chrome_executable_path="",
    )
    manager = BrowserManager(settings=legacy_settings)

    assert manager._get_optional_real_chrome_executable_path() is None  # noqa: SLF001


def test_browser_manager_rejects_playwright_bundled_chromium_executable(tmp_path) -> None:
    executable_path = tmp_path / "ms-playwright" / "chromium-1208" / "chrome-win64" / "chrome.exe"
    executable_path.parent.mkdir(parents=True)
    executable_path.write_text("", encoding="utf-8")
    manager = BrowserManager(
        settings=build_settings(
            tmp_path,
            chrome_executable_path=executable_path,
        )
    )

    try:
        manager._get_configured_chrome_executable_path()  # noqa: SLF001
    except RuntimeError as exc:
        assert "debe ser Google Chrome real" in str(exc)
    else:
        raise AssertionError("Expected Playwright chromium executable to raise.")


def test_is_real_google_chrome_executable_accepts_real_chrome_name(tmp_path) -> None:
    executable_path = tmp_path / "Program Files" / "Google" / "Chrome" / "Application" / "chrome.exe"
    executable_path.parent.mkdir(parents=True)
    executable_path.write_text("", encoding="utf-8")

    assert BrowserManager._is_real_google_chrome_executable(str(executable_path)) is True  # noqa: SLF001


def test_is_real_google_chrome_executable_rejects_playwright_chromium(tmp_path) -> None:
    executable_path = tmp_path / "ms-playwright" / "chromium-1208" / "chrome-win64" / "chrome.exe"
    executable_path.parent.mkdir(parents=True)
    executable_path.write_text("", encoding="utf-8")

    assert BrowserManager._is_real_google_chrome_executable(str(executable_path)) is False  # noqa: SLF001


def test_is_real_google_chrome_executable_rejects_missing_path(tmp_path) -> None:
    executable_path = tmp_path / "missing" / "chrome.exe"

    assert BrowserManager._is_real_google_chrome_executable(str(executable_path)) is False  # noqa: SLF001


def test_begin_new_run_hides_previous_session_from_latest_session() -> None:
    manager = BrowserManager()
    BrowserManager.begin_new_run()
    old_session = BrowserSession(
        playwright=object(),
        browser=object(),
        context=object(),
        page=StubPage(),
        run_id=BrowserManager.current_run_id(),
    )
    BrowserManager._register_session(old_session)  # noqa: SLF001

    BrowserManager.begin_new_run()

    assert BrowserManager.get_latest_session() is None

    old_session.shutdown()


def test_browser_session_shutdown_keeps_persistent_profile_dir(tmp_path) -> None:
    profile_dir = tmp_path / "chrome-profile"
    profile_dir.mkdir()
    session = BrowserSession(
        playwright=object(),
        browser=object(),
        context=object(),
        page=StubPage(),
        profile_dir=str(profile_dir),
        cleanup_profile_dir=False,
    )

    session.shutdown()

    assert profile_dir.exists() is True


def test_browser_session_shutdown_removes_managed_temp_profile_dir(tmp_path) -> None:
    profile_dir = tmp_path / "temp-profile"
    profile_dir.mkdir()
    session = BrowserSession(
        playwright=object(),
        browser=object(),
        context=object(),
        page=StubPage(),
        profile_dir=str(profile_dir),
        cleanup_profile_dir=True,
    )

    session.shutdown()

    assert profile_dir.exists() is False


def test_browser_session_shutdown_disconnect_only_skips_browser_close() -> None:
    events: list[str] = []

    class Recorder:
        def __init__(self, name: str) -> None:
            self._name = name

        def close(self) -> None:
            events.append(f"{self._name}.close")

        def stop(self) -> None:
            events.append(f"{self._name}.stop")

    session = BrowserSession(
        playwright=Recorder("playwright"),
        browser=Recorder("browser"),
        context=Recorder("context"),
        page=Recorder("page"),
        disconnect_only=True,
    )

    session.shutdown()

    assert events == ["playwright.stop"]
