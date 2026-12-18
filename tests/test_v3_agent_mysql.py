"""Real MySQL 8 lock transfers and prewarm boundaries. Never select a production target."""
import asyncio
import os
from contextlib import AsyncExitStack
from types import SimpleNamespace

import pymysql
import pytest

import main
from agent.memory import Memory
from agent.release_safety import configuration_snapshot, durable_blockers
from database_composition import AgentLease, open_database
from tests.mysql_migrated_database import database  # noqa: F401

pytestmark = pytest.mark.skipif(
    (os.getenv("RUN_MYSQL_INTEGRATION"), os.getenv("AGENT_DB_HOST"), os.getenv("AGENT_DB_PORT"))
    != ("1", "127.0.0.1", "33330"), reason="isolated MySQL required",
)


def test_read_only_candidate_and_100_confirmed_ownership_transfers(database, monkeypatch):
    assert (database.host, database.port) == ("127.0.0.1", 33330)
    monkeypatch.setenv("AGENT_DB_NAME", database.database)
    accounts = SimpleNamespace(list_accounts=lambda **kwargs: [])

    def fail():
        pytest.fail("Lease owner lost")

    async def run():
        async with AsyncExitStack() as stack:
            active_pool, _, owner = await open_database(stack, main._orchestration_connection, fail, standby=False)
            pool, repo, candidate = await open_database(stack, main._orchestration_connection, fail, standby=True)
            owner.check()
            proof = owner.evidence(active_pool)
            assert proof["owns_lock"] and proof["session_id"] == proof["owner_id"]
            assert candidate.evidence(pool) == dict(owns_lock=False, owner_id=proof["owner_id"], session_id=None)
            candidate._monitor_owner()
            assert candidate.suspended
            with pytest.raises(RuntimeError, match="exclusive lock"):
                candidate.acquire()
            owner.check()
            memory = Memory()
            memory.release_read_only = True
            memory.init()
            for factory in (pool, pool.unpooled, memory.connection_factory):
                with factory() as connection, connection.cursor() as cursor:
                    for _ in range(2):
                        with pytest.raises(pymysql.MySQLError) as failure:
                            cursor.execute("UPDATE scheduled_tasks SET enabled=FALSE WHERE 1=0")
                        assert failure.value.args[0] == 1792
                        connection.rollback()
            before = configuration_snapshot(pool, accounts)
            assert len(before) == 64 and not durable_blockers(pool)
            with repo.unit_of_work() as uow:
                evidence = uow.automation_plugins.set_project_dependency_scheduler_gate(
                    "v3_missing", dependency_ready=False, verify_only=True)
                assert evidence["task_count"] == 0
            with active_pool() as conn, conn.cursor() as cursor:
                cursor.execute("UPDATE workflow_resources SET configuration_version=configuration_version+1 LIMIT 1")
                assert cursor.rowcount == 1
                conn.commit()
            assert before != configuration_snapshot(pool, accounts)
            for _ in range(100):
                owner.release()
                owner._monitor_owner()
                assert owner.evidence(active_pool)["owner_id"] is None
                candidate.acquire()
                candidate.check()
                with pytest.raises(RuntimeError, match="exclusive lock"):
                    owner.acquire()
                candidate.check()
                owner, candidate = candidate, owner
            owner.check()
            assert candidate.suspended
            pool.set_read_only(False)
            with pool() as conn, conn.cursor() as cursor:
                cursor.execute("SELECT @@session.transaction_read_only AS read_only")
                assert cursor.fetchone()["read_only"] == 0
            assert isinstance(owner, AgentLease)

    asyncio.run(run())


def test_real_candidate_lifespan_uses_read_only_preparation(database, monkeypatch):
    """Build the actual plugin broker, scheduler and application graph against the migrated schema."""
    import json
    import secrets
    from datetime import datetime, timedelta, timezone
    import tempfile
    from pathlib import Path
    from unittest.mock import AsyncMock, Mock

    import plugin_composition
    from agent.automation_plugins.direct_invocation import DirectPluginInvocationService
    from agent.automation_plugins.production import CURSOR_SECRET_ENV
    from agent.release_timing import MeasuredConnection
    from agent.scheduler import scheduler_runtime_status
    from agent.wechat_bot.channel import WeChatChannelRuntime, WeChatConsumerLease
    from feishu import bot
    from shared.release_slot import SlotIdentity, slot_request

    assert (database.host, database.port) == ("127.0.0.1", 33330)
    monkeypatch.setenv("AGENT_DB_NAME", database.database)
    root = Path(__file__).resolve().parents[1] / ".task_tmp" / "v3" / "agent"
    root.mkdir(parents=True, exist_ok=True)
    sha = "f" * 40
    monkeypatch.setattr(main, "load_agent_environment", lambda: None)
    monkeypatch.setattr(main, "setup_logging", lambda: None)
    monkeypatch.setattr(main.read_metrics, "start_writer", lambda *_: None)
    monkeypatch.setattr(main, "build_receipt_share_runtime", lambda **_: None)
    accounts = SimpleNamespace(list_accounts=lambda **kw: [], require_active_binding_descriptor=Mock(),
                               set_credentials_change_guard=Mock())
    monkeypatch.setattr(main, "get_account_manager", lambda: accounts)
    monkeypatch.setattr(plugin_composition, "get_account_manager", lambda: accounts)
    monkeypatch.setattr(main, "get_session_broker", lambda: SimpleNamespace(health_snapshot=lambda: {}))
    for name in ("AGENT_INTERNAL_API_TOKEN", "CONSOLE_AGENT_SIGNING_SECRET", CURSOR_SECRET_ENV):
        monkeypatch.setenv(name, secrets.token_hex(32))
    monkeypatch.setattr(bot, "websocket_delivery_unverified", lambda: False)
    monkeypatch.setattr(main, "_start_background", Mock())
    start_consumer = Mock()

    async def prepare_channel(stack, runtime, pool, identities, *, prepare_only, candidate, agent_lease):
        assert agent_lease is main.app.state.release.lease
        assert prepare_only and candidate
        channel = WeChatChannelRuntime(
            devices=SimpleNamespace(active_devices=lambda: []),
            tokens=SimpleNamespace(receipts=SimpleNamespace(outstanding=lambda: 0), device_ids=lambda **kw: []),
            client=Mock(), lease=WeChatConsumerLease(pool.unpooled), deliver=AsyncMock())
        stack.push_async_callback(channel.stop)
        assert await channel.prepare_for_activation()
        return SimpleNamespace(channel=channel, start=start_consumer,
                               service=SimpleNamespace(release_pending_count=lambda: 0))

    start_channel = AsyncMock(side_effect=prepare_channel)
    no_recovery = AsyncMock(side_effect=AssertionError("candidate ran recovery"))
    monkeypatch.setattr(main, "start_channels", start_channel)
    monkeypatch.setattr(DirectPluginInvocationService, "startup", no_recovery)
    real_query = MeasuredConnection.query
    writes = []

    def audit_query(self, query, *args, **kwargs):
        sql = query.decode() if isinstance(query, bytes) else query
        verb = sql.strip().split()[0].upper()
        if verb in {"INSERT", "DELETE", "UPDATE", "REPLACE", "ALTER", "DROP", "CREATE", "TRUNCATE"}:
            writes.append(verb)
            raise AssertionError("candidate attempted DML or DDL")
        return real_query(self, query, *args, **kwargs)

    monkeypatch.setattr(MeasuredConnection, "query", audit_query)

    async def inspect():
        async with main.lifespan(main.app):
            release = main.app.state.release
            assert release.standby and release.pool.read_only and release.lease.suspended
            assert not release.control.accepting
            assert not release.business_started
            assert scheduler_runtime_status()["state"] == "paused"
            assert scheduler_runtime_status()["release_hold"]
            assert (await main.health())["release_sha"] == sha
            assert main._internal_health_payload()["direct_invocations"]["active_count"] == 0
            assert (await release.evidence())["session_id"] is None
            start_channel.assert_not_called()
            identity = release.identity
            old = SlotIdentity("agent", "A", "e" * 40, "active", identity.root, 8)
            journal = dict(phase="transferring", epoch=identity.epoch,
                           old=dict(agent=old.target()), new=dict(agent=identity.target()))
            (identity.root / "handover.json").write_text(json.dumps(journal), encoding="utf-8")
            next_run = datetime.now(timezone.utc) + timedelta(hours=1)
            schedule = dict(old=old.target(), new=identity.target(), channel_modes=0,
                            jobs={job.id: next_run.isoformat() for job in release.scheduler.get_jobs()})
            (identity.root / "agent-schedule-cutover.json").write_text(json.dumps(schedule), encoding="utf-8")
            status = await asyncio.to_thread(slot_request, identity)
            assert not status["blockers"]
            prepared = await asyncio.to_thread(slot_request, identity, "promote", previous=status)
            assert prepared["state"] == "prepared" and not prepared["accepting"]
            assert prepared["evidence"]["owns_lock"] and prepared["evidence"]["wechat_ready"]
            assert not prepared["evidence"]["business_started"]
            start_consumer.assert_not_called()
            assert release.pool.read_only and not writes
            journal["phase"] = "activating"
            journal["activation_attempts"] = ["agent"]
            (identity.root / "handover.json").write_text(json.dumps(journal), encoding="utf-8")
            active = await asyncio.to_thread(slot_request, identity, "activate", previous=prepared)
            assert active["accepting"] and active["evidence"]["business_started"]
            assert scheduler_runtime_status()["state"] == "running"
            assert not scheduler_runtime_status()["release_hold"]
            start_consumer.assert_called_once()
            # A subsequent handover fails on the other side. The original
            # live instance must resume without replaying any startup work.
            successor = SlotIdentity("agent", "A", "a" * 40, "candidate", identity.root, 10)
            frozen = await asyncio.to_thread(slot_request, identity, "freeze", previous=active)
            assert frozen["state"] == "frozen" and not frozen["evidence"]["wechat_ready"]
            journal = dict(phase="releasing", epoch=successor.epoch,
                           old=dict(agent=identity.target()), new=dict(agent=successor.target()))
            (identity.root / "handover.json").write_text(json.dumps(journal), encoding="utf-8")
            released = await asyncio.to_thread(slot_request, identity, "release", previous=frozen)
            assert released["state"] == "released" and released["evidence"]["owner_id"] is None
            assert release.pool.read_only and not release.control.accepting
            journal["phase"] = "aborting"
            (identity.root / "handover.json").write_text(json.dumps(journal), encoding="utf-8")
            restored = await asyncio.to_thread(slot_request, identity, "reacquire", previous=released)
            assert restored["evidence"]["owns_lock"] and not restored["accepting"]
            thawed = await asyncio.to_thread(slot_request, identity, "thaw", previous=restored)
            assert thawed["accepting"] and thawed["evidence"]["wechat_ready"]
            assert scheduler_runtime_status()["state"] == "running" and not release.pool.read_only
            start_consumer.assert_called_once()
        no_recovery.assert_not_called()
        start_channel.assert_awaited_once()
        assert not writes

    with tempfile.TemporaryDirectory(dir=root) as directory:
        for key, value in {
            "BOYI_RELEASE_SLOT": "B", "BOYI_RELEASE_ROLE": "candidate", "BOYI_RELEASE_EPOCH": "9",
            "BOYI_RELEASE_CONTROL_DIR": directory, "BOYI_RELEASE_SHA": sha, "AGENT_RELEASE_SHA": sha,
            "BOYI_AUTOMATION_PLUGIN_RELEASE_SHA": sha, "BOYI_AUTOMATION_PLUGIN_ROOT": directory,
            "AGENT_PENDING_STATE_FILE": str(Path(directory) / "pending.json"),
        }.items():
            monkeypatch.setenv(key, value)
        asyncio.run(inspect())
