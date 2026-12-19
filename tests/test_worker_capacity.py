"""Admission only controls new work. All tests are local and use synthetic IDs."""
import asyncio
from io import BytesIO
from types import SimpleNamespace
from threading import Event, Thread
from unittest.mock import MagicMock, Mock
from urllib import error

import pytest

from agent.automation_plugins import direct_invocation as direct
from agent.tms_runtime import browser_capacity
from agent.tms_runtime.scripts import browser_manager, ronghui_tms_tracking
from console import ocr_providers as ocr
from console import task_queue
from shared import read_performance as metrics
from shared import worker_capacity as capacity


def test_capacity_has_no_startup_side_effect_or_persistent_failure(tmp_path, monkeypatch):
    info = tmp_path / "memory"
    monkeypatch.setattr(capacity, "_MEMINFO", info)
    monkeypatch.setattr(capacity, "_last_sample", (0, None))
    assert capacity.available_mib() is None
    info.write_text("MemAvailable: 1048576 kB\n")
    assert capacity.available_mib() is None
    monkeypatch.setattr(capacity, "_last_sample", (0, None))
    assert capacity.available_mib() == 1024
    assert [capacity.parallel_limit(6, x) for x in (None, 1024, 1023, 350, 349)] == [6, 6, 2, 2, 1]
    assert capacity.parallel_limit(1, 512) == 1


def test_ocr_pressure_queues_and_drains_once_even_after_handler_failure(monkeypatch):
    monkeypatch.setattr(task_queue, "available_mib", lambda: 300)
    running, release = Event(), Event()
    events, handled = [], []
    monkeypatch.setattr(metrics, "emit", events.append)

    def handle(item):
        handled.append(item)
        if item == 4:
            running.set()
            release.wait(5)
        if item == 2:
            raise ValueError("simulated rejection")

    queue = task_queue.DocumentTaskQueue(4, handle)
    for item in (4, 2, 3, 1, 5):
        assert queue.enqueue(item)
    queue.start()
    try:
        assert running.wait(2)
        assert not queue.enqueue(4) and not queue.enqueue(3)
        snap = queue.snapshot()
        assert snap.processing_ids == (4,) and snap.queued_count == 4
        assert snap.oldest_wait_seconds > 0 and snap.parallel_limit == 1
        stopper = Thread(target=queue.stop)
        stopper.start()
    finally:
        release.set()
    stopper.join(5)
    assert not stopper.is_alive() and not queue.enqueue(6)
    assert handled == [4, 2, 3, 1, 5]
    assert len(events) == 5 and all(e["ocr_running"] == 1 for e in events)
    assert queue.snapshot().queued_count == queue.snapshot().processing_count == 0


def test_existing_jobs_finish_when_memory_drops(monkeypatch):
    memory = [1100]
    monkeypatch.setattr(task_queue, "available_mib", lambda: memory[0])
    started, release = [Event() for _ in range(4)], Event()

    def handle(item):
        started[item].set()
        release.wait(5)

    queue = task_queue.DocumentTaskQueue(3, handle)
    queue.start()
    try:
        for i in range(3):
            assert queue.enqueue(i)
        assert all(event.wait(2) for event in started[:3])
        memory[0] = 100
        assert queue.enqueue(3)
        assert queue.snapshot().processing_count == 3 and not started[3].is_set()
    finally:
        release.set()
        queue.stop()
    assert started[3].is_set()


@pytest.mark.parametrize("code, attempts", [(400, 1), (401, 1), (408, 3), (429, 3), (502, 3), (501, 1)])
def test_ocr_retries_only_transient_status(monkeypatch, code, attempts):
    errors = [error.HTTPError("https://ocr.test", code, "", {}, BytesIO(b"busy")) for _ in range(attempts)]
    request = Mock(side_effect=errors)
    sleep = Mock()
    monkeypatch.setattr(ocr.urllib.request, "urlopen", request)
    monkeypatch.setattr(ocr.time, "sleep", sleep)
    assert ocr._post_json("https://ocr.test", {}, {}, 7)["error"] == f"HTTP {code}"
    assert all(e.fp.closed for e in errors)
    assert request.call_count == attempts and sleep.call_count == attempts - 1
    assert all(call.kwargs["timeout"] == 7 for call in request.call_args_list)


def test_ocr_retries_temporary_connection_failure_and_not_configuration(monkeypatch):
    sleep = Mock()
    monkeypatch.setattr(ocr.time, "sleep", sleep)
    request = Mock(side_effect=[error.URLError(ConnectionRefusedError()), BytesIO(b'{"ok":true}'),
                                error.URLError("certificate verification failed"), BytesIO(b"not-json"), BytesIO(b"[]")])
    monkeypatch.setattr(ocr.urllib.request, "urlopen", request)
    assert ocr._post_json("https://ocr.test", {}, {}, 5) == {"ok": True}
    assert ocr._post_json("https://ocr.test", {}, {}, 5)["error"] == "URL_ERROR"
    assert ocr._post_json("https://ocr.test", {}, {}, 5)["error"] == "INVALID_JSON"
    assert ocr._post_json("https://ocr.test", {}, {}, 5)["error"] == "INVALID_JSON"
    assert request.call_count == 5 and sleep.call_count == 1


@pytest.mark.parametrize("fault", [TimeoutError(), ConnectionResetError(), ocr.http.client.IncompleteRead(b"partial")])
def test_ocr_unknown_delivery_never_reposts(monkeypatch, fault):
    response = MagicMock()
    response.read.side_effect = fault
    request = Mock(side_effect=[response, fault])
    monkeypatch.setattr(ocr.urllib.request, "urlopen", request)
    monkeypatch.setattr(ocr.time, "sleep", lambda _: pytest.fail("ambiguous request retried"))
    assert ocr._post_json("https://ocr.test", {}, {}, 5)["error"] == "INCOMPLETE_RESPONSE"
    response.__exit__.assert_called_once()
    assert ocr._post_json("https://ocr.test", {}, {}, 5)["error"] == "URL_ERROR"
    assert request.call_count == 2


def test_browser_permit_returns_on_start_failure_and_contention(monkeypatch):
    monkeypatch.setattr(browser_capacity, "available_mib", lambda: 900)
    with browser_capacity.browser_slot():
        with pytest.raises(browser_capacity.BrowserBusy), browser_capacity.browser_slot(timeout=0):
            pytest.fail("must not start a second browser")
    import playwright.sync_api
    runner = MagicMock()
    monkeypatch.setattr(playwright.sync_api, "sync_playwright", lambda: runner)
    process = runner.start.return_value
    browser = process.chromium.launch.return_value
    context = browser.new_context.return_value
    context.new_page.side_effect = RuntimeError("no page")
    with pytest.raises(RuntimeError, match="no page"), browser_capacity.browser_slot(timeout=0):
        browser_manager.launch_browser(use_tms_storage_state=False)
    for closer in (context.close, browser.close, process.stop):
        closer.assert_called_once()
    assert browser_capacity._active == 0


def test_tracking_menu_failure_releases_owned_http_session(monkeypatch):
    session = Mock()
    monkeypatch.setattr(ronghui_tms_tracking.TMSAuth, "login_and_get_session", lambda self: session)
    monkeypatch.setattr(ronghui_tms_tracking, "_resolve_widget_menu_url", Mock(side_effect=RuntimeError("menu")))
    with pytest.raises(RuntimeError, match="menu"):
        ronghui_tms_tracking._collect_page_tracking_rows(
            "sample", session_profile="sample", headless=True, slow_mo_ms=0, timeout_ms=1)
    session.close.assert_called_once()
    assert browser_capacity._active == 0


def test_bulk_memory_wait_is_bounded_cancellable_and_does_not_block_other_reads(monkeypatch):
    async def exercise():
        service = direct.DirectPluginInvocationService(
            None, SimpleNamespace(), None, resource_wait_seconds=0.04, release_hold_provider=lambda: False)
        common = {"keys": (), "account_ids": set(), "bulk": True, "admitted": False}
        service._active = {"one": dict(common, admitted=True), "two": dict(common),
                           "read": dict(common, bulk=False)}
        monkeypatch.setattr(direct, "available_mib", lambda: 340)
        await service._wait_for_admission("read")
        with pytest.raises(direct.OrchestrationError) as err:
            await service._wait_for_admission("two")
        assert err.value.code == "EXECUTION_RESOURCE_BUSY"
        assert not service._active["two"]["admitted"] and service._active["one"]["admitted"]
        service._active["two"]["cancel_requested"] = True
        with pytest.raises(asyncio.CancelledError):
            await service._wait_for_admission("two")
        service._active["two"]["cancel_requested"] = False
        monkeypatch.setattr(direct, "available_mib", lambda: 800)
        await service._wait_for_admission("two")
        assert service._active["two"]["admitted"]

    asyncio.run(exercise())


def test_only_numeric_diagnostics_and_fixed_counter_names(monkeypatch):
    from collections import Counter

    monkeypatch.setattr(metrics, "_started", True)
    monkeypatch.setattr(metrics, "_counters", Counter())
    metrics.count("not_a_metric")
    metrics.count("pool_new", 3)
    assert metrics._take_counters() == {"pool_new": 3}
    assert not metrics._take_counters()
    events = []
    monkeypatch.setattr(metrics, "emit", events.append)
    timer = metrics.PhaseTimer("other")
    timer.next("execute")
    timer.finish()
    event, = events
    assert event.pop("direct_group") == "other"
    assert set(event) == {"wait_ms", "execute_ms"} and all(v >= 0 for v in event.values())
