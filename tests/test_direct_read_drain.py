"""Cancellation cannot release a live provider or allow an early shutdown."""
import asyncio
import threading
from types import SimpleNamespace

import pytest

from agent.automation_plugins.direct_invocation import DirectPluginInvocationService
from agent.orchestration.models import OrchestrationError
from agent.tms_runtime.direct_execution import call_blocking
from shared.async_work import drain_future


@pytest.mark.parametrize("timeout", [0.01, 10])
def test_repeated_cancellation_keeps_read_account_and_shutdown_pending(timeout):
    async def exercise():
        service = DirectPluginInvocationService(None, SimpleNamespace(), None, release_hold_provider=lambda: False)
        entered, release, exited = threading.Event(), threading.Event(), threading.Event()

        def provider():
            entered.set()
            assert release.wait(5)
            exited.set()

        read = asyncio.create_task(service.call_read(
            operation="test", account_ids=("test-account",),
            handler=lambda: call_blocking(provider, timeout_sec=timeout)))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            if timeout < 1:
                await asyncio.sleep(0.05)
            stopping = asyncio.create_task(service.stop())
            await asyncio.sleep(0)
            for _ in range(4):
                read.cancel()
                stopping.cancel()
                await asyncio.sleep(0.01)
                assert not exited.is_set() and not read.done() and not stopping.done()
                assert service.active_read_count() == 1
                with pytest.raises(OrchestrationError, match="正在执行"):
                    service.begin_credentials_change("test-account")
        finally:
            release.set()
        for task in (read, stopping):
            with pytest.raises(asyncio.CancelledError):
                await task
        assert exited.is_set() and service.active_read_count() == 0
        service.begin_credentials_change("test-account")()

    asyncio.run(exercise())


def test_verification_reports_the_real_result_even_after_repeated_cancel():
    async def exercise():
        work = asyncio.get_running_loop().create_future()
        waiter = asyncio.create_task(drain_future(work, preserve_result=True))
        for _ in range(3):
            await asyncio.sleep(0)
            waiter.cancel()
        await asyncio.sleep(0)
        assert not work.done() and not waiter.done()
        work.set_result("verified")
        assert await waiter == "verified"

    asyncio.run(exercise())


def test_failed_cancel_update_does_not_abandon_real_work():
    async def exercise():
        service = DirectPluginInvocationService(None, SimpleNamespace(), None, release_hold_provider=lambda: False)
        release = asyncio.Event()
        cancelled = asyncio.Event()

        async def fail_cancel(_call_id):
            cancelled.set()
            raise RuntimeError("cancel update failed")

        service.cancel = fail_cancel
        worker = asyncio.create_task(release.wait())
        service._active["test"] = {"task": worker}
        stop = asyncio.create_task(service.stop())
        await asyncio.wait_for(cancelled.wait(), timeout=2)
        await asyncio.sleep(0.01)
        assert not stop.done()
        release.set()
        with pytest.raises(RuntimeError, match="cancel update failed"):
            await stop
        assert worker.done()

    asyncio.run(exercise())


def test_shutdown_waits_for_read_on_foreign_event_loop():
    async def exercise():
        service = DirectPluginInvocationService(None, SimpleNamespace(), None, release_hold_provider=lambda: False)
        entered, release = threading.Event(), threading.Event()

        async def provider():
            entered.set()
            assert await asyncio.to_thread(release.wait, 5)

        read = asyncio.create_task(asyncio.to_thread(
            asyncio.run, service.call_read(operation="test", handler=provider)))
        assert await asyncio.to_thread(entered.wait, 2)
        stop = asyncio.create_task(service.stop())
        try:
            await asyncio.sleep(0.02)
            assert not stop.done()
        finally:
            release.set()
        await asyncio.gather(read, stop)
        assert service.active_read_count() == 0

    asyncio.run(exercise())


def test_shutdown_from_foreign_event_loop_drains_plugin_on_owner_loop():
    async def exercise():
        service = DirectPluginInvocationService(None, SimpleNamespace(), None, release_hold_provider=lambda: False)
        release = asyncio.Event()
        cancelling = asyncio.Event()
        owner = asyncio.get_running_loop()

        async def cancel(_call_id):
            assert asyncio.get_running_loop() is owner
            cancelling.set()

        service.cancel = cancel
        worker = asyncio.create_task(release.wait())
        service._active["test"] = {"task": worker}
        stop = asyncio.create_task(asyncio.to_thread(asyncio.run, service.stop()))
        try:
            await asyncio.wait_for(cancelling.wait(), timeout=2)
            assert not stop.done()
        finally:
            release.set()
        await asyncio.wait_for(stop, timeout=2)
        assert worker.done()

    asyncio.run(exercise())
