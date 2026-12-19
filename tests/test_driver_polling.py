"""Offline polling. No MySQL, TMS, printer or device."""
import asyncio
from collections import Counter
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent import driver_worker
from shared.connection_pool import PooledConnectionFactory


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
