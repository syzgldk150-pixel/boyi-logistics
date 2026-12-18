"""Slot-level release tests. No business channels or network connections."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from apscheduler.schedulers.base import STATE_PAUSED, STATE_RUNNING
import pytest

import channel_composition
import release_composition as slots
from agent.automation_plugins.direct_invocation import DirectPluginInvocationService
from agent.scheduler import hold_scheduler_for_slot
from shared.release_slot import ReleaseBlocked, SlotIdentity


def direct_service():
    return DirectPluginInvocationService(Mock(), SimpleNamespace(), Mock(), release_hold_provider=lambda: False)


def test_direct_transfer_requires_empty_admission_and_cannot_cancel_work():
    direct = direct_service()
    for label, entries in (
        ("direct_pending", direct._pending), ("direct_active", direct._active),
        ("direct_reads", direct._active_reads), ("direct_external", direct._held_operations),
    ):
        entries["request"] = {}
        assert direct.release_counts() == {label: 1}
        with pytest.raises(RuntimeError, match="in progress"):
            direct.set_release_frozen(True)
        assert "request" in entries
        entries.clear()
    with direct._admission_lock:
        assert direct.release_counts() == {"direct_admission": 1}
        with pytest.raises(RuntimeError):
            direct.set_release_frozen(True)
    finish = direct.begin_credentials_change("account")
    assert direct.release_counts() == {"credential_changes": 1}
    finish()
    direct.set_release_frozen(True)
    with pytest.raises(Exception, match="发布交接"):
        direct.begin_credentials_change("account")
    with pytest.raises(Exception, match="发布交接"):
        direct._reserve(row={}, keys=(), coroutine_factory=Mock())
    assert not direct.repository.mock_calls
    direct.set_release_frozen(False)
    assert not direct.release_counts()


def test_new_reads_wait_for_the_original_to_finish_instead_of_stopping_it():
    async def run():
        entered = asyncio.Event()
        finish = asyncio.Event()

        async def reader():
            entered.set()
            await finish.wait()
            return 42

        direct = direct_service()
        task = asyncio.create_task(direct.call_read(operation="r", handler=reader))
        await entered.wait()
        with pytest.raises(RuntimeError):
            direct.set_release_frozen(True)
        finish.set()
        assert await task == 42
        direct.set_release_frozen(True)
        with pytest.raises(Exception, match="更新"):
            await direct.call_read(operation="r", handler=reader)
        assert not direct.release_counts()

    asyncio.run(run())


def test_candidate_channel_preparation_never_starts_receivers(monkeypatch):
    from contextlib import AsyncExitStack

    bot = SimpleNamespace(channel=SimpleNamespace(prepare_for_activation=AsyncMock(return_value=True)),
                          start=Mock(), stop=AsyncMock())
    start_sdk = AsyncMock()
    monkeypatch.setattr(channel_composition, "start_feishu_ws", start_sdk)
    monkeypatch.setattr(channel_composition, "websocket_enabled", lambda: True)
    monkeypatch.setattr(channel_composition, "websocket_delivery_unverified", lambda: True)
    monkeypatch.setattr(channel_composition, "bind_agent_runtime", Mock())
    monkeypatch.setattr(channel_composition, "WeChatBotRuntime", lambda **kwargs: bot)

    async def run():
        async with AsyncExitStack() as stack:
            params = (stack, None, SimpleNamespace(unpooled=None), None)
            with pytest.raises(RuntimeError, match="Feishu"):
                await channel_composition.start_channels(*params, prepare_only=True, candidate=True)
            monkeypatch.setattr(channel_composition, "websocket_delivery_unverified", lambda: False)
            await channel_composition.start_channels(*params, prepare_only=True, candidate=True)
            bot.channel.prepare_for_activation.assert_awaited_once()
            bot.start.assert_not_called()
            start_sdk.assert_not_called()
        bot.stop.assert_awaited_once()

    asyncio.run(run())


def test_asgi_gate_covers_streams_waits_once_and_blocks_legacy_activation(tmp_path):
    async def run():
        release = slots.AgentRelease(SlotIdentity("agent", "A", "a" * 40, "active", tmp_path, 1))
        release.control._blockers = lambda: {}
        await_end = asyncio.Event()
        started = []

        async def app(scope, receive, send):
            started.append(scope["path"])
            if scope["path"] == "/stream":
                await await_end.wait()

        gate = slots.SlotAdmission(app)
        scope = {"app": SimpleNamespace(state=SimpleNamespace(release=release)), "method": "GET", "type": "http"}
        send = AsyncMock()
        task = asyncio.create_task(gate(dict(scope, path="/stream"), None, send))
        await asyncio.sleep(0)
        assert release.control._counts() == {"admitted_requests": 1}
        await_end.set()
        await task
        assert not release.control._counts()
        release.control._gate(False)
        await gate(dict(scope, path="/internal/v1/health"), None, send)
        await gate(dict(scope, path="/internal/v1/admin/scheduler/activate-after-release", method="POST"), None, send)
        assert send.await_args_list[0].args[0]["status"] == 409
        await gate(dict(scope, path="/voice", type="websocket"), None, send)
        assert send.await_args.args[0]["code"] == 1013
        waiting = asyncio.create_task(gate(dict(scope, path="/write", method="POST"), None, send))
        await asyncio.sleep(0)
        assert release.waiting == 1
        release.control._gate(True)
        await waiting
        assert started == ["/stream", "/internal/v1/health", "/write"]
        assert release.waiting == 0 and not release.control._counts()
    asyncio.run(run())


class Lease:
    def __init__(self, ownership, number):
        self.ownership = ownership
        self.number = number
        self.suspended = True

    def acquire(self):
        if self.ownership:
            raise RuntimeError("busy")
        self.ownership.append(self.number)
        self.suspended = False

    def check(self):
        if self.ownership != [self.number]:
            raise RuntimeError("lost")

    def release(self):
        self.check()
        self.ownership.clear()
        self.suspended = True

    def evidence(self, _):
        session = None if self.suspended else self.number
        return {"owner_id": self.ownership[0] if self.ownership else None, "session_id": session,
                "owns_lock": self.ownership == [self.number]}


def make_runtime(identity, ownership, *, next_run):
    release = slots.AgentRelease(identity)
    release.lease = Lease(ownership, identity.epoch)
    release.accounts = SimpleNamespace(release_read_only=release.standby)
    release.pool = SimpleNamespace(set_read_only=Mock())
    release.runtime = SimpleNamespace(memory=SimpleNamespace(connection_factory=None))
    release.plugins = SimpleNamespace(runtime_repository=SimpleNamespace(),
                                      management=SimpleNamespace(pending_settings_count=lambda: 0))
    release.direct = direct_service()
    release.voice = release.receipts = None
    release.restored = set()
    release.snapshot = "snapshot"
    release.channel_modes = slots._channel_modes()
    job = SimpleNamespace(id="timer", next_run_time=next_run)
    job.modify = lambda **kw: setattr(job, "next_run_time", kw["next_run_time"])
    scheduler = SimpleNamespace(state=STATE_PAUSED, get_jobs=lambda: [job])
    scheduler.pause = lambda: setattr(scheduler, "state", STATE_PAUSED)
    scheduler.resume = lambda: setattr(scheduler, "state", STATE_RUNNING)
    release.scheduler = scheduler
    bot = SimpleNamespace(channel=SimpleNamespace(release_ready=AsyncMock(return_value=True)))
    release.prepare_wechat = AsyncMock(return_value=bot)
    release.activate = Mock()
    if release.standby:
        release.direct.set_release_frozen(True)
    else:
        release.lease.acquire()
        release.wechat = bot
        release.business_started = True
        scheduler.resume()
    return release


@pytest.mark.parametrize("fault", ["none", "busy", "settings", "channel", "reacquire", "drift", "wechat", "stale", "stale_activate", "channel_mode", "mode_drift"])
def test_control_protocol_drain_restore_and_lost_ack_evidence(tmp_path, monkeypatch, fault):
    monkeypatch.setenv("BOYI_FEISHU_GATEWAY", "0")
    monkeypatch.setenv("BOYI_WECHAT_GATEWAY", "0")
    monkeypatch.setattr(slots, "channel_blockers", AsyncMock(return_value={}))
    monkeypatch.setattr(slots, "freeze_channels", AsyncMock(return_value={"busy": 1} if fault == "channel" else {}))
    monkeypatch.setattr(slots, "thaw_channels", AsyncMock())
    monkeypatch.setattr(slots, "durable_blockers", lambda _: {})
    monkeypatch.setattr(slots, "configuration_snapshot", lambda *_: "snapshot")
    monkeypatch.setattr(slots, "scheduler_release_hold_requested", lambda: False)

    async def run():
        ownership = []
        next_run = datetime.now(timezone.utc) + timedelta(minutes=5)
        old = make_runtime(SlotIdentity("agent", "A", "a" * 40, "active", tmp_path, 2), ownership, next_run=next_run)
        new = make_runtime(SlotIdentity("agent", "B", "b" * 40, "candidate", tmp_path, 4), ownership,
                           next_run=next_run - timedelta(minutes=10))

        def phase(value):
            (tmp_path / "handover.json").write_text(json.dumps({
                "old": {"agent": old.identity.target()}, "new": {"agent": new.identity.target()},
                "phase": value, "epoch": new.identity.epoch,
                "activation_attempts": ["agent"] if value == "activating" else []}), encoding="utf-8")

        async def send(runtime, action):
            cmd = runtime.control.command
            status = await asyncio.to_thread(cmd, dict(runtime.identity.target(), action="status"))
            return await asyncio.to_thread(cmd, dict(status, action=action)) if action != "status" else status

        if fault == "busy":
            old.direct._pending["external"] = {}
        if fault == "settings":
            old.plugins.management.pending_settings_count = lambda: 1
        if fault in ("busy", "channel", "settings"):
            with pytest.raises(ReleaseBlocked):
                await send(old, "freeze")
            assert old.control.accepting and ownership == [2] and old.scheduler.state == STATE_RUNNING
            assert not old.direct._release_frozen
            return
        phase("freezing")
        assert (await send(old, "freeze"))["state"] == "frozen"
        assert old.direct._release_frozen
        phase("releasing")
        assert (await send(old, "release"))["evidence"]["owner_id"] is None
        phase("transferring")
        if fault == "drift":
            new.snapshot = "stale"
        if fault == "channel_mode":
            # Simulate a different mode reported by the incumbent after freeze.
            path = tmp_path / "agent-schedule-cutover.json"
            path.write_text(json.dumps({**json.loads(path.read_text()), "channel_modes": 3}))
        if fault == "mode_drift":
            new.channel_modes = 1
        if fault == "stale":
            phase("aborting")
        if fault in ("drift", "stale", "channel_mode", "mode_drift"):
            with pytest.raises(ReleaseBlocked):
                await send(new, "promote")
        if fault in ("reacquire", "drift", "stale", "channel_mode", "mode_drift"):
            assert not ownership
            await send(old, "reacquire")
            assert ownership == [2] and not old.control.accepting
            assert (await send(old, "thaw"))["accepting"]
            assert old.scheduler.state == STATE_RUNNING and not old.direct._release_frozen
            return
        proof = (await send(new, "promote"))["evidence"]
        assert proof == dict(owner_id=4, session_id=4, owns_lock=True, business_started=False, wechat_ready=True, channel_modes=0)
        assert (await send(old, "status"))["evidence"]["owner_id"] == 4
        assert not new.control.accepting and not new.activate.called
        assert new.scheduler.get_jobs()[0].next_run_time == next_run
        phase("aborting" if fault == "stale_activate" else "activating")
        if fault in ("wechat", "stale_activate"):
            if fault == "wechat":
                new.wechat.channel.release_ready.return_value = False
            with pytest.raises(ReleaseBlocked):
                await send(new, "activate")
            assert not new.control.accepting and not new.activate.called and ownership == [4]
            return
        assert (await send(new, "activate"))["accepting"]
        new.activate.assert_called_once()
        assert ownership == [4] and new.business_started and not old.control.accepting
        with pytest.raises(ReleaseBlocked):
            await send(new, "activate")
        new.activate.assert_called_once()

    try:
        asyncio.run(run())
    finally:
        hold_scheduler_for_slot(False)


@pytest.mark.parametrize("fault", ["none", "transport", "old_owner", "stale_epoch", "replayed", "remote"])
def test_only_unadmitted_local_requests_forward_once_to_the_confirmed_owner(tmp_path, monkeypatch, fault):
    import httpx
    from agent import release_forward

    old = SlotIdentity("agent", "A", "1" * 40, "active", tmp_path, 3)
    new = SlotIdentity("agent", "B", "2" * 40, "candidate", tmp_path, 6)
    (tmp_path / "handover.json").write_text(json.dumps({
        "old": {"agent": old.target()}, "new": {"agent": new.target()}, "phase": "draining", "epoch": 6}),
        encoding="utf-8")
    (tmp_path / "current.json").write_text(json.dumps({"agent": old.target() if fault == "stale_epoch" else new.target()}),
                                            encoding="utf-8")
    monkeypatch.setattr(release_forward, "slot_request", lambda target, timeout: {
        "state": "active", "accepting": True, "evidence": {
            "owner_id": 99, "session_id": 99, "owns_lock": True, "business_started": True, "wechat_ready": True}})
    observed = []

    class RawResponse(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"accepted"

    async def upstream(request):
        observed.append(await request.aread())
        assert request.url.raw_path == b"/v1/write?q=abc%2Fdef"
        assert request.url.host == "127.0.0.1" and request.url.port == 9002
        assert request.headers["x-boyi-slot-forwarded"] == "1"
        if fault == "transport":
            raise httpx.ReadTimeout("unconfirmed")
        return httpx.Response(status_code=201, stream=RawResponse())

    def transport(**kw):
        assert kw == {"retries": 0, "trust_env": False}
        return httpx.MockTransport(upstream)

    monkeypatch.setattr(release_forward.httpx, "AsyncHTTPTransport", transport)

    async def run():
        release = slots.AgentRelease(old)
        release.lease = Lease([98 if fault == "old_owner" else 99], 3)
        release.pool = None
        release.control._gate(False)
        local = AsyncMock()
        gate = slots.SlotAdmission(local)
        scope = {"app": SimpleNamespace(state=SimpleNamespace(release=release)), "type": "http", "method": "POST",
                 "headers": [(b"x-boyi-slot-forwarded", b"1")] if fault == "replayed" else [],
                 "raw_path": b"/v1/write", "path": "/v1/write", "query_string": b"q=abc%2Fdef",
                 "client": ("192.0.2.1" if fault == "remote" else "127.0.0.1", 49998)}
        if fault in ("replayed", "remote"):
            assert not release_forward.can_forward(scope)
            return
        if fault in ("old_owner", "stale_epoch"):
            assert await release.forward_port() is None
            return
        receive = AsyncMock(side_effect=[dict(type="http.request", body=b"payload")])
        send = AsyncMock()
        await gate(scope, receive, send)
        receive.assert_awaited_once()
        local.assert_not_called()
        assert observed == [b"payload"]
        assert send.await_args_list[0].args[0]["status"] == (502 if fault == "transport" else 201)
        assert not release.forwarding and not release.waiting

    asyncio.run(run())
