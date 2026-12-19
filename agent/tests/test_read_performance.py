"""Isolated diagnostics and deadlines. No external platforms or databases."""

import asyncio
import json
from datetime import date, timedelta

from starlette.responses import JSONResponse

from agent.read_performance import ReadMiddleware
from shared import read_performance as metrics


def test_read_deadline_and_trace_id_never_expose_request_fields(monkeypatch):
    sent = []
    events = []
    monkeypatch.setattr(metrics, "emit", events.append)
    monkeypatch.setitem(metrics.BUDGETS, "summary", (0.01, 0.02))

    async def handle(scope, receive, send):
        await asyncio.sleep(0.04)
        await JSONResponse({"sample": "not-for-log"})(scope, receive, send)

    async def capture(message):
        sent.append(message)

    scope = {"type": "http", "method": "GET", "path": "/internal/v1/admin/monitoring/snapshot",
             "headers": [(b"x-request-id", b"a" * 32)], "query_string": b"filter=not-for-log"}
    app = ReadMiddleware(handle)
    asyncio.run(app(scope, None, capture))
    assert sent[0]["status"] == 504
    assert dict(sent[0]["headers"])[b"x-request-id"] == b"a" * 32
    assert json.loads(sent[1]["body"])["error"]["code"] == "agent_timeout"
    assert events[0]["route"] == "summary"
    assert events[0]["status"] == 504
    assert "not-for-log" not in str(events)
    assert metrics.request_id() is None
    # A business command on the same path is never timed out or attempted twice.
    sent.clear()
    asyncio.run(app({**scope, "method": "POST"}, None, capture))
    assert len(sent) == 2 and sent[0]["status"] == 200 and len(events) == 1


def test_metrics_only_store_closed_routes_and_rotate_days(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(metrics, "emit", events.append)
    route = metrics.route_name("/internal/v1/automation-invocations/private-id?filter=not-for-log")
    assert route == "output"
    with metrics.trace(route, "not-for-log") as record:
        assert len(metrics.request_id()) == 32
        metrics.mark_dispatch()
        metrics.worker_started()
        with metrics.stage("db_ms"):
            record["status"] = 200
    assert not metrics.request_id()
    for days in (13, 14):
        (tmp_path / f"reads-{date.today() - timedelta(days=days)}.jsonl").touch()
    metrics._write(tmp_path, events[0])
    assert len(list(tmp_path.glob("*.jsonl"))) == 2
    current = tmp_path / f"reads-{date.today()}.jsonl"
    text = current.read_text()
    assert "not-for-log" not in text and "private-id" not in text
    assert {"queue_ms", "db_ms", "ms", "status", "id"} <= json.loads(text).keys()
    monkeypatch.setattr(metrics, "MAX_DAY_BYTES", 1)
    metrics._write(tmp_path, events[0])
    assert current.read_text() == text


def test_slow_worker_cleanup_does_not_delay_504_or_write_another_response(monkeypatch):
    monkeypatch.setitem(metrics.BUDGETS, "items", (0.02, 0.1))

    async def exercise():
        sent = []
        drained = asyncio.Event()
        release = asyncio.Event()

        async def slow(scope, receive, send):
            try:
                await asyncio.sleep(2)
            except asyncio.CancelledError:
                await release.wait()
                await JSONResponse({"ok": True})(scope, receive, send)
                drained.set()

        async def capture(message):
            sent.append(message)

        scope = {"type": "http", "method": "GET", "path": "/internal/v1/admin/monitoring/items", "headers": []}
        app = ReadMiddleware(slow)
        try:
            await asyncio.wait_for(app(scope, None, capture), timeout=0.5)
            assert sent[0]["status"] == 504
        finally:
            release.set()
        await asyncio.wait_for(drained.wait(), timeout=0.5)
        assert len(sent) == 2

    asyncio.run(exercise())


def test_account_preparation_does_not_block_health_or_start_work_twice(monkeypatch):
    import threading

    from agent.tms_runtime import dispatch

    entered, release = threading.Event(), threading.Event()
    calls = []

    def resolve(params, **kwargs):
        entered.set()
        assert release.wait(3)
        return params

    def run(params):
        calls.append(params)
        return {"ok": True}

    monkeypatch.setattr(dispatch, "resolve_account_params", resolve)
    monkeypatch.setattr(dispatch, "_load_callable", lambda target: run)

    async def exercise():
        request = dispatch.TaskRequest(params={"provider": "ronghui"})
        query = asyncio.create_task(dispatch.execute_target("tracking_query", request))
        sent = []

        async def health(scope, receive, send):
            await JSONResponse({"ok": True})(scope, receive, send)

        async def capture(message):
            sent.append(message)

        try:
            assert await asyncio.to_thread(entered.wait, 2)
            scope = {"type": "http", "method": "GET", "path": "/health", "headers": []}
            await asyncio.wait_for(ReadMiddleware(health)(scope, None, capture), timeout=1)
            assert sent[0]["status"] == 200 and not query.done() and not calls
        finally:
            release.set()
        assert (await query)[0] == 200
        assert calls == [request.params]

    asyncio.run(exercise())


def test_child_rss_is_a_subset_and_missing_permission_is_not_zero(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from agent import read_performance as reader

    process = Mock()
    child, browser = Mock(), Mock()
    child.memory_info.return_value = SimpleNamespace(rss=13 * 1024)
    child.name.return_value = "worker"
    browser.memory_info.return_value = SimpleNamespace(rss=23 * 1024)
    browser.name.return_value = "chrome-headless-shell"
    process.children.return_value = [child, browser]
    monkeypatch.setattr(reader.psutil, "Process", lambda: process)
    monkeypatch.setattr(reader, "available_mib", lambda: 700)
    data = reader._memory()
    assert data["children_rss_kib"] == 36 and data["browser_rss_kib"] == 23
    assert data["available_kib"] == 700 * 1024
    browser.memory_info.side_effect = reader.psutil.AccessDenied()
    data = reader._memory()
    assert "browser_rss_kib" not in data and "children_rss_kib" not in data
