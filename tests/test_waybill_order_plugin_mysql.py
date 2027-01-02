"""Signed Console and native Feishu traverse the same installed V2 ZIP and MCP tools."""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
from dataclasses import replace
from hashlib import sha256
import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from agent.automation_plugins.catalog import PluginCatalog
from agent.automation_plugins.developer_v2 import build_service_v2_package
from agent.automation_plugins.capability_proxy_v2 import build_service_v2_capability_handler_map
from agent.automation_plugins.connector_registry import ConnectorRegistry
from agent.orchestration.models import Actor, ActorType
from agent.waybill_order.access import Access
from agent.waybill_order.contract import OrderError
from agent.waybill_order.quotes import QuotePlugin
from shared.automation_plugin_repository import AutomationPluginRepository
from shared.identity_permissions import chat_scope
from tests.direct_invocation_fixture import DirectFixture, direct_repository  # noqa: F401
from tests.test_boyi_mcp_plugin_bridge import _ACCESS
from tests.test_boyi_mcp_quote_mysql import QuoteAccounts
from tests.test_direct_plugin_invocation_mysql import ACTOR, _install
from tests.test_quote_prices_v2_packaged import ACCOUNTS, INPUT, packaged_host
from tests.v32_acceptance.management_fixture import ManagementFixture


def test_unique_quote_instance_does_not_skip_a_malformed_second_candidate():
    repository = AutomationPluginRepository.__new__(AutomationPluginRepository)
    cursor = Mock()
    repository.cursor = lambda: nullcontext(cursor)
    valid = {"automation_id": "first", "plugin_id": "quote_prices_v2", "enabled": 1}
    cursor.fetchall.side_effect = [[], [valid], [valid, {"automation_id": "second"}]]
    assert repository.get_unique_enabled_project("quote_prices_v2") is None
    assert repository.get_unique_enabled_project("quote_prices_v2") == valid
    assert repository.get_unique_enabled_project("quote_prices_v2") is None
    query, params = cursor.execute.call_args.args
    assert "WHERE plugin_id=%s AND enabled=1 LIMIT 2" in query and params == ("quote_prices_v2",)


@pytest.mark.parametrize("candidate", [None, ValueError("bad snapshot"), SimpleNamespace(plugin_id="other")])
def test_quote_lookup_never_falls_back_to_display_catalog(candidate):
    reader = Mock(side_effect=[candidate])
    catalog = PluginCatalog(SimpleNamespace(get_unique_enabled_instance=reader))
    quotes = QuotePlugin(SimpleNamespace(_plugin_catalog=catalog))
    with pytest.raises(OrderError):
        quotes._instance()
    reader.assert_called_once_with("quote_prices_v2")


@pytest.mark.parametrize("previous_version", ["1.0.12", "1.1.0", "1.1.1"])
def test_private_and_console_read_identical_installed_package(direct_repository, monkeypatch, tmp_path, previous_version):  # noqa: F811
    unavailable = set()
    _, fixtures, calls, _, _ = packaged_host(tmp_path, monkeypatch, unavailable=unavailable)
    from tests.test_quote_yunda_v2 import SITE
    fixtures["yunda"].replacements["yunda_address"] = {"info": 1, "data": [{**SITE, "SpecialArea": {}}]}
    upgrade = (tmp_path / "plugin.zip").read_bytes()
    root = Path(__file__).resolve().parents[1]
    folder = root / ".t" / ("orders-" + uuid4().hex[:8])
    # Reconstruct the preceding input and endpoint contracts for ordinary delivery.
    candidate = tmp_path / "previous"
    shutil.copytree(root / "agent/service_v2_plugins/quote_prices_v2", candidate,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    manifest = candidate / "manifest.json"
    legacy = json.loads(manifest.read_text(encoding="utf8"))
    new_version = legacy["version"]
    legacy["version"] = previous_version
    for kind in ("console", "feishu"):
        for field in ("yunda_pieces", "yunda_delivery"):
            del legacy["contributes"][kind][0]["input_schema"]["properties"][field]
    added = {"ronghui_hall", "ronghui_yard_hall", "ronghui_town_tariff"}
    if previous_version != "1.1.1":
        legacy["http_requests"] = [route for route in legacy["http_requests"] if route["name"] not in added]
    if previous_version == "1.0.12":
        for kind in ("console", "feishu"):
            del legacy["contributes"][kind][0]["input_schema"]["properties"]["best_service"]
    manifest.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf8")
    payload = candidate / "payload/main.py"
    payload.write_text(payload.read_text(encoding="utf8").replace(new_version, legacy["version"]), encoding="utf8")
    archive = tmp_path / "previous.zip"
    build_service_v2_package(candidate, archive)
    package = archive.read_bytes()
    connectors = ConnectorRegistry()
    handlers = build_service_v2_capability_handler_map(direct_repository, connector_registry=connectors)
    identity = replace(_ACCESS, console={**_ACCESS.console, "waybill.write": "operate"})

    def for_actor(actor, **_):
        return identity.for_channel("console" if actor.actor_id == "7" else "agent")

    identities = SimpleNamespace(for_actor=for_actor, account=lambda _: identity,
                                 allows=lambda actor, perm, **kw: for_actor(actor).allows(perm))
    with ManagementFixture(connection_factory=direct_repository._connection_factory,
                           runtime_root=folder / "runtime", account_manager=QuoteAccounts(),
                           broker_handlers=handlers, enable_directory_faults=False, connector_registry=connectors) as manager:
        roles = {carrier + "_quote": [account] for carrier, account in ACCOUNTS.items()}
        identity_id = _install(manager, package, account_bindings=roles)
        manager.policy.identity_access = identities

        async def run():
            access = Access(identities, lambda s: Actor(ActorType.FEISHU_USER, s, ("admin",),
                                                      authenticated_by="feishu_admin_binding"))
            console = await access.console({"authenticated_by": "mysql_admin_session", "actor_id": "7", "roles": ["admin"]})
            private = await access.private("ou_fixture", "oc_fixture", source={"message_id": "om_test"})
            quotes = QuotePlugin(manager.policy)
            # Resolve and validate the same installed instance without discovering other projects.
            with monkeypatch.context() as scoped:
                scoped.setattr(manager.catalog._repository, "list_instance_ids",
                               Mock(side_effect=AssertionError("read the full catalog")))
                scoped.setattr(manager.catalog._repository, "prefetch_catalog_instances",
                               Mock(side_effect=AssertionError("prefetched the full catalog")))
                selected, accounts = quotes._instance()
                assert selected.automation_id == identity_id and accounts == ACCOUNTS
            for caller in (console, private):
                result = await quotes.fetch(caller, INPUT, str(uuid4()))
                assert result["accounts"] == ACCOUNTS and not result["volume_defaulted"]
                assert len(result["providers"]) == 3
                for provider in result["providers"]:
                    assert provider["offers"], (caller.channel, provider["name"], provider["error"])
                    assert provider["notices"]
                await quotes.check(result)

            def entry():
                return manager.catalog.require(identity_id)

            def set_enabled(value):
                manager.management.set_enabled(identity_id, enabled=value, request_id=str(uuid4()),
                                               expected_record_version=entry().record_version, actor=ACTOR)
                manager.targets.reconcile_project(identity_id)

            # The same host must survive an update, an exact historical restore and another update.
            assert entry().active_version == legacy["version"]
            fresh = result
            for blob, target, caller in (
                (upgrade, new_version, console), (package, legacy["version"], private), (upgrade, new_version, private),
            ):
                previous = fresh
                manager.management.upgrade(identity_id, blob, request_id=str(uuid4()),
                                           expected_record_version=entry().record_version,
                                           transport_package_sha256=sha256(blob).hexdigest(), actor=ACTOR)
                manager.targets.reconcile_project(identity_id)
                assert entry().active_version == target
                with pytest.raises(OrderError):
                    await quotes.check(previous)
                updates = []

                async def progress(snapshot):
                    updates.extend(snapshot["providers"])

                fresh = await quotes.fetch(caller, INPUT, str(uuid4()), progress=progress)
                if caller.channel == "console":
                    assert sorted(updates, key=lambda p: p["platform"]) == sorted(
                        fresh["providers"], key=lambda p: p["platform"])
                    assert fresh["can_recheck_yunda"]
                    offset = len(calls)
                    args = dict(INPUT, yunda_delivery="派送", yunda_pieces=100)
                    checked = await quotes.fetch(console, args, str(uuid4()), original=fresh)
                    assert checked["pieces"] == 100 and checked["amount"] == "12.39"
                    assert {system for system, _, _ in calls[offset:]} == {"yunda"}
                    with pytest.raises(OrderError):
                        await quotes.fetch(private, args, str(uuid4()), original=fresh)
                    with pytest.raises(OrderError):
                        await quotes.fetch(console, args, str(uuid4()), original=previous)
                    if previous_version == "1.1.1":
                        unavailable.add("best")
                        updates.clear()
                        partial = await quotes.fetch(console, INPUT, str(uuid4()), progress=progress)
                        unavailable.clear()
                        progress_rows = {p["platform"]: p for p in updates}
                        assert progress_rows == {p["platform"]: p for p in partial["providers"]}
                        assert progress_rows["best"]["error"] and not progress_rows["best"]["offers"]
                        assert all(progress_rows[k]["offers"] for k in ("yunda", "ronghui"))
                else:
                    assert not updates
                assert fresh["binding"] != previous["binding"] and fresh["accounts"] == result["accounts"]
                assert all(p["offers"] and p["notices"] for p in fresh["providers"])
            set_enabled(False)
            with pytest.raises(OrderError):
                await quotes.fetch(private, INPUT, str(uuid4()))
            set_enabled(True)
            assert all(p["offers"] for p in (await quotes.fetch(private, INPUT, str(uuid4())))["providers"])
            set_enabled(False)
            manager.management.uninstall(identity_id, request_id=str(uuid4()), actor=ACTOR,
                                         current_version=new_version, expected_record_version=entry().record_version)
            with pytest.raises(OrderError):
                await quotes.check(fresh)
            with pytest.raises(OrderError):
                await quotes.fetch(console, INPUT, str(uuid4()))

        with DirectFixture(manager, directory=folder / "ipc"), chat_scope("private"):
            asyncio.run(run())
