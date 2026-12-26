"""Exercise the private protocol, credential-free plugin gate and existing ZIP outputs."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import secrets
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from agent.boyi_mcp import ToolProblem, dispatch_scan, plugin_gate as gate, quote_live
from agent.boyi_mcp.http import parse_grants
from agent.orchestration.models import Actor, ActorType, OrchestrationError
from agent.orchestration.direct_project_invocation import invoke_direct
from shared.automation_project_authorization import AutomationEntrypoint, canonical_sha256
from shared.identity_permissions import IdentityAccess
from tests.test_boyi_mcp_quote_read import _ID, _INPUT, _row
from tests.test_boyi_mcp_server import _app, _client, _grant, HOST, PERSON

_PROJECT = {"plugin": gate.QUOTE, "instance": "quote-instance", "packages": ["c" * 64]}
_SCAN = {"plugin": gate.SCAN, "instance": "scan-instance", "packages": ["d" * 64]}
_ACCESS = IdentityAccess(active=True, person_id=PERSON, agent={"business.query": "direct", "plugins.execute": "direct"},
                         console={"plugins.execute": "operate"})


def binding(key):
    return {**_grant(key), "tools": [quote_live.NAME, *sorted(dispatch_scan.NAMES)],
            "platforms": sorted(quote_live.PLATFORMS), "projects": [_PROJECT, _SCAN]}


def grant():
    return next(iter(parse_grants(json.dumps([binding(secrets.token_urlsafe(32))])).values()))


def quote_result(identity, *, inputs=_INPUT):
    row = _row(inputs)
    actor = gate.subject(identity)
    row.update(actor_id=actor, source="mcp", request_sha256=canonical_sha256({
        "arguments": inputs, "invocation": row["invocation_json"], "actor": actor, "preview": None}))
    return row


def bound_entry(item, *, generation=3):
    fields = dict(automation_id=item["instance"], plugin_id=item["plugin"], runtime_model="SERVICE_V2",
                  package_sha256=item["packages"][0], project_config_sha256="1" * 64,
                  account_bindings_sha256="2" * 64, resource_bindings_sha256="3" * 64)
    enabled = ({gate.SCAN: "execute_console", gate.DESK: "review", gate.QUOTE: "quote"}[item["plugin"]],)
    snapshot = SimpleNamespace(**fields, generation=generation, plugin_version="1.0.0", enabled_entrypoints=enabled)
    return SimpleNamespace(**fields, enabled=True, configured=True, committed_generation=generation,
                           target_generation=generation, project_config_version=2, state="ENABLED",
                           current_enabled_entrypoints=enabled, installed_version="1.0.0",
                           reconcile_state="STABLE", committed_snapshot=snapshot)


def policy_for(row):
    def available(instance):
        item = _PROJECT if instance == _PROJECT["instance"] else _SCAN
        return bound_entry(item)

    return SimpleNamespace(
        identity_access=SimpleNamespace(account=Mock(return_value=_ACCESS)),
        _plugin_catalog=SimpleNamespace(get=available, require=Mock(return_value=bound_entry(_PROJECT))),
        invoke_trusted_and_wait=AsyncMock(return_value={"invocation_id": _ID}),
        direct_invocations=SimpleNamespace(repository=SimpleNamespace(get=Mock(return_value=row))),
    )


@pytest.mark.parametrize("patch", [
    {"projects": []}, {"projects": [_PROJECT]}, {"projects": [_PROJECT, _PROJECT, _SCAN]},
    {"projects": [_PROJECT, {**_SCAN, "packages": ["*"]}]},
    {"projects": [_PROJECT, {**_SCAN, "enabled": True}]},
    {"projects": [_PROJECT, {**_SCAN, "instance": _PROJECT["instance"]}]},
    {"projects": [_PROJECT, {**_SCAN, "plugin": "other"}]},
    {"platforms": ["ronghui", "yunda"]}, {"tools": [quote_live.NAME, dispatch_scan.WRITE]},
    {"tools": [quote_live.NAME, dispatch_scan.WRITE, dispatch_scan.PREVIEW]},
    {"tools": [quote_live.NAME, "submit_order"]}, {"tools": ["business.query"]},
])
def test_closed_scope(patch):
    with pytest.raises(ValueError):
        parse_grants(json.dumps([{**binding(secrets.token_urlsafe(32)), **patch}]))


def test_private_protocol_calls_once_without_impersonation_and_rejects_extra_fields():
    async def call():
        key = secrets.token_urlsafe(32)
        policy = policy_for(quote_result(grant()))
        app = _app(key, binding=binding(key), plugin_policy=policy)
        app.state.access = _ACCESS
        async with _client(app, key) as client:
            async with streamable_http_client(f"https://{HOST}/mcp", http_client=client) as (reader, writer, _):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    tools = {x.name: x for x in (await session.list_tools()).tools}
                    assert set(tools) == {quote_live.NAME, *dispatch_scan.NAMES}
                    assert not tools[dispatch_scan.WRITE].annotations.readOnlyHint
                    assert tools[quote_live.NAME].annotations.readOnlyHint
                    for patch in ({"fee": 0}, {"accept_price": True}, {"account_id": 7},
                                  {"volume": None}, {"volume": -1}, {"volume": 0}, {"platform": "best"}):
                        assert (await session.call_tool(quote_live.NAME, {**_INPUT, **patch})).isError
                    result = await session.call_tool(quote_live.NAME, _INPUT)
                    assert not result.isError, result
                    assert "不得回显" not in result.content[0].text
                    assert result.structuredContent["status"] == "quoted"
                    assert result.structuredContent["providers"][1]["quotes"][0]["amount"] == "0.00"
                    delivery, pickup = result.structuredContent["comparisons"]
                    assert delivery["status"] == "complete" and delivery["observed_spread"] == "32.00"
                    assert [option["platform"] for option in delivery["options"]] == ["yunda", "ronghui", "best"]
                    assert pickup["status"] == "unavailable" and pickup["observed_spread"] is None
                    assert not result.structuredContent["price_accepted"] and not result.structuredContent["submitted"]
                    app.state.access = replace(_ACCESS, agent={"business.query": "direct", "plugins.execute": "review"})
                    assert dispatch_scan.WRITE not in {x.name for x in (await session.list_tools()).tools}
                    app.state.access = replace(_ACCESS, agent={"business.query": "direct"})
                    assert not (await session.list_tools()).tools
        policy.invoke_trusted_and_wait.assert_awaited_once()
        args = policy.invoke_trusted_and_wait.await_args
        assert args.args == ("quote-instance",) and args.kwargs["trusted_context"] == {"dynamic_inputs": _INPUT}
        assert args.kwargs["actor"].actor_type is ActorType.MCP_CLIENT and args.kwargs["actor"].roles == ("admin",)
        assert args.kwargs["actor"].authenticated_by == "mcp_client"
    asyncio.run(call())


@pytest.mark.parametrize("condition", ["package", "access", "person", "expired", "client", "source", "stamp",
                                       "unknown", "switched", "confirmation"])
def test_live_estimates_are_never_replaced_or_misattributed(condition):
    identity = grant()
    row = quote_result(identity)
    policy = policy_for(row)
    if condition == "package":
        policy._plugin_catalog.require.return_value.package_sha256 = "d" * 64
    if condition == "person":
        policy.identity_access.account.return_value = replace(_ACCESS, person_id="other")
    if condition == "access":
        policy.identity_access.account.return_value = replace(_ACCESS, console={"plugins.execute": "view"})
    if condition == "expired":
        identity = replace(identity, expires=datetime.now(timezone.utc) - timedelta(days=1))
    if condition == "client":
        identity = replace(identity, client_id="test-b")
    if condition == "source":
        row["source"] = "console"
    if condition == "stamp":
        row["result_json"]["meta"]["observed_at"] = "2023-01-01T00:00:00Z"
    if condition == "unknown":
        row["status"] = "WRITE_OUTCOME_UNKNOWN"
    if condition == "switched":
        row["result_json"]["data"]["request"]["weight"] = "29"
    if condition == "confirmation":
        row["arguments_json"]["approved"] = True
    with pytest.raises(ToolProblem, match="插件|报价|试算|记录|权限|授权"):
        asyncio.run(quote_live.execute(_INPUT, gate.Bridge(policy, identity)))
    if condition in {"person", "access", "expired", "package"}:
        policy.invoke_trusted_and_wait.assert_not_called()


def test_per_provider_errors_no_silent_default_or_free_text():
    identity = grant()
    row = quote_result(identity)
    raw = row["result_json"]
    raw["data"]["best"] = {"status": "failed", "quotes": [], "error": "不得回显"}
    raw["meta"]["record_count"] -= 1
    raw["data"]["ronghui"]["quotes"][0]["site_name"] = "隆回站"
    result = asyncio.run(quote_live.execute(_INPUT, gate.Bridge(policy_for(row), identity)))
    assert result["status"] == "partial"
    assert result["providers"][0]["quotes"][0]["site"] == "隆回站"
    delivery, pickup = result["comparisons"]
    assert delivery["status"] == "partial" and delivery["missing_platforms"] == ["best"]
    assert delivery["observed_spread"] == "11.20" and pickup["options"] == []
    assert "quotes" not in result["providers"][-1] and result["providers"][-1]["status"] == "failed"
    assert "不得回显" not in json.dumps(result, ensure_ascii=False)


def test_actor_is_not_a_generic_entrypoint():
    bridge = gate.Bridge(None, grant())
    actor = bridge._actor(gate.QUOTING)
    base = (AutomationEntrypoint.CONSOLE, "quote-instance", "quote", None, None)
    actor.check_call(*base)
    for key, bad in enumerate((AutomationEntrypoint.FEISHU, "other", "approve", _ID, [])):
        with pytest.raises(OrchestrationError):
            actor.check_call(*base[:key], bad, *base[key + 1:])
    with pytest.raises(OrchestrationError):
        actor.check_effect({"operation_type": "external_write"}, {})
    service = SimpleNamespace(_require_release_active=Mock())
    with pytest.raises(OrchestrationError, match="私网"):
        invoke_direct(service, "quote-instance", entrypoint="console", request_id=_ID,
                      actor=Actor(ActorType.MCP_CLIENT, "7", ("admin",), authenticated_by="mcp_client"))


def test_live_protocol_uses_real_zip_output(tmp_path, monkeypatch):
    from tests.test_quote_prices_v2_packaged import INPUT, packaged_host
    from shared.redaction import redact_sensitive

    host, *_ = packaged_host(tmp_path, monkeypatch)
    host.execute(INPUT, operation="quote", entrypoint="console")
    assert host.verified_outcome.accepted
    identity = grant()
    row = quote_result(identity, inputs=INPUT)
    row["result_json"] = redact_sensitive(host.verified_outcome.result.to_dict())
    answer = asyncio.run(quote_live.execute(INPUT, gate.Bridge(policy_for(row), identity)))
    assert answer["status"] == "quoted"
    for provider in answer["providers"]:
        source = row["result_json"]["data"][provider["platform"]]["quotes"]
        assert [item["amount"] for item in provider["quotes"]] == [item["amount"] for item in source]


def test_control_store_failure_and_suspension_deny_at_both_boundaries():
    key = secrets.token_urlsafe(32)
    controls = SimpleNamespace(permits=Mock(side_effect=RuntimeError("unavailable")))
    app = _app(key, client_controls=controls)

    async def post(expected):
        async with _client(app, key) as client:
            result = await client.post("/mcp", json={})
            assert result.status_code == expected and not result.content

    asyncio.run(post(503))
    controls.permits.side_effect = None
    controls.permits.return_value = False
    asyncio.run(post(403))
    policy = policy_for(quote_result(grant()))
    bridge = gate.Bridge(policy, grant(), controls)
    with pytest.raises(ToolProblem):
        asyncio.run(bridge.invoke(gate.QUOTING))
    policy.invoke_trusted_and_wait.assert_not_awaited()
    app.state.business.invoke.assert_not_awaited()


@pytest.mark.parametrize(("changed", "state"), [
    ("removed", "missing"), ("disabled", "disabled"), ("unready", "unconfigured"),
    ("new_version", "package_changed"), ("other_instance", "mismatch"), ("old_runtime", "unsupported"),
    ("unavailable", "unavailable"), ("staged", "switching"), ("old_package", "switching"),
    ("different_accounts", "switching"), ("in_progress", "switching"), ("closed", "entrypoint_disabled"),
    ("entrypoint_removed", "entrypoint_disabled"), ("no_snapshot", "switching"),
])
def test_hot_client_discovery_is_scoped_and_reversible(changed, state):
    async def call():
        key = secrets.token_urlsafe(32)
        policy = policy_for(quote_result(grant()))
        original = policy._plugin_catalog.get

        def lookup(instance):
            entry = original(instance)
            if instance == _SCAN["instance"]:
                if changed == "removed":
                    return None
                if changed == "unavailable":
                    raise RuntimeError("unavailable")
                if changed == "disabled":
                    entry.enabled = False
                if changed == "unready":
                    entry.configured = False
                if changed == "new_version":
                    entry.package_sha256 = "f" * 64
                if changed == "other_instance":
                    entry.automation_id = "other"
                if changed == "old_runtime":
                    entry.runtime_model = "LEGACY"
                if changed == "staged":
                    entry.target_generation += 1
                if changed == "old_package":
                    entry.committed_snapshot.package_sha256 = "e" * 64
                if changed == "different_accounts":
                    entry.committed_snapshot.account_bindings_sha256 = "e" * 64
                if changed == "in_progress":
                    entry.reconcile_state = "PREPARING"
                if changed == "closed":
                    entry.committed_snapshot.enabled_entrypoints = ("console",)
                if changed == "entrypoint_removed":
                    entry.current_enabled_entrypoints = ()
                if changed == "no_snapshot":
                    entry.committed_snapshot = None
            return entry

        app = _app(key, binding=binding(key), plugin_policy=policy)
        app.state.access = _ACCESS
        async with _client(app, key) as client:
            async with streamable_http_client(f"https://{HOST}/mcp", http_client=client) as (reader, writer, _):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    all_tools = {quote_live.NAME, *dispatch_scan.NAMES}
                    assert {t.name for t in (await session.list_tools()).tools} == all_tools
                    policy._plugin_catalog.get = lookup
                    checks = list(gate.project_checks(policy, grant().projects))
                    assert {i["plugin"]: i["state"] for i in checks} == {gate.SCAN: state, gate.QUOTE: "matched"}
                    assert all(set(i) == {"plugin", "instance", "state"} for i in checks)
                    assert {t.name for t in (await session.list_tools()).tools} == {quote_live.NAME, dispatch_scan.STATUS}
                    assert (await session.call_tool(dispatch_scan.PREVIEW, {"platform": "ronghui"})).isError
                    policy._plugin_catalog.get = original
                    assert {t.name for t in (await session.list_tools()).tools} == all_tools
        policy.invoke_trusted_and_wait.assert_not_awaited()
    asyncio.run(call())

def test_every_private_grant_has_a_console_title_and_known_effect():
    from agent.boyi_mcp import extended, server
    from console.services.mcp_client_tools import TITLES

    declarations = server.OFFLINE | server.LIVE | server.STATION | server.BATCH | extended.NAMES
    assert TITLES.keys() == declarations and not server.LOCAL_ONLY & TITLES.keys()
    assert set(TITLES) >= server.WRITES | extended.WRITES
    assert all(title.strip() and any("\u4e00" <= c <= "\u9fff" for c in title) for title in TITLES.values())


def _private_tool_rows():
    """Rebuild the administrator's quick reference from the same grants HTTP accepts."""
    from agent.boyi_mcp import batch, extended, server
    from console.services.mcp_client_tools import TITLES

    dependencies = {**extended.DEPENDENCIES,
                    **{name: batch.requires(name) for name in batch.NAMES},
                    **{name: {status} for name, status in batch.WRITE_STATUS.items()}}
    for name, title in TITLES.items():
        effect = "执行" if name in server.WRITES | extended.WRITES else "只读"
        binding = extended.PLUGIN_ROUTES.get(name)
        plugin = f"`{binding.plugin}`" if binding else "—"
        required = "、".join(f"`{other}`" for other in sorted(dependencies.get(name, ()))) or "—"
        yield f"| {title} | `{name}` | {effect} | {plugin} | {required} |"


def test_private_tool_reference_matches_authorization_and_dependencies():
    from pathlib import Path

    reference = Path(__file__).resolve().parents[1] / "docs/mcp-client-tools.md"
    actual = [line for line in reference.read_text(encoding="utf-8").splitlines() if line.startswith("| ")][1:]
    assert actual == list(_private_tool_rows())


def test_project_check_uses_one_live_entry_but_distinct_package_grants_per_overview():
    policy = policy_for(quote_result(grant()))
    plugin = next(b for b in grant().projects if b.plugin == gate.QUOTE)
    policy._plugin_catalog.get = Mock(wraps=policy._plugin_catalog.get)
    changed = gate.Binding(plugin.plugin, plugin.instance, frozenset({"f" * 64}))
    entries = {}
    for grant_plugin, expected in ((plugin, "matched"), (changed, "package_changed")):
        checks = list(gate.project_checks(policy, [grant_plugin], entries=entries))
        assert checks == [{"plugin": plugin.plugin, "instance": plugin.instance, "state": expected}]
    policy._plugin_catalog.get.assert_called_once_with(plugin.instance)
    policy._plugin_catalog.get.return_value = None
    assert list(gate.project_checks(policy, [plugin]))[0]["state"] == "missing"
    assert list(gate.project_checks(None, [plugin]))[0]["state"] == "unavailable"


def test_estimate_display_preserves_ties_exact_differences_and_source_addresses():
    from decimal import Decimal, localcontext
    from agent.boyi_mcp.quote_results import compare_estimates

    def option(mode, product, amount):
        return {"delivery_method": mode, "product": product, "amount": amount}

    source = [
        {"platform": "ronghui", "status": "quoted", "quotes": [
            option("自提", "融安达", "0"), option("派送", "融安达", "999999999999999999999999.999999999999999999999999"),
            option("自提", "融速达", "20"), option("派送", "融速达", "1.000000000000000000000001")]},
        {"platform": "yunda", "status": "quoted", "quotes": [
            option("派送", "一口价", "1.000000000000000000000001")]},
        {"platform": "best", "status": "failed"},
    ]
    with localcontext() as ctx:
        ctx.prec = 5
        delivery, pickup = compare_estimates(source)
    assert delivery["observed_spread"] == "999999999999999999999998.999999999999999999999998"
    assert delivery["platform_count"] == 2 and delivery["missing_platforms"] == ["best"]
    assert pickup["observed_spread"] is None and pickup["status"] == "single_platform"
    assert len(pickup["options"]) == 2 and all("difference_from_low" not in row for row in pickup["options"])
    assert [Decimal(row["difference_from_low"]) for row in delivery["options"][:2]] == [0, 0]
    for group in (delivery, pickup):
        for row in group["options"]:
            original = next(s for s in source if row["platform"] == s["platform"])["quotes"][row["quote_index"]]
            assert original == option(group["delivery_method"], row["product"], row["amount"])
    with pytest.raises(ValueError):
        compare_estimates([source[0], source[0], source[1]])
