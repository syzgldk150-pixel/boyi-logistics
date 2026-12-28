"""Offline polling. No MySQL, TMS, printer or device."""
import asyncio
import json
from collections import Counter
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent import driver_worker
from shared.connection_pool import PooledConnectionFactory


@pytest.mark.parametrize("bound", [False, True])
def test_collection_details_are_bounded_without_a_driver_and_independent_of_problem_sync(monkeypatch, bound):
    cur = Mock()
    cur.fetchone.return_value = {"active": 1} if bound else None
    jobs = [
        dict(tracking_number=f"DEMO{i}", revision=1, detail_due=i != 0, sign_due=True)
        for i in range(5)
    ]
    monkeypatch.setattr(driver_worker, "rows", lambda cur, *, for_refresh: jobs)
    prior = dict(pay="22", signed=False, sign_attempt_at=123, sign_error=True)
    task = dict(revision=1, proof_id=None, details=json.dumps(prior))
    monkeypatch.setattr(driver_worker, "lock_task", lambda cur, no: task)
    sessions = [Mock() for _ in range(3)]
    monkeypatch.setattr(driver_worker.tms, "session", Mock(side_effect=[(s, None) for s in sessions]))
    lookup = Mock(side_effect=[dict(signed=False, pay="8", collect="3"), TimeoutError(), dict(signed=False, pay="0")])
    monkeypatch.setattr(driver_worker.tms, "query", lookup)
    signs, problems = Mock(), Mock()
    monkeypatch.setattr(driver_worker, "_sync_signs", signs)
    monkeypatch.setattr(driver_worker, "_sync_problems", problems)

    driver_worker.enrich(lambda: nullcontext(cur))
    assert [call.args[1] for call in lookup.call_args_list] == ["DEMO1", "DEMO2", "DEMO3"]
    for session in sessions:
        session.close.assert_called_once()
    saved = {call.args[1][1]: json.loads(call.args[1][0]) for call in cur.execute.call_args_list[1:]}
    assert (saved["DEMO1"]["pay"], saved["DEMO1"]["collect"]) == ("8", "3")
    assert "pay" not in saved["DEMO2"] and saved["DEMO2"]["error"]
    assert saved["DEMO2"]["sign_attempt_at"] == 123 and saved["DEMO2"]["sign_error"]
    assert [j["tracking_number"] for j in signs.call_args.args[1] if j["sign_due"]] == ["DEMO0", "DEMO2", "DEMO4"]
    assert problems.call_count == int(bound)


def test_idle_hour_reuses_pool_without_skipping_checks(monkeypatch):
    now = 0
    counts = Counter()
    tasks = {}
    held = False

    class Connection:
        server_status = 0
        open = True

        def __init__(self):
            counts["made"] += 1

        def begin(self):
            assert self.open and not self.server_status
            self.server_status = 1
            counts["begin"] += 1

        def commit(self):
            assert self.server_status
            self.server_status = 0
            counts["commit"] += 1

        def close(self):
            assert not self.server_status
            self.open = False
            counts["closed"] += 1

        def cursor(self, *_):
            return nullcontext(self)

        def execute(self, sql):
            assert self.server_status
            if sql.startswith("UPDATE"):
                assert "unknown" in sql and "INTERVAL 5 MINUTE" in sql
                counts["timeout"] += 1
            else:
                assert "FOR UPDATE SKIP LOCKED" in sql
                counts["lock"] += 1

        def fetchone(self):
            return None

        def ping(self, *, reconnect):
            assert self.open and not self.server_status and not reconnect
            counts["ping"] += 1

    def register(callback, _, *, id, args, seconds, **options):
        assert options["max_instances"] == 1 and options["coalesce"] is True
        tasks[id] = (callback, seconds, args)

    def measure(name, amount=1):
        if name.startswith("driver_"):
            counts[name] += amount

    monkeypatch.setattr(driver_worker.read_performance, "count", measure)
    direct_factory = Mock(side_effect=AssertionError("driver poll borrowed an unpooled connection"))
    pool = PooledConnectionFactory(Connection, clock=lambda: now)
    driver_worker.install(
        SimpleNamespace(add_job=register), direct_factory, None, None, None, lambda: held, poll_factory=pool,
    )

    async def run():
        nonlocal now, held
        held = True
        for key in ("driver.print", "driver.sign"):
            callback, _, args = tasks[key]
            await callback(*args)
        assert not counts
        held = False
        for now in range(1, 3601):
            for key in ("driver.print", "driver.sign"):
                callback, seconds, args = tasks[key]
                if now % seconds == 0:
                    await callback(*args)

    try:
        asyncio.run(run())
        assert counts["driver_print_empty"] == 1200 and counts["driver_sign_empty"] == 450
        assert counts["driver_print_claimed"] == counts["driver_sign_claimed"] == 0
        assert counts["begin"] == counts["commit"] == counts["timeout"] == counts["lock"] == 1650
        assert 0 < counts["made"] <= 20 and counts["ping"] > 0
        assert pool.idle_count() == 1
        direct_factory.assert_not_called()
    finally:
        pool.close()
    assert counts["closed"] == counts["made"]


@pytest.mark.parametrize("kind", ["print", "sign"])
def test_claim_counted_once_and_failure_is_never_replayed(monkeypatch, kind):
    job = {"id": 1, "driver_id": 1, "tracking_number": "synthetic", "state": "waiting"}
    reserve, finish, count = Mock(return_value=job), Mock(), Mock()
    monkeypatch.setattr(driver_worker, "reserve", reserve)
    monkeypatch.setattr(driver_worker, "finish", finish)
    monkeypatch.setattr(driver_worker.read_performance, "count", count)
    invocations = SimpleNamespace(call_business=AsyncMock(side_effect=OSError("synthetic failure")))
    assert asyncio.run(driver_worker.run_once(None, invocations, kind))
    count.assert_called_once_with(f"driver_{kind}_claimed")
    invocations.call_business.assert_awaited_once()
    finish.assert_called_once()
    assert finish.call_args.args[-1]["state"] == "unknown"


def test_failed_reservation_is_not_a_claim(monkeypatch):
    count = Mock()
    monkeypatch.setattr(driver_worker.read_performance, "count", count)
    monkeypatch.setattr(driver_worker, "reserve", Mock(side_effect=OSError("synthetic commit failure")))
    with pytest.raises(OSError):
        asyncio.run(driver_worker.run_once(None, None, "print"))
    count.assert_not_called()


def test_wake_uses_existing_scheduler_and_respects_release_hold(monkeypatch):
    import main
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    from agent import scheduler as runtime

    async def run():
        scheduler = AsyncIOScheduler()
        started = asyncio.Event()

        async def observe():
            started.set()

        job = scheduler.add_job(observe, "interval", seconds=60, id="driver.print", max_instances=1)
        assert not driver_worker.wake_print(scheduler, False)
        scheduler.start(paused=True)
        try:
            assert not driver_worker.wake_print(scheduler, False)
            scheduler.resume()
            assert not driver_worker.wake_print(scheduler, True)
            job.pause()
            assert not driver_worker.wake_print(scheduler, False)
            job.resume()
            monkeypatch.setattr(runtime, "get_scheduler", lambda: scheduler)
            monkeypatch.setattr(main, "scheduler_release_hold_requested", lambda: False)
            assert (await main.driver_print_ready())["data"] == {"notified": True}
            await asyncio.wait_for(started.wait(), timeout=1)
            assert scheduler.get_jobs() == [job]
        finally:
            scheduler.shutdown()

    asyncio.run(run())


@pytest.mark.parametrize("case", ["success", "timeout", "rollback", "list"])
def test_notify_after_commit_without_sending_phone_input(monkeypatch, case):
    from contextlib import contextmanager
    from console.services import driver_delivery as desk

    events = []

    @contextmanager
    def connect():
        yield SimpleNamespace(cursor=lambda: nullcontext(Mock()))
        if case == "rollback":
            raise OSError()
        events.append("commit")

    def notify(method, path, **kwargs):
        events.append((method, path, kwargs))
        if case == "timeout":
            raise TimeoutError()

    app = Mock()
    app.repository.connect = connect
    app._agent_request = notify
    request = SimpleNamespace(command="POST", headers={"Content-Type": "application/json", "Content-Length": "2"})
    monkeypatch.setattr(desk, "mobile", Mock(return_value={"rows": []}))
    desk.handle(app, request, desk.PUBLIC + ("list" if case == "list" else "print"), public=True)
    if case == "rollback":
        assert not events and app._send_json.call_args.args[1] == 503
    else:
        assert app._send_json.call_args.args[1:] == (200, {"rows": []})
        expected = ("POST", "/internal/v1/driver/print-ready", {"payload": {}, "timeout": 0.4})
        assert events == (["commit"] if case == "list" else ["commit", expected])
