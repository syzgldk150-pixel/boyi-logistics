"""Isolated release tests. No network, SMS, printer, real database or credential files."""
import asyncio
import json
import threading
import time
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import release_channels as channels
from agent import driver_worker, pending_actions, release_activity
from feishu import bot, message_handler, release_delivery


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    admission = release_activity.Admission()
    for module in (channels, release_activity, release_delivery):
        monkeypatch.setattr(module, "admission", admission)
    monkeypatch.setattr(pending_actions, "_pending", {})
    monkeypatch.setattr(pending_actions, "_volatile_pending", {})
    monkeypatch.setattr(message_handler, "_WRITE_CONFIRMATIONS", {})
    monkeypatch.setenv("AGENT_PENDING_STATE_FILE", str(tmp_path / "pending.json"))
    monkeypatch.setenv("FEISHU_EVENT_MODE", "webhook")
    monkeypatch.setattr(bot, "_ws_thread", None)
    monkeypatch.setattr(bot, "_running", False)
    monkeypatch.setattr(bot, "_lease_conn", None)
    monkeypatch.setattr(bot, "_lease_lock_fd", None)
    return admission


def database(**overrides):
    row = dict.fromkeys(channels._CHANNEL_QUERIES, 0)
    row.update(overrides)
    cursor = Mock()
    cursor.fetchone.return_value = row
    conn = SimpleNamespace(cursor=lambda *_: nullcontext(cursor))
    return dict(voice=None, wechat=None, connect=lambda: nullcontext(conn)), cursor


@pytest.mark.parametrize("condition", list(channels._CHANNEL_QUERIES))
def test_durable_claims_and_delivery_are_read_only_blockers(condition):
    args, cursor = database(**{condition: 2})
    assert asyncio.run(channels.freeze_channels(**args)) == {condition: 2}
    assert cursor.execute.call_count == 1
    sql = cursor.execute.call_args.args[0]
    assert sql.startswith("SELECT ") and "COUNT(*)" in sql
    assert "driver_print_jobs WHERE state='sending'" in sql and "voice_sms WHERE state='PENDING'" in sql


@pytest.mark.parametrize("invalid", [None, {}, {"driver_print": 0}, {"driver_print": None}, {"driver_print": -1}])
def test_missing_or_invalid_snapshot_fails_closed(invalid):
    args, cursor = database()
    cursor.fetchone.return_value = invalid
    with pytest.raises(RuntimeError):
        asyncio.run(channels.channel_blockers(**args))


def test_pending_actions_include_in_memory_and_durable_confirmations_without_pruning(tmp_path):
    args, _ = database()
    pending_actions.set_pending("a", {"type": "scan_preview_confirmation"}, persist=False)
    pending_actions.set_pending("b", {"type": "waiting_code_for_resume"})
    message_handler._WRITE_CONFIRMATIONS[("chat", "actor")] = {"expires_at": time.monotonic() + 1}
    pending = tmp_path / "pending.json"
    original = pending.read_bytes()
    assert asyncio.run(channels.channel_blockers(**args)) == {"preview_confirmation": 2, "feishu_confirmation": 1}
    assert pending.read_bytes() == original
    pending.write_text("bad json")
    with pytest.raises(json.JSONDecodeError):
        asyncio.run(channels.freeze_channels(**args))


def test_no_sdk_ack_blocks_handover_even_when_no_handlers(monkeypatch):
    args, _ = database()
    monkeypatch.setenv("FEISHU_EVENT_MODE", "websocket")
    monkeypatch.setenv("FEISHU_APP_ID", "offline")
    assert asyncio.run(channels.freeze_channels(**args)) == {"feishu_delivery_unverified": 1}
    monkeypatch.setenv("FEISHU_EVENT_MODE", "webhook")
    monkeypatch.setattr(bot, "_ws_thread", SimpleNamespace(is_alive=lambda: True))
    release = Mock()
    monkeypatch.setattr(bot, "_release_ws_lease", release)
    asyncio.run(bot.stop_feishu_ws())
    release.assert_not_called()
    assert bot.websocket_delivery_unverified()


def test_slot_never_falls_back_to_unlocked_or_local_feishu(monkeypatch):
    monkeypatch.setenv("BOYI_RELEASE_SLOT", "A")
    monkeypatch.setenv("FEISHU_WS_LEASE_DISABLED", "1")
    assert not bot._acquire_ws_lease()
    monkeypatch.delenv("FEISHU_WS_LEASE_DISABLED")
    monkeypatch.setattr(bot, "_db_connect_for_lease", Mock(side_effect=OSError()))
    fallback = Mock()
    monkeypatch.setattr(bot, "_acquire_local_lease", fallback)
    assert not bot._acquire_ws_lease()
    fallback.assert_not_called()


def test_feishu_counts_before_scheduling_and_releases_finished_delivery(isolated):
    async def run():
        wait = asyncio.Event()
        message_handler._schedule_local_task(wait.wait())
        assert isolated.freeze() == {"feishu_events": 1}
        wait.set()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert isolated.freeze() == {}
        with pytest.raises(RuntimeError):
            message_handler._schedule_local_task(wait.wait())
        isolated.thaw()
        assert release_delivery.send_tracked(lambda: False) is False
        assert isolated.counts() == {}
        with pytest.raises(OSError):
            release_delivery.send_tracked(Mock(side_effect=OSError()))
        assert isolated.freeze() == {}

    asyncio.run(run())


def test_driver_guard_includes_finish_even_on_repeated_cancellation(monkeypatch, isolated):
    writing = threading.Event()
    allow_finish = threading.Event()
    committed = threading.Event()

    def reserve(*args):
        assert isolated.counts() == {"driver_job": 1}
        return {"tracking_number": "test", "id": 1, "driver_id": 2, "state": "waiting"}

    def finish(*args):
        writing.set()
        assert allow_finish.wait(3)
        committed.set()

    monkeypatch.setattr(driver_worker, "reserve", reserve)
    monkeypatch.setattr(driver_worker, "finish", finish)
    invocations = SimpleNamespace(call_business=AsyncMock(return_value={"result": {"state": "done"}}))

    async def run():
        task = asyncio.create_task(driver_worker.run_once(None, invocations, "print"))
        try:
            assert await asyncio.to_thread(writing.wait, 2)
            for _ in range(2):
                task.cancel()
                await asyncio.sleep(0)
                assert isolated.freeze() == {"driver_job": 1}
        finally:
            allow_finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert committed.is_set() and isolated.freeze() == {}
        assert not await driver_worker.run_once(None, invocations, "print")
        invocations.call_business.assert_awaited_once()

    asyncio.run(run())


def voice_state():
    trial = SimpleNamespace(ws=None, call=None, lock=asyncio.Lock())
    return SimpleNamespace(socket=None, trial=trial, busy=False, pending=set(), lock=asyncio.Lock(),
                           worker=None, call=None, online=True)


def test_voice_closes_only_idle_reader_after_all_work_finishes():
    async def run():
        args, _ = database()
        voice = args["voice"] = voice_state()

        async def close(code):
            assert code == 1012
            voice.socket = None

        ws = voice.socket = SimpleNamespace(close=AsyncMock(side_effect=close))
        voice.reader = asyncio.get_running_loop().create_future()
        voice.call = object()
        assert await channels.freeze_channels(**args) == {"voice_live": 1}
        voice.call = None
        voice.reader.set_result("RING")
        assert await channels.freeze_channels(**args) == {"voice_device_event": 1}
        ws.close.assert_not_awaited()
        voice.reader = asyncio.get_running_loop().create_future()
        assert await channels.freeze_channels(**args) == {}
        ws.close.assert_awaited_once()
        with channels.activity("finance") as accepted:
            assert not accepted
        await channels.thaw_channels(wechat=None)
        with channels.activity("finance") as accepted:
            assert accepted
            assert await channels.freeze_channels(**args) == {"finance": 1}

    asyncio.run(run())


def test_fresh_blocker_or_read_failure_after_poll_resumes_old_consumer():
    async def run():
        args, cursor = database()

        async def drain():
            cursor.fetchone.return_value["voice_calls"] = 1
            return {}

        channel = SimpleNamespace(release_blockers=AsyncMock(return_value={}),
                                  freeze_for_handover=AsyncMock(side_effect=drain),
                                  resume_after_handover=AsyncMock())
        args["wechat"] = SimpleNamespace(channel=channel, service=SimpleNamespace(release_pending_count=lambda: 0))
        assert await channels.freeze_channels(**args) == {"voice_calls": 1}
        channel.resume_after_handover.assert_awaited_once()
        cursor.fetchone.return_value["voice_calls"] = 0
        channel.freeze_for_handover.side_effect = OSError()
        with pytest.raises(OSError):
            await channels.freeze_channels(**args)
        assert channel.resume_after_handover.await_count == 2

    asyncio.run(run())


def test_feishu_callback_failure_and_scheduling_error_do_not_accumulate(isolated):
    async def run():
        async def fail():
            raise OSError()

        with pytest.raises(RuntimeError):
            release_delivery.submit(Mock(side_effect=RuntimeError()), fail())
        assert not isolated.counts()
        release_delivery.submit(asyncio.create_task, fail())
        assert isolated.counts() == {"feishu_events": 1}
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not isolated.freeze()

    asyncio.run(run())


def test_cancelled_feishu_waiter_does_not_release_the_real_sender(isolated):
    started, finish = threading.Event(), threading.Event()

    def send():
        started.set()
        assert finish.wait(3)
        return False

    async def run():
        task = asyncio.create_task(asyncio.to_thread(release_delivery.send_tracked, send))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert isolated.freeze() == {"feishu_send": 1}
        finally:
            finish.set()

    asyncio.run(run())  # waits for executor threads to finish
    assert not isolated.freeze()


def test_cancelled_sdk_proxy_keeps_real_callback_counted_through_cleanup(isolated):
    async def run():
        loop = asyncio.get_running_loop()
        started, closing, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
        proxies = []

        async def handler():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                closing.set()
                await finish.wait()

        def schedule(coro):
            proxies.append(asyncio.run_coroutine_threadsafe(coro, loop))
            return proxies[0]

        release_delivery.submit(schedule, handler())
        await asyncio.wait_for(started.wait(), 2)
        assert proxies[0].cancel()
        await asyncio.wait_for(closing.wait(), 2)
        assert isolated.freeze() == {"feishu_events": 1}
        finish.set()
        await asyncio.sleep(0)
        assert not isolated.freeze()

    asyncio.run(run())
