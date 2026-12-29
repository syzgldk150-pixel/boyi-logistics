"""Resource ownership and recovery, with no live bot or business service."""
import asyncio
import os
from contextlib import AsyncExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import channel_composition
import main
import plugin_composition
from database_composition import AgentLease, open_database
from tests.mysql_migrated_database import database  # noqa: F401


@pytest.mark.parametrize("fail", ["startup", "shutdown", "none"])
def test_lifespan_drains_calls_first_and_completes_every_cleanup(monkeypatch, fail):
    events = []

    async def start(services, calls):
        services.callback(events.append, "pool")
        services.callback(events.append, "broker")

        async def stop_channel():
            events.append("channel")
            if fail == "shutdown":
                raise RuntimeError("shutdown")

        services.push_async_callback(stop_channel)
        calls.callback(events.append, "direct")
        if fail == "startup":
            raise RuntimeError("startup")

    async def run():
        async with main.lifespan(main.app):
            events.append("ready")

    monkeypatch.setattr(main, "_start_agent", start)
    if fail == "none":
        asyncio.run(run())
    else:
        with pytest.raises(RuntimeError, match=fail):
            asyncio.run(run())
    assert events == ([] if fail == "startup" else ["ready"]) + ["direct", "channel", "broker", "pool"]


def test_broker_stops_if_canary_raises(monkeypatch):
    plugin = SimpleNamespace(start=AsyncMock(side_effect=RuntimeError("canary")), stop=AsyncMock())
    for name in ("repair_missing_fixed_automation_routes", "ToolExecutor", "get_account_manager",
                 "production_cursor_secret", "build_production_host_primitive_handler_map"):
        monkeypatch.setattr(plugin_composition, name, Mock(return_value=None))
    monkeypatch.setattr(plugin_composition, "build_production_automation_plugin_runtime", Mock(return_value=plugin))

    async def run():
        async with AsyncExitStack() as stack:
            await plugin_composition.start_plugins(stack, SimpleNamespace(registry=None), None, "test")

    with pytest.raises(RuntimeError, match="canary"):
        asyncio.run(run())
    plugin.stop.assert_awaited_once()


@pytest.mark.parametrize("standby", [None, False, True])
def test_only_standby_builds_with_candidate_preflight(monkeypatch, standby):
    release = None if standby is None else SimpleNamespace(standby=standby, workflow_resource=Mock())
    plugin = SimpleNamespace(start=AsyncMock(), stop=AsyncMock(), composite_catalog=Mock(),
                             runtime_repository=SimpleNamespace(verify_scheduler_only=False))
    builder = Mock(return_value=plugin)
    monkeypatch.setattr(plugin_composition, "build_production_automation_plugin_runtime", builder)
    for name in ("repair_missing_fixed_automation_routes", "ToolExecutor", "get_account_manager",
                 "production_cursor_secret", "build_production_host_primitive_handler_map"):
        monkeypatch.setattr(plugin_composition, name, Mock(return_value=None))

    async def run():
        async with AsyncExitStack() as stack:
            await plugin_composition.start_plugins(stack, Mock(), None, "test", release=release)

    asyncio.run(run())
    assert builder.call_args.kwargs["candidate_preflight"] is bool(standby)
    assert plugin.runtime_repository.verify_scheduler_only is bool(standby)
    plugin.stop.assert_awaited_once()


def test_direct_recovery_checks_lease_and_keeps_guard_until_drained(monkeypatch):
    events = []
    direct = SimpleNamespace(
        startup=AsyncMock(side_effect=lambda: events.append("recover")),
        stop=AsyncMock(side_effect=lambda: events.append("drain")),
        begin_credentials_change=Mock(),
    )
    monkeypatch.setattr(plugin_composition, "DirectPluginInvocationService", Mock(return_value=direct))
    monkeypatch.setattr(plugin_composition, "PluginInvocationRepository", Mock())
    monkeypatch.setattr(plugin_composition, "ResultVerifier", Mock())
    lease = SimpleNamespace(check=lambda: events.append("check"))
    plugin = SimpleNamespace(execution_router=None, runtime_repository=None)
    accounts = SimpleNamespace(
        require_active_binding_descriptor=Mock(),
        set_credentials_change_guard=lambda callback: events.append("guard" if callback else "clear"),
    )

    async def run():
        async with AsyncExitStack() as services, AsyncExitStack() as calls:
            assert await plugin_composition.start_direct(services, calls, None, plugin, accounts, lease) is direct

    asyncio.run(run())
    assert events == ["check", "recover", "guard", "drain", "clear"]


def test_channel_failure_releases_both_channels_and_loop(monkeypatch):
    events = []
    monkeypatch.setattr(channel_composition, "websocket_enabled", lambda: True)
    monkeypatch.setattr(channel_composition, "start_feishu_ws", AsyncMock())
    monkeypatch.setattr(channel_composition, "stop_feishu_ws", AsyncMock(side_effect=lambda: events.append("ws")))
    wechat = SimpleNamespace(start=Mock(side_effect=RuntimeError("channel")),
                             stop=AsyncMock(side_effect=lambda: events.append("wechat")))
    monkeypatch.setattr(channel_composition, "WeChatBotRuntime", Mock(return_value=wechat))

    async def run():
        from feishu.bot import get_agent_core, get_agent_loop
        with pytest.raises(RuntimeError, match="channel"):
            async with AsyncExitStack() as stack:
                await channel_composition.start_channels(stack, object(), SimpleNamespace(unpooled=None), None)
        assert get_agent_core() is get_agent_loop() is None

    asyncio.run(run())
    assert events == ["wechat", "ws"]


def test_lease_loss_requests_shutdown_without_reconnect():
    lease = AgentLease(Mock())
    lease.check = Mock(side_effect=OSError("disconnected"))
    shutdown = Mock()
    asyncio.run(lease.monitor(shutdown, interval=0))
    shutdown.assert_called_once()
    lease.connect.assert_not_called()


@pytest.mark.skipif(
    (os.getenv("RUN_MYSQL_INTEGRATION"), os.getenv("AGENT_DB_HOST"), os.getenv("AGENT_DB_PORT"))
    != ("1", "127.0.0.1", "33330"), reason="isolated MySQL required",
)
def test_exclusive_agent_lease_survives_duplicate_start_and_releases_on_error(database, monkeypatch):
    assert (database.host, database.port) == ("127.0.0.1", 33330)
    monkeypatch.setenv("AGENT_DB_NAME", database.database)
    shutdown = Mock()

    async def run():
        with pytest.raises(RuntimeError, match="startup failed"):
            async with AsyncExitStack() as stack:
                pool, _, owner = await open_database(stack, main._orchestration_connection, shutdown)
                with pytest.raises(RuntimeError, match="exclusive lock"):
                    async with AsyncExitStack() as second:
                        await open_database(second, main._orchestration_connection, shutdown)
                owner.check()
                assert pool.idle_count() > 0
                raise RuntimeError("startup failed")
        assert pool.idle_count() == 0 and not owner.connection.open
        async with AsyncExitStack() as stack:
            _, _, fresh = await open_database(stack, main._orchestration_connection, shutdown)
            fresh.check()

    asyncio.run(run())
    shutdown.assert_not_called()
