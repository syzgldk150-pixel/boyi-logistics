"""The same ZIP used by Console goes through private MCP, Direct and a loopback carrier."""
from __future__ import annotations

import asyncio
from pathlib import Path
import secrets
from uuid import uuid4

from agent.automation_plugins.arrival_connectors_v2 import build_arrival_connectors
from agent.automation_plugins.connector_registry import ConnectorRegistry
from agent.automation_plugins.scan_connectors_v2 import build_scan_connectors
from agent.boyi_mcp import dispatch_scan as scan, plugin_gate
from agent.boyi_mcp.client_controls import Controls
from plugin_core_adapters.host_primitives import build_production_host_primitive_handler_map
from scripts.boyi_mcp_day_sources import Client
from shared.identity_repository import IdentityRepository
from tests.direct_invocation_fixture import DirectFixture, direct_repository  # noqa: F401
from tests.test_boyi_mcp_batch import _session
from tests.test_boyi_mcp_plugin_bridge import _ACCESS
from tests.test_boyi_mcp_server import _app, _grant
from tests.v32_acceptance.daily_protocol import CHILD_CODE, DailyAccounts, DailyProtocol
from tests.v32_acceptance.daily_scan import setup_scan
from tests.v32_acceptance.management_fixture import ManagementFixture
from tests.v32_acceptance.service_v2_artifacts import build_artifact


def test_dispatch_uses_real_console_package_and_consumes_once(direct_repository, monkeypatch):  # noqa: F811
    folder = Path(__file__).resolve().parents[1] / ".t" / ("mcps-" + uuid4().hex[:7])
    folder.mkdir(parents=True)
    artifact = build_artifact(plugin_gate.SCAN, folder / "artifacts")
    factory, accounts = direct_repository._connection_factory, DailyAccounts()
    with DailyProtocol() as boundary, boundary.authentication_boundaries():
        handlers = build_production_host_primitive_handler_map(
            cursor_secret=secrets.token_bytes(32), account_manager=accounts, capability_authorizer=boundary.authorize)
        connectors = ConnectorRegistry((*build_scan_connectors(handlers), *build_arrival_connectors(handlers)))
        with ManagementFixture(
                connection_factory=factory, runtime_root=folder / "runtime", account_manager=accounts,
                broker_handlers=handlers, enable_directory_faults=False,
                resource_provider=boundary.resource_loader, connector_registry=connectors) as manager:
            instance = setup_scan(manager, artifact)
            manager.policy.identity_access = IdentityRepository(factory)
            monkeypatch.setattr(manager.policy.identity_access, "account", lambda user: _ACCESS if user == 7 else None)
            entry = manager.catalog.require(instance)
            key = secrets.token_urlsafe(32)
            grant = {**_grant(key), "client_id": "dispatch-test", "platforms": ["ronghui"], "tools": sorted(scan.NAMES),
                     "projects": [{"instance": instance, "plugin": plugin_gate.SCAN, "packages": [entry.package_sha256]}]}
            with DirectFixture(manager, directory=folder / "ipc", saved_resource_provider=boundary.resource_loader) as runtime:
                app = _app(key, binding=grant, plugin_policy=manager.policy, client_controls=Controls(factory))
                app.state.access = _ACCESS
                endpoint = app.state.boyi_mcp
                visible = endpoint.client_controls.overview(endpoint)["clients"]
                assert len(visible) == 1 and visible[0]["projects"] == [
                    {"plugin": plugin_gate.SCAN, "instance": instance, "state": "matched"}]
                assert set(visible[0]["write_tools"]) == {scan.WRITE}

                async def run():
                    async with _session(app, key) as session:
                        client = Client(session)
                        await client.load()
                        assert set(client.tools) == scan.NAMES
                        preview = await client.request(scan.PREVIEW, {"platform": "ronghui"})
                        assert preview["status"] == "preview" and preview["candidates"] == 1
                        assert not boundary.ledger
                        target = {"platform": "ronghui", "preview_id": preview["preview_id"]}
                        result = await client.request(scan.WRITE, target, write=True)
                        assert result["status"] == "verified" and result["scanned"] == 1
                        for name in (scan.STATUS, scan.WRITE):
                            check = await client.request(name, target, write=name == scan.WRITE)
                            assert check["status"] == "verified" and check["scanned"] == 1
                        from mcp.shared.memory import create_connected_server_and_client_session as connect
                        from scripts import boyi_mcp_assistant as ui

                        async with ui.assistant(session) as host, connect(host) as desk:
                            receipt = await desk.call_tool(ui.CHECK, {"kind": "dispatch", **target})
                            assert not receipt.isError and receipt.structuredContent["lookup_only"]
                            assert receipt.structuredContent["status"] == "verified"
                            assert receipt.structuredContent["scanned"] == 1
                        return target["preview_id"]

                original = asyncio.run(run())
                assert [r["BILL_CODE"] for r in boundary.ledger] == [CHILD_CODE]
                repository = runtime.service.repository
                preview = repository.get(original)
                completed = repository.get(preview["preview_consumed_by"])
                assert preview["source"] == completed["source"] == "mcp"
                assert preview["actor_id"] == completed["actor_id"] and completed["status"] == "COMPLETED"
                assert completed["preview_invocation_id"] == original
