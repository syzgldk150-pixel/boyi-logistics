"""Order intake -> private MCP -> installed three-carrier ZIP -> verified comparison.

Only the profile and carrier transport are synthetic. No platform connection or browser.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
import secrets
from types import SimpleNamespace
from uuid import uuid4

from mcp.shared.memory import create_connected_server_and_client_session as connect

from agent.automation_plugins.capability_proxy_v2 import build_service_v2_capability_handler_map
from agent.automation_plugins.connector_registry import ConnectorRegistry
from agent.boyi_mcp import plugin_gate, quote_live
from agent.boyi_mcp.client_controls import Controls
from scripts import boyi_mcp_assistant as desk
from tests.direct_invocation_fixture import DirectFixture, direct_repository  # noqa: F401
from tests.test_boyi_mcp_batch import _session
from tests.test_boyi_mcp_plugin_bridge import _ACCESS
from tests.test_boyi_mcp_server import _app, _grant
from tests.test_direct_plugin_invocation_mysql import _install
from tests.test_quote_prices_v2_packaged import ACCOUNTS, INPUT, packaged_host
from tests.v32_acceptance.management_fixture import ManagementFixture


class QuoteAccounts:
    def list_accounts(self, **filters):
        return [{"account_id": account, "system": platform, "is_active": True, "label": platform,
                 "account_purpose": "general", "session_profile": "fixture-" + platform}
                for platform, account in ACCOUNTS.items()]

    def require_active_binding_descriptor(self, account_id):
        return next(row for row in self.list_accounts() if row["account_id"] == account_id)


def test_desktop_estimate_uses_pinned_installed_quote_package(direct_repository, monkeypatch, tmp_path):  # noqa: F811
    _, _, reads, *_ = packaged_host(tmp_path, monkeypatch)
    package = (tmp_path / "plugin.zip").read_bytes()
    folder = Path(__file__).resolve().parents[1] / ".t" / ("mcpq-" + uuid4().hex[:8])
    factory = direct_repository._connection_factory
    connectors = ConnectorRegistry()
    handlers = build_service_v2_capability_handler_map(direct_repository, connector_registry=connectors)
    with ManagementFixture(connection_factory=factory, runtime_root=folder / "runtime", account_manager=QuoteAccounts(),
                           broker_handlers=handlers, enable_directory_faults=False, connector_registry=connectors) as manager:
        roles = {carrier + "_quote": [account] for carrier, account in ACCOUNTS.items()}
        instance = _install(manager, package, account_bindings=roles)
        manager.policy.identity_access = SimpleNamespace(account=lambda user: _ACCESS if user == 7 else None)
        entry = manager.catalog.require(instance)
        key = secrets.token_urlsafe(32)
        grant = {**_grant(key), "client_id": "estimates", "platforms": sorted(ACCOUNTS), "tools": [quote_live.NAME],
                 "projects": [{"instance": instance, "plugin": plugin_gate.QUOTE, "packages": [entry.package_sha256]}]}
        with DirectFixture(manager, directory=folder / "ipc") as runtime:
            app = _app(key, binding=grant, plugin_policy=manager.policy, client_controls=Controls(factory))
            app.state.access = _ACCESS

            async def run():
                async with _session(app, key) as private, desk.assistant(private) as host, connect(host) as client:
                    tools = (await client.list_tools()).tools
                    assert [s.name for s in tools] == [desk.PREPARE] and tools[0].annotations.readOnlyHint
                    message = (f"收件人：测试甲 13800000000 {INPUT['address']}\n"
                               f"货名：测试货物 2箱 {INPUT['weight']}公斤 {INPUT['volume']}方")
                    request = {"orders": [{"order_id": str(uuid4()), "message": message}]}
                    result = await client.call_tool(desk.PREPARE, request)
                    assert not result.isError and not result.meta and not result.structuredContent["issued_by_agent"]
                    assert all(v not in str(result) for v in ("测试甲", "13800000000", INPUT["address"]))
                    [item] = result.structuredContent["items"]
                    assert item["status"] == "quotes_only", (item["step"], item.get("reason"))
                    quotes = item["estimates"]
                    assert quotes["status"] == "quoted" and {p["platform"] for p in quotes["providers"]} == set(ACCOUNTS)
                    assert len(quotes["comparisons"]) == 2
                    assert all(not group["missing_platforms"] for group in quotes["comparisons"])
                    return quotes["invocation_id"]

            invocation_id = asyncio.run(run())
            row = runtime.service.repository.get(invocation_id)
            assert row["source"] == "mcp" and row["automation_id"] == instance and row["status"] == "COMPLETED"
            assert row["result_json"]["meta"]["write_outcome"] == "NOT_APPLIED"
            assert {name for name, _, _ in reads} == set(ACCOUNTS) and not runtime.broker_errors
