"""Direct admission and pre-start cancellation must leave no phantom workers."""
import asyncio
import threading
from types import SimpleNamespace

import pytest

from agent.automation_plugins.direct_invocation import DirectPluginInvocationService
from agent.orchestration.models import OrchestrationError
from shared.plugin_invocation_repository import TERMINAL_INVOCATION_STATUSES


class Records:
    def __init__(self):
        self.rows = {}

    def by_request(self, key):
        return next((dict(row) for row in self.rows.values() if row["request_key_sha256"] == key), None)

    def create(self, row, **kwargs):
        self.rows[row["invocation_id"]] = dict(row)
        return dict(row)

    def update(self, call_id, *, status, **fields):
        row = self.rows[call_id]
        if row["status"] not in TERMINAL_INVOCATION_STATUSES:
            row.update(status=status, **fields)
        return dict(row)

    def has_started_write(self, call_id):
        return False


def service():
    records = Records()
    runtime = DirectPluginInvocationService(records, SimpleNamespace(), None,
                                            release_hold_provider=lambda: False, resource_wait_seconds=0.01)
    runtime.get = lambda key: runtime._public(records.rows[key])
    return runtime


def reserve(runtime, factory, key="request"):
    row = runtime._row(operation="test", source="console", actor_id="test", request_id=key,
                       request_key=key, arguments={})
    return runtime._reserve(row=row, keys=(), coroutine_factory=factory)["invocation_id"]


@pytest.mark.parametrize("foreign", [True, False])
@pytest.mark.parametrize("error", [RuntimeError, ValueError, asyncio.CancelledError])
def test_launch_failure_settles_once_and_never_replays(foreign, error):
    async def exercise():
        runtime = service()
        calls = []

        def fail():
            calls.append(True)
            raise error()

        call_id = await asyncio.to_thread(reserve, runtime, fail) if foreign else reserve(runtime, fail)
        result = await runtime.wait(call_id)
        assert result["status"] == ("CANCELLED" if error is asyncio.CancelledError else "FAILED")
        assert reserve(runtime, fail) == call_id and calls == [True]
        assert not runtime.release_counts()

    asyncio.run(exercise())


@pytest.mark.parametrize("disconnect", [False, True])
def test_prestart_cancellation_outlives_request_and_cancelling_update_failure(disconnect):
    async def exercise():
        runtime = service()
        update = runtime.repository.update
        started = []
        blocked, release = threading.Event(), threading.Event()
        caller = asyncio.current_task()
        loop = asyncio.get_running_loop()

        async def worker():
            started.append(True)

        def interrupt(call_id, *, status, **fields):
            if status == "CANCELLING":
                if disconnect:
                    loop.call_soon_threadsafe(caller.cancel)
                else:
                    raise OSError("cancel update failed")
            if status == "CANCELLED":
                blocked.set()
                assert release.wait(3)
            return update(call_id, status=status, **fields)

        runtime.repository.update = interrupt
        call_id = reserve(runtime, worker)
        try:
            with pytest.raises(asyncio.CancelledError if disconnect else OSError):
                await runtime.cancel(call_id)
            assert await asyncio.to_thread(blocked.wait, 2)
            assert runtime.release_counts() == {"direct_active": 1}
        finally:
            release.set()
        assert (await runtime.wait(call_id))["status"] == "CANCELLED"
        assert not runtime.release_counts() and not started

    asyncio.run(exercise())


def test_closed_loop_rejects_before_create_and_create_failure_releases_pending():
    async def exercise():
        runtime = service()
        runtime._loop = asyncio.new_event_loop()
        runtime._loop.close()
        with pytest.raises(OrchestrationError, match="尚未启动"):
            reserve(runtime, lambda: None)
        assert not runtime.repository.rows and not runtime.release_counts()

        def fail(*args, **kwargs):
            raise OSError("insert unavailable")

        runtime._loop = asyncio.get_running_loop()
        runtime.repository.create = fail
        with pytest.raises(OSError):
            reserve(runtime, lambda: None)
        assert not runtime.release_counts()

    asyncio.run(exercise())


def test_resource_timeout_releases_only_waiter_and_real_write_drains():
    async def exercise():
        runtime = service()
        runtime.max_concurrency = 1
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def work():
            calls.append(True)
            entered.set()
            await release.wait()
            return {"ok": True}

        async def invoke(key):
            return await runtime.call_business(operation="test", request_id=key, actor_id="test",
                                               source="console", arguments={}, handler=work)

        first = asyncio.create_task(invoke("first"))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            result = await invoke("waiter")
            assert result["status"] == "FAILED" and result["error_code"] == "EXECUTION_RESOURCE_BUSY"
            assert runtime.release_counts() == {"direct_active": 1} and calls == [True]
        finally:
            release.set()
        assert (await first)["status"] == "COMPLETED"
        assert not runtime.release_counts()

    asyncio.run(exercise())


def test_task_creation_failure_closes_coroutine_and_allows_new_request(monkeypatch):
    async def exercise():
        runtime = service()
        worker = asyncio.sleep(0)

        def reject(coro):
            assert coro is worker
            raise RuntimeError("task creation unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(asyncio.get_running_loop(), "create_task", reject)
            call_id = reserve(runtime, lambda: worker)
        assert worker.cr_frame is None
        assert (await runtime.wait(call_id))["status"] == "FAILED"
        assert not runtime.release_counts()
        result = await runtime.call_business(operation="test", request_id="new", source="console",
                                             actor_id="test", arguments={}, handler=lambda: asyncio.sleep(0, {"ok": True}))
        assert result["status"] == "COMPLETED"
        assert not runtime.release_counts()

    asyncio.run(exercise())


def test_terminal_database_failure_keeps_durable_blocker_and_does_not_dispatch():
    async def exercise():
        runtime = service()
        entered, release = threading.Event(), threading.Event()
        calls = []

        def fail():
            calls.append(True)
            raise ValueError("launch failed")

        def unavailable(*args, **kwargs):
            entered.set()
            assert release.wait(3)
            raise OSError("settlement unavailable")

        runtime.repository.update = unavailable
        call_id = reserve(runtime, fail)
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            assert runtime.release_counts() == {"direct_active": 1}
            settlement = runtime._active[call_id]["task"]
        finally:
            release.set()
        with pytest.raises(OSError, match="settlement unavailable"):
            await settlement
        assert not runtime.release_counts()
        assert runtime.get(call_id)["status"] == "STARTING"
        assert reserve(runtime, fail) == call_id and calls == [True]

    asyncio.run(exercise())


def test_sandbox_launch_failure_releases_ownership_and_keeps_write_evidence():
    async def exercise(started):
        runtime = service()
        runtime.repository.has_started_write = lambda call_id: started

        async def fail(*args, **kwargs):
            raise OrchestrationError("PLUGIN_SANDBOX_START_FAILED", "启动失败")

        runtime.executor.execute = fail
        row = runtime._row(operation="test", source="console", actor_id="test", request_id="test",
                           request_key="request", arguments={})
        invocation = SimpleNamespace(to_dict=lambda: {})
        runtime._reserve(row=row, keys=(), coroutine_factory=lambda: runtime._run_plugin(
            row, invocation, {}, {}, (), {}))
        result = await runtime.wait(row["invocation_id"])
        assert result["status"] == ("WRITE_OUTCOME_UNKNOWN" if started else "FAILED")
        assert not runtime.release_counts()

    for started in (True, False):
        asyncio.run(exercise(started))


@pytest.mark.parametrize("cancelled", [False, True])
def test_executor_shutdown_still_closes_unstarted_call_once(cancelled):
    async def exercise():
        runtime = service()
        attempts = []
        writes = []
        original = runtime.repository.update

        def update(call_id, **kwargs):
            writes.append(kwargs["status"])
            return original(call_id, **kwargs)

        def factory():
            attempts.append(True)
            if not cancelled:
                raise RuntimeError("launch failed")
            return asyncio.sleep(10)

        runtime.repository.update = update
        await asyncio.get_running_loop().shutdown_default_executor()
        call_id = reserve(runtime, factory)
        if cancelled:
            task = runtime._active[call_id]["task"]
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert not runtime.release_counts()
        assert writes == ["CANCELLED" if cancelled else "FAILED"]
        assert reserve(runtime, factory) == call_id and attempts == [True]

    asyncio.run(exercise())
