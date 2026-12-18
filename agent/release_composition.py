"""Agent slot admission, read-only prewarm and reversible transfer of execution."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import datetime as dt
import json
import os
import tempfile
from pathlib import Path

from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED, EVENT_JOB_MISSED, EVENT_JOB_SUBMITTED
from apscheduler.schedulers.base import STATE_PAUSED, STATE_RUNNING
from starlette.responses import JSONResponse

from agent.release_forward import can_forward, confirmed_port, forward_once
from agent.release_history import release_generation_ready
from agent.release_safety import configuration_snapshot, durable_blockers
from agent.scheduler import hold_scheduler_for_slot, scheduler_release_hold_requested
from agent.workflow_resource_store import get_workflow_resource
from release_channels import channel_blockers, freeze_channels, thaw_channels
from shared.async_work import drain_thread
from shared.release_slot import SlotControl, SlotIdentity
from shared.runtime_repositories import WorkflowResourceRepository


class SlotAdmission:
    """Count the complete ASGI response, including streaming and background work."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        release = getattr(scope["app"].state, "release", None)
        if not release or scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        control = release.control
        if scope["type"] == "websocket":
            # Idle voice readers are closed only by the channel drain after it
            # proves that no call, final callback or delivery is outstanding.
            if not control.accepting:
                return await send({"type": "websocket.close", "code": 1013})
            release.sockets += 1
            try:
                return await self.app(scope, receive, send)
            finally:
                release.sockets -= 1
        path = scope["path"]
        if path in ("/health", "/internal/v1/health") and scope["method"] == "GET":
            return await self.app(scope, receive, send)  # keep normal signature verification
        if path.rstrip("/") == "/internal/v1/admin/scheduler/activate-after-release":
            return await JSONResponse({"error": "managed_slot"}, status_code=409)(scope, receive, send)

        if not control.try_enter():
            if release.waiting >= 128:
                return await self._unavailable(scope, receive, send)
            release.waiting += 1
            try:
                deadline = asyncio.get_running_loop().time() + 5.0
                while not control.try_enter():
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        return await self._unavailable(scope, receive, send)
                    if can_forward(scope) and release.released:
                        try:
                            port = await asyncio.wait_for(release.forward_port(), timeout=remaining)
                        except asyncio.TimeoutError:
                            return await self._unavailable(scope, receive, send)
                        if port and release.released:
                            release.forwarding += 1
                            try:
                                return await forward_once(port, scope, receive, send)
                            finally:
                                release.forwarding -= 1
                    await asyncio.sleep(0.05)
            finally:
                release.waiting -= 1
        try:
            return await self.app(scope, receive, send)
        finally:
            control.leave()

    @staticmethod
    async def _unavailable(scope, receive, send):
        await JSONResponse({"error": "release_in_progress"}, status_code=503,
                           headers={"Retry-After": "1"})(scope, receive, send)


def _channel_modes() -> int:
    # Capture after the Agent runtime environment has been loaded. Only these
    # two flags are exposed to the control socket, never any channel settings.
    from agent.wechat_bot.gateway import enabled as wechat_gateway
    from feishu.bot import gateway_enabled as feishu_gateway

    return int(feishu_gateway()) | (int(wechat_gateway()) << 1)


class AgentRelease:
    """One instance per managed Agent. All component transitions run on its ASGI loop."""

    def __init__(self, identity: SlotIdentity):
        self.identity = identity
        self.loop = asyncio.get_running_loop()
        self.standby = identity.role == "candidate"
        self.channels_frozen = False
        self.sockets = self.waiting = self.forwarding = 0
        self._route_probe = None
        self.jobs = set()
        self.wechat = None
        self.business_started = False
        self.control = SlotControl(identity, evidence=lambda: self._sync(self.evidence()),
                                   blockers=lambda: self._sync(self.blockers()),
                                   transition=lambda action: self._sync(self.transition(action)))

    @property
    def released(self):
        return not self.standby and not self.business_started and self.lease.suspended

    async def forward_port(self):
        # Concurrent waiters share a single live owner check, never a cached
        # routing decision from an earlier deploy.
        if self._route_probe is None or self._route_probe.done():
            self._route_probe = asyncio.create_task(
                asyncio.to_thread(confirmed_port, self.identity, self.lease, self.pool))
        return await asyncio.shield(self._route_probe)

    def _sync(self, coroutine):
        # The control thread serializes commands. Never abandon an in-flight
        # operation on a caller timeout, in particular GET_LOCK and activation.
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result()

    def bind_database(self, pool, lease, runtime):
        self.pool, self.lease, self.runtime = pool, lease, runtime
        self.channel_modes = _channel_modes()
        runtime.memory.release_read_only = self.standby
        if scheduler_release_hold_requested():
            raise RuntimeError("Cannot mix legacy and managed scheduler holds")
        hold_scheduler_for_slot(self.standby)

    async def before_preparation(self, accounts):
        accounts.release_read_only = True
        self.accounts = accounts
        self.snapshot = await drain_thread(configuration_snapshot, self.pool, accounts)

    def workflow_resource(self, name):
        if not self.pool.read_only:
            return get_workflow_resource(name)
        row = WorkflowResourceRepository(self.pool).get_record(name)
        if row is None:
            return None
        return {**row["config"], "_meta": {key: row[key] for key in (
            "resource_key", "source", "configuration_version", "config_sha256", "updated_at", "created_at")}}

    def observe_scheduler(self, scheduler):
        self.scheduler = scheduler

        def observe(event):
            if event.code == EVENT_JOB_SUBMITTED:
                self.jobs.update((event.job_id, stamp) for stamp in event.scheduled_run_times)
            else:
                self.jobs.discard((event.job_id, event.scheduled_run_time))

        scheduler.add_listener(observe, EVENT_JOB_SUBMITTED | EVENT_JOB_EXECUTED | EVENT_JOB_MISSED | EVENT_JOB_ERROR)

    async def ready(self, *, accounts, plugins, direct, voice, receipts, restored, activate, prepare_wechat):
        self.accounts, self.plugins, self.direct = accounts, plugins, direct
        self.voice, self.receipts, self.restored = voice, receipts, restored
        self.activate, self.prepare_wechat = activate, prepare_wechat
        health = plugins.health_snapshot()
        if (health.get("ok") is not True or health.get("release_sha") != self.identity.sha
                or health.get("reconciliation_errors") or not release_generation_ready(health.get("generations"))):
            raise RuntimeError("Agent plugin preflight failed")
        if self.standby:
            if self.scheduler.state != STATE_PAUSED or not await self._matches_snapshot():
                raise RuntimeError("Agent prewarm no longer matches the active configuration")
        else:
            await drain_thread(self.lease.check)
            await self._start_business()
        self.control.start()

    async def _matches_snapshot(self):
        return (self.channel_modes == _channel_modes()
                and self.snapshot == await drain_thread(configuration_snapshot, self.pool, self.accounts))

    @contextmanager
    def _channel_reader(self):
        with self.pool() as conn:
            try:
                yield conn
            finally:
                conn.rollback()

    def _channel_args(self):
        return dict(voice=self.voice, wechat=self.wechat, connect=self._channel_reader)

    async def evidence(self):
        if self.wechat is None:
            evidence = await drain_thread(self.lease.evidence, self.pool)
            ready = False
        else:
            evidence, ready = await asyncio.gather(
                drain_thread(self.lease.evidence, self.pool), self.wechat.channel.release_ready())
        evidence["business_started"] = self.business_started
        evidence["wechat_ready"] = ready
        evidence["channel_modes"] = self.channel_modes
        return evidence

    async def blockers(self):
        checks = [drain_thread(durable_blockers, self.pool), channel_blockers(**self._channel_args())]
        if not self.lease.suspended:
            checks.append(drain_thread(self.lease.check))
        if self.standby:
            checks.append(self._matches_snapshot())
        stored, channels, *proofs = await asyncio.gather(*checks)
        if (self.standby and not proofs[-1]) or self.channel_modes != _channel_modes():
            stored["configuration_changed"] = 1
        if self.released and self.waiting > self.forwarding:
            stored["waiting_requests"] = self.waiting - self.forwarding
        if self.forwarding:
            stored["forwarding"] = self.forwarding
        pending = self.plugins.management.pending_settings_count()
        if pending:
            stored["plugin_settings"] = pending
        if self.restored:
            stored["account_reconciliation"] = len(self.restored)
        if self.jobs:
            stored["scheduler_jobs"] = len(self.jobs)
        if self.receipts and self.receipts.release_busy():
            stored["receipt_refresh"] = 1
        if self.channels_frozen and self.sockets:
            stored["socket_cleanup"] = self.sockets
        return {**stored, **channels, **self.direct.release_counts()}

    async def _assert_idle(self):
        if await self.blockers():
            raise RuntimeError("Active Agent work prevents handover")

    def _read_only(self, enabled):
        self.pool.set_read_only(enabled)
        self.runtime.memory.release_read_only = enabled
        self.accounts.release_read_only = enabled
        self.plugins.runtime_repository.verify_scheduler_only = enabled

    def _handover(self, phase):
        record = json.loads((self.identity.root / "handover.json").read_text(encoding="utf-8"))
        old, new = record["old"]["agent"], record["new"]["agent"]
        if ((old if phase == "releasing" else new) != self.identity.target() or old["slot"] == new["slot"]
                or old["epoch"] >= new["epoch"] or record["epoch"] != new["epoch"]
                or record["phase"] != phase
                or (phase == "activating" and record.get("activation_attempts", []).count("agent") != 1)):
            raise RuntimeError("Agent scheduler transfer identity mismatch")
        return {"old": old, "new": new}

    def _publish_schedule(self):
        # Preserve the actual next occurrence. Resuming a scheduler paused
        # throughout prewarm would otherwise repeat jobs already run by the owner.
        data = self._handover("releasing")
        data["channel_modes"] = self.channel_modes
        data["jobs"] = {job.id: job.next_run_time.isoformat() if job.next_run_time else None
                        for job in self.scheduler.get_jobs()}
        with tempfile.NamedTemporaryFile(dir=self.identity.root, delete=False) as stream:
            stream.write(json.dumps(data).encode())
        temporary = Path(stream.name)
        try:
            temporary.replace(self.identity.root / "agent-schedule-cutover.json")
        finally:
            temporary.unlink(missing_ok=True)

    def _restore_schedule(self):
        data = json.loads((self.identity.root / "agent-schedule-cutover.json").read_text(encoding="utf-8"))
        if {k: data[k] for k in ("old", "new")} != self._handover("transferring"):
            raise RuntimeError("Stale scheduler transfer")
        if type(data.get("channel_modes")) is not int or data["channel_modes"] != self.channel_modes:
            raise RuntimeError("Incompatible channel ownership during handover")
        jobs = {job.id: job for job in self.scheduler.get_jobs()}
        if set(data["jobs"]) != set(jobs):
            raise RuntimeError("Scheduler job set changed during prewarm")
        for job_id, timestamp in data["jobs"].items():
            jobs[job_id].modify(next_run_time=dt.datetime.fromisoformat(timestamp) if timestamp else None)

    async def _start_business(self):
        if self.wechat is None:
            self.wechat = await self.prepare_wechat()
        if not await self.wechat.channel.release_ready():
            raise RuntimeError("Agent message lease not confirmed")
        await drain_thread(self.lease.check)
        self._read_only(False)
        self.direct.set_release_frozen(False)
        hold_scheduler_for_slot(False)
        if scheduler_release_hold_requested():
            raise RuntimeError("Unexpected scheduler hold")
        # From here clients may see effects even if the control acknowledgement
        # is lost. Never report an unstarted candidate after this line.
        self.business_started = True
        self.activate(self.wechat)
        self.scheduler.resume()
        if self.scheduler.state != STATE_RUNNING:
            raise RuntimeError("Agent scheduler did not resume")
        self.standby = False

    async def transition(self, action):
        if action == "freeze":
            self.scheduler.pause()
            if self.receipts:
                self.receipts.release_frozen = True
            if self.jobs or self.restored or self.direct.release_counts():
                raise RuntimeError("Agent work entered during freeze")
            if await freeze_channels(**self._channel_args()):
                raise RuntimeError("Channel work entered during freeze")
            self.channels_frozen = True
            await self._assert_idle()
            self.direct.set_release_frozen(True)
            hold_scheduler_for_slot(True)
        elif action == "release":
            if not self.channels_frozen or self.scheduler.state != STATE_PAUSED:
                raise RuntimeError("Incomplete Agent freeze")
            await self._assert_idle()
            self._publish_schedule()
            self._read_only(True)
            await drain_thread(self.lease.release)
            self.business_started = False
        elif action == "reacquire":
            await drain_thread(self.lease.acquire)
            await drain_thread(self.lease.check)
            self.business_started = True
        elif action == "thaw":
            await drain_thread(self.lease.check)
            self._read_only(False)
            hold_scheduler_for_slot(False)
            self.direct.set_release_frozen(False)
            if self.channels_frozen:
                await thaw_channels(wechat=self.wechat)
                self.channels_frozen = False
            if not await self.wechat.channel.release_ready():
                raise RuntimeError("WeChat consumer lease not restored")
            if self.receipts:
                self.receipts.release_frozen = False
            self.business_started = True
            self.scheduler.resume()
        elif action == "promote":
            self._restore_schedule()
            await drain_thread(self.lease.acquire)
            await self._assert_idle()
            self.wechat = await self.prepare_wechat()
        elif action == "activate":
            await self._assert_idle()
            self._handover("activating")
            await self._start_business()
        else:
            raise RuntimeError("Unsupported Agent handover step")
