"""Diagnostics must never drive Playwright from the Tk thread.

Playwright's sync API is bound to the thread that started the driver. Sessions
are created on the run worker, so the UI may only read what the run already
recorded. Since the browser extension was removed, the export reads the phase
history the session keeps in memory, which needs no Playwright call at all.
"""

from __future__ import annotations

import threading

from automation.browser_manager import BrowserSession


def test_session_records_its_owning_thread() -> None:
    session = BrowserSession(playwright=None, browser=None, context=None, page=None)
    assert session.is_owned_by_current_thread() is True

    result: list[bool] = []
    worker = threading.Thread(target=lambda: result.append(session.is_owned_by_current_thread()))
    worker.start()
    worker.join(timeout=5)
    assert result == [False]


def test_phase_history_can_be_read_from_another_thread() -> None:
    session = BrowserSession(playwright=None, browser=None, context=None, page=None)
    session.record_engine_phase_usage(phase="block_read_ready", source="polling tradicional", note="x")

    result: list[list[dict]] = []
    worker = threading.Thread(target=lambda: result.append(session.get_engine_phase_history()))
    worker.start()
    worker.join(timeout=5)

    assert [entry["phase"] for entry in result[0]] == ["block_read_ready"]
    # A copy: the caller cannot alter what the run recorded.
    result[0][0]["phase"] = "otra"
    assert session.get_engine_phase_history()[0]["phase"] == "block_read_ready"
