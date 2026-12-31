"""Closed after-sales MCP contracts. No business account, real session or source I/O."""
import asyncio
from dataclasses import replace
from datetime import date
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent.boyi_mcp import ToolProblem, after_sales as api
from agent.tms_runtime.direct_business import DirectBusinessService
from agent.tool_registry import ToolRegistry
from shared.identity_permissions import IdentityAccess
from shared.ronghui_customer_problem_fields import normalize_problem_rows

USER = {"actor_type": "mcp", "actor_id": "71", "roles": ["admin"], "authenticated_by": "mcp_client"}
VIEWER = IdentityAccess(active=True, person_id="test-person", console={"customer_service": "view"},
                        agent={"customer_service": "direct", "business.query": "direct"})
OWNER = replace(VIEWER, super_admin=True)
DAYS = {"date_from": "2026-12-20", "date_to": "2026-12-21"}
RH = {**DAYS, "platform": "ronghui", "waybill_no": "R90000000001", "direction": "published_to_me"}
YD = {**DAYS, "platform": "yunda", "waybill_no": "310000001", "direction": "my_published"}
WORK = {**DAYS, "platform": "ronghui", "category": "work_response"}
CASE = {**DAYS, "platform": "yunda", "category": "arbitrations"}
PRIVATE = "不可回显"


def run(name, args, *, business=None, access=OWNER, principal=USER):
    return asyncio.run(api.execute(name, args, business=business, principal=principal,
                                   access=access, connection_factory=Mock(), refresh_access=AsyncMock(return_value=access)))


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(api.monitoring_window, "today", lambda: date(2026, 12, 21))
    monkeypatch.setattr(api.monitoring, "build_monitoring_items", Mock(side_effect=AssertionError("not authorized")))
    monkeypatch.setattr(api.monitoring, "build_complaint_cases", Mock(side_effect=AssertionError("not authorized")))
    settings = {"config": {"ronghui_account_ids": ["mock-rh"], "yunda_account_ids": ["mock-yd"]}}
    get_record = Mock(return_value=settings)
    monkeypatch.setattr(api.WorkflowResourceRepository, "get_record", get_record)
    return get_record


def test_catalog_has_no_write_surface_and_denies_wrong_actor_or_missing_permissions():
    assert api.WRITES == frozenset()
    assert api.OPERATIONS == {"customer-service-query", "customer-service-detail"}
    assert api.NAMES == {api.PROBLEMS, api.DETAIL, api.CASES, api.EXCEPTIONS, api.WORK}
    for spec in api.TOOLS:
        schema = spec["inputSchema"]
        assert schema["additionalProperties"] is False
        assert {"date_from", "date_to", "platform"} <= set(schema["required"])
        assert not ({"account_id", "operation", "payload", "reply", "amount", "url"} & schema["properties"].keys())
        name = spec["name"]
        assert api.allowed(OWNER, name)
        assert api.allowed(VIEWER, name) == (name not in {api.WORK, api.EXCEPTIONS})
        for denied in (replace(VIEWER, active=False), replace(VIEWER, person_id=None), replace(VIEWER, console={}),
                       replace(VIEWER, agent={"business.query": "direct"}), replace(VIEWER, agent={"customer_service": "direct"})):
            assert not api.allowed(denied, name)
    for principal in ({**USER, "roles": ["super_admin"]}, {**USER, "actor_type": "console"}, {**USER, "actor_id": "0"}):
        with pytest.raises(ToolProblem):
            run(api.WORK, WORK, principal=principal)
    api.monitoring.build_monitoring_items.assert_not_called()


@pytest.mark.parametrize("name,args", [
    (api.CASES, {**CASE, "category": "complaints_against"}), (api.CASES, {**CASE, "page": True}),
    (api.CASES, {**CASE, "date_from": "2026-12-14"}), (api.WORK, {**WORK, "date_from": "2026-12-18"}),
    (api.WORK, {**WORK, "date_to": "2026-12-22"}), (api.WORK, {**WORK, "category": "announcements"}),
    (api.WORK, {**WORK, "category": "work_orders"}), (api.WORK, {"platform": "ronghui", "category": "work_response"}),
    (api.EXCEPTIONS, {**WORK, "category": "transfers"}), (api.PROBLEMS, {**RH, "account_id": "other"}),
    (api.PROBLEMS, {**RH, "date_to": "2026-12-99"}), (api.PROBLEMS, {**RH, "platform": "best"}),
    (api.DETAIL, {**RH, "external_id": "fake"}), (api.PROBLEMS, {**YD, "waybill_no": RH["waybill_no"]}),
    (api.PROBLEMS, {**YD, "reply": PRIVATE}), ("customer-service-process", {**RH, "payload": {}}),
])
def test_invalid_scope_stops_before_any_read(isolated, name, args):
    with pytest.raises(ToolProblem):
        run(name, args)
    isolated.assert_not_called()
    api.monitoring.build_monitoring_items.assert_not_called()
    api.monitoring.build_complaint_cases.assert_not_called()


@pytest.fixture(scope="module")
def registry():
    return ToolRegistry()


@pytest.mark.parametrize("args,account,source", [
    (RH, "mock-rh", "received"), (YD, "mock-yd", "published"),
    (RH, "price_default", "received"), (YD, "yunda_default", "published"),
])
def test_real_direct_registry_single_problem_and_ref_revalidation(isolated, registry, args, account, source):
    scoped = not account.startswith("mock-")
    if scoped:
        isolated.return_value["config"][args["platform"] + "_account_ids"].append(account)
    query = {**args, "account_id": account} if scoped else args
    access = OWNER if scoped else VIEWER
    actions = []

    async def read(*, operation, account_ids, handler):
        assert operation in api.OPERATIONS and account_ids == (account,)
        return await handler()

    async def target(name, request, **kwargs):
        params = request.params
        assert name == "customer_service_problem" and params["account_id"] == account
        action = params["action"]
        actions.append(action)
        data = {"ok": True, "action": action, "platform": args["platform"], "account_id": account}
        if action == "query":
            assert params["filters"]["waybill_no"] == args["waybill_no"]
            assert params["filters"].get("current_site_only", False) is (scoped and args is RH)
            raw = {"GUID": "ID1", "BILL_CODE": args["waybill_no"], "REGISTER_DATE": "2026-12-20 11:03:11",
                   "PROBLEM_CAUSE": PRIVATE, "prob_main_id": "ID1", "ship_no": args["waybill_no"],
                   "created_time": "2026-12-20", "prob_status": "已回复", "prob_text": PRIVATE}
            rows = normalize_problem_rows(args["platform"], [raw], account_id=account, account_label=PRIVATE,
                                          source_direction=source)
            data.update(rows=rows, stats={"returned": 1, "total": 1, "total_authoritative": scoped or args is RH})
            if scoped and args is RH:
                data["stats"]["current_site_only"] = True
        else:
            assert action == "detail" and params["item"]["external_id"] == "ID1"
            assert params["item"]["source_direction"] == source
            if args is RH:
                data.update(item=params["item"], details=[{}, {"attachments": [{"is_image": True, "path": PRIVATE}]}])
            else:
                data.update(external_id="ID1", details={"prob_main_id": "ID1", "reply": [{"reply_text": PRIVATE}]})
                if scoped:
                    data["details"]["ship_no"] = args["waybill_no"]
        return 200, {"ok": True, "data": data}

    business = DirectBusinessService(registry=registry, invocation_service=SimpleNamespace(call_read=read), target_executor=target)
    result = run(api.PROBLEMS, query, access=access, business=business)
    isolated.assert_called_with(api.CUSTOMER_SERVICE_RESOURCE_KEY)
    assert isolated.call_count == (2 if scoped else 1)
    assert result["returned"] == 1 and result["complete"] == (scoped or args is RH)
    ref = result["items"][0]["problem_ref"]
    detail_args = {**query, "problem_ref": ref}
    detail = run(api.DETAIL, detail_args, access=access, business=business)
    assert detail["listed_image_count" if args is RH else "reply_count"] == 1
    if scoped:
        assert result["account_id"] == detail["account_id"] == account
    for private in (PRIVATE, "ID1") if scoped else (PRIVATE, "ID1", account):
        assert private not in json.dumps([result, detail], ensure_ascii=False)
    assert actions == ["query", "query", "detail"]
    for changed, actor in (({**detail_args, "date_to": "2026-12-20"}, USER), (detail_args, {**USER, "actor_id": "72"})):
        with pytest.raises(ToolProblem, match="引用"):
            run(api.DETAIL, changed, principal=actor, business=business)
    assert actions == ["query", "query", "detail", "query", "query"]


def test_problem_read_requires_scope_complete_and_authoritative_empty(isolated):
    data = {"platform": "ronghui", "account_id": "mock-rh", "action": "query", "ok": True,
            "rows": [], "stats": {"total": 0, "returned": 0, "total_authoritative": True}}
    business = SimpleNamespace(invoke=AsyncMock(return_value={"ok": True, "data": data}))
    assert run(api.PROBLEMS, RH, business=business)["items"] == []
    for invalid in ({"rows": [{}]}, {"account_id": "other"}, {"stats": {"total": 0, "returned": 0}},
                    {"stats": {"total": 91, "returned": 0}}, {"action": "process"}):
        business.invoke.return_value = {"ok": True, "data": {**data, **invalid}}
        with pytest.raises(ToolProblem):
            run(api.PROBLEMS, RH, business=business)
    business.invoke.reset_mock()
    isolated.return_value = {"config": {"ronghui_account_ids": []}}
    with pytest.raises(ToolProblem):
        run(api.PROBLEMS, RH, business=business)
    business.invoke.assert_not_called()


def _item(identifier="SOURCE-1", day="2026-12-21"):
    return {"id": identifier, "waybill_no": "310000001", "status_label": "待回复",
            "occurred_at": day + " 15:31:51", "deadline": day + " 22:00:00",
            "title": PRIVATE, "content": PRIVATE, "open_url": PRIVATE, "large_amount": True,
            "actions": {"platform": "yunda", "account_id": PRIVATE, "specs": [{"operation": "claim"}]}}


@pytest.mark.parametrize("platform,category", [
    ("ronghui", "complaints_against"), ("ronghui", "complaints_filed"),
    ("ronghui", "appeals"), ("yunda", "arbitrations"),
])
def test_cases_one_category_exact_before_page_and_no_body(platform, category):
    key = f"{platform}:{category}"
    target = RH["waybill_no"] if platform == "ronghui" else YD["waybill_no"]
    items = [{**_item(str(i)), "system": platform, "category_id": key, "waybill_no": target + "1"} for i in range(21)]
    items.append({**_item(), "system": platform, "category_id": key, "waybill_no": target, "status_label": PRIVATE})
    response = {"ok": True, "complete": True, "failures": [], "total": len(items), "items": items}
    reader = api.monitoring.build_complaint_cases
    reader.side_effect = None
    reader.return_value = response
    result = run(api.CASES, {**DAYS, "platform": platform, "category": category, "waybill_no": target}, access=VIEWER)
    reader.assert_called_once_with(categories=[key], **DAYS, keyword=target, open_only=True)
    assert result["returned"] == 1 and result["items"][0]["state"] is None and result["complete"] is True
    assert PRIVATE not in json.dumps(result, ensure_ascii=False) and "SOURCE-1" not in str(result)
    assert not result["executed"] and not result["has_more_source_pages"]
    first = run(api.CASES, {**DAYS, "platform": platform, "category": category}, access=VIEWER)
    assert first["returned"] == 20 and first["has_more_source_pages"] and target not in str(first)
    for invalid in ({"complete": False}, {"failures": [PRIVATE]}, {"total": 0},
                    {"items": [{**items[0], "system": "best"}], "total": 1}):
        reader.return_value = {**response, **invalid}
        with pytest.raises(ToolProblem) as failure:
            run(api.CASES, {**DAYS, "platform": platform, "category": category})
        assert PRIVATE not in str(failure.value)


@pytest.mark.parametrize("platform,category", [
    ("ronghui", "complaints_against"), ("ronghui", "complaints_filed"),
    ("ronghui", "appeals"), ("yunda", "arbitrations"),
])
def test_case_dates_checked_across_pages_after_exact_match(platform, category):
    args = {**DAYS, "platform": platform, "category": category}
    number = RH["waybill_no"] if platform == "ronghui" else YD["waybill_no"]
    source = {"system": platform, "category_id": f"{platform}:{category}", "waybill_no": number}
    # The Console retains undated cases. An earlier declaration can also
    # qualify a case whose latest known activity falls after the selected end.
    query = api.monitoring_window.CaseQuery(date.fromisoformat(DAYS["date_from"]), date.fromisoformat(DAYS["date_to"]))
    assert query.in_range([None, "待核"]) and query.in_range([DAYS["date_from"], "2026-12-23"])
    latest = api.monitoring_window.latest_activity([DAYS["date_from"], "2026-12-23"])
    items = [{**_item(str(i), day=latest), **source} for i in range(20)]
    tail = {**_item("OTHER"), **source, "waybill_no": number + "1"}
    reader = api.monitoring.build_complaint_cases
    reader.side_effect = None
    for invalid in (None, api.monitoring_window.latest_activity([None, "待核"]), "2026-12-19", "2026-02-30"):
        rows = [*items, {**tail, "occurred_at": invalid}]
        reader.return_value = {"ok": True, "complete": True, "failures": [], "total": len(rows), "items": rows}
        with pytest.raises(ToolProblem) as failure:
            run(api.CASES, args, access=VIEWER)
        assert PRIVATE not in str(failure.value)
    result = run(api.CASES, {**args, "waybill_no": number}, access=VIEWER)
    assert result["complete"] and result["returned"] == 20
    assert result["items"][0]["occurred_at"] == "2026-12-23 15:31:51"


@pytest.mark.parametrize("name,platform,category", [
    (name, platform, category) for name in (api.WORK, api.EXCEPTIONS)
    for platform, categories in api._CATEGORIES[name].items() for category in categories
])
def test_pending_fixed_monitor_page_dates_count_and_sanitization(name, platform, category):
    reader = api.monitoring.build_monitoring_items
    reader.side_effect = None
    key = f"{platform}:{category}"
    args = {**DAYS, "platform": platform, "category": category}
    rows = [_item(), _item("PREVIOUS", day="2026-12-19")]
    result = {"ok": True, "system": platform, "category_id": key, "total": 2, "items": rows,
              "page": 1, "page_size": 20, "has_more": False, "status": "ok", "stale": False, "refreshing": False}
    reader.return_value = result
    with pytest.raises(ToolProblem):
        run(name, args, access=VIEWER)
    reader.assert_not_called()
    data = run(name, args)
    reader.assert_called_once_with(system=platform, category_id=key, page=1, force=True)
    assert data["returned"] == 1 and data["complete"] and data["items"][0]["state"] == "待回复"
    assert data["items"][0]["deadline"] == "2026-12-21 22:00:00"
    encoded = json.dumps(data, ensure_ascii=False)
    assert not any(value in encoded for value in (PRIVATE, "310000001", "SOURCE-1", "large_amount", "claim", "actions"))
    for invalid in ({"stale": True}, {"status": "partial"}, {"total": True}, {"category_id": "other"},
                    {"page": 2}, {"items": [rows[0], rows[0]]}, {"items": [rows[0], _item(day="bad")]},
                    {"has_more": True}, {"items": []}):
        reader.return_value = {**result, **invalid}
        with pytest.raises(ToolProblem):
            run(name, args)


def test_failure_is_private_no_retry_or_cross_platform(isolated):
    business = SimpleNamespace(invoke=AsyncMock(side_effect=RuntimeError(PRIVATE)))
    with pytest.raises(ToolProblem) as failure:
        run(api.PROBLEMS, RH, business=business)
    assert PRIVATE not in str(failure.value)
    business.invoke.assert_awaited_once()
    api.monitoring.build_monitoring_items.assert_not_called()
    api.monitoring.build_complaint_cases.assert_not_called()


def _problem_business(calls, *, flags=None):
    async def invoke(op, params, **kwargs):
        account = params["account_id"]
        action = op.removeprefix("customer-service-")
        calls.append((account, action))
        p, number = params["platform"], params["waybill_no"]
        data = dict(action=action, account_id=account, platform=p, ok=True)
        if action == "query":
            if p == "ronghui":
                assert params["current_site_only"] is True
            else:
                assert "current_site_only" not in params
            direction = api._DIRECTIONS[p][params["direction"]]
            stats = dict(total=1, returned=1, total_authoritative=True)
            if p == "ronghui":
                stats["current_site_only"] = True
            stats.update(flags or {})
            data.update(stats=stats, rows=[dict(platform=p, account_id=account, source_direction=direction,
                        waybill_no=number, registered_at=DAYS["date_to"], external_id="1192",
                        status="已回复", reply_text=PRIVATE, raw={"body": PRIVATE})])
        else:
            assert action == "detail" and params["external_id"] == "1192"
            if p == "ronghui":
                data.update(item=params, details=[{}, {"attachments": [{"is_image": True, "path": PRIVATE}]}])
            else:
                data.update(external_id="1192", details={"prob_main_id": 1192, "ship_no": number,
                                                        "reply": [{"reply_text": PRIVATE}]})
        return {"ok": True, "data": data}

    return SimpleNamespace(invoke=AsyncMock(side_effect=invoke))


@pytest.mark.parametrize("args,account", [(RH, "price_default"), (YD, "yunda_default")])
def test_scoped_record_rechecks_one_account_and_never_reuses_a_different_reference(isolated, args, account):
    from agent.boyi_mcp import service_read_specs as specs

    configured = isolated.return_value["config"]
    configured["ronghui_account_ids"] = ["ronghui_default", "price_default", "ronghui_daxiang_s"]
    configured["yunda_account_ids"] = ["yunda_default"]
    calls = []
    business = _problem_business(calls)
    scope = {**args, "account_id": account}
    records = run(api.PROBLEMS, scope, business=business)
    specs.validate_problem_result(api.PROBLEMS, scope, records)
    ref = records["items"][0]["problem_ref"]
    detail_args = {**scope, "problem_ref": ref}
    detail = run(api.DETAIL, detail_args, business=business)
    specs.validate_problem_result(api.DETAIL, detail_args, detail)
    count = "listed_image_count" if args is RH else "reply_count"
    assert records["account_id"] == detail["account_id"] == account and detail[count] == 1
    assert calls == [(account, "query"), (account, "query"), (account, "detail")]
    assert PRIVATE not in str((records, detail))
    for changed in ({"date_from": DAYS["date_to"]},
                    {"direction": "my_published" if args is RH else "published_to_me"},
                    {"waybill_no": args["waybill_no"][:-1] + "2"}, {"problem_ref": "1" * 64}):
        with pytest.raises(ToolProblem):
            run(api.DETAIL, {**detail_args, **changed}, business=business)
    assert calls[3:] == [(account, "query")] * 4
    if args is RH:
        with pytest.raises(ToolProblem):
            run(api.DETAIL, {**detail_args, "account_id": "ronghui_default"}, business=business)
        assert calls[-1] == ("ronghui_default", "query")
    with pytest.raises(ToolProblem):
        run(api.DETAIL, detail_args, access=VIEWER, business=business)
    n = len(calls)
    configured[args["platform"] + "_account_ids"] = ["unrelated"]
    with pytest.raises(ToolProblem):
        run(api.DETAIL, detail_args, business=business)
    assert len(calls) == n
    for bad in ({count: -1}, {count: False}, {"problem_ref": "0" * 64}, {"account_id": "other"},
                {"raw": PRIVATE}, {"state": PRIVATE}, {"registered_at": "2026-12-19"}):
        with pytest.raises(ValueError):
            specs.validate_problem_result(api.DETAIL, detail_args, {**detail, **bad})
    for bad in ({"complete": False}, {"returned": True}, {"items": records["items"] * 2, "returned": 2},
                {"items": [{**records["items"][0], "text": PRIVATE}]}, {"waybill_no": "other"}):
        with pytest.raises(ValueError):
            specs.validate_problem_result(api.PROBLEMS, scope, {**records, **bad})


@pytest.mark.parametrize("stats", [{"total_authoritative": False}, {"site_hidden": 1, "total": 2},
                                   {"current_site_only": False}, {"current_site_only": 1}])
def test_scoped_record_requires_site_proof_and_authoritative_total(isolated, stats):
    isolated.return_value["config"]["ronghui_account_ids"] = ["price_default", "ronghui_default"]
    calls = []
    with pytest.raises(ToolProblem):
        run(api.PROBLEMS, {**RH, "account_id": "price_default"}, business=_problem_business(calls, flags=stats))
    assert calls == [("price_default", "query")]


@pytest.mark.parametrize("key", [True, False, 1192.0, "01192", 1193, None, "1192 "])
def test_yunda_numeric_problem_id_must_be_exact(key):
    with pytest.raises(ToolProblem):
        api._detail({"external_id": "1192", "details": {"prob_main_id": key, "reply": []}},
                    {"platform": "yunda", "external_id": "1192", "waybill_no": YD["waybill_no"]})


@pytest.mark.parametrize("stage", ["before", "list", "detail", "removed", "different_person", "missing"])
def test_private_read_revalidates_person_and_service_selection_before_return(isolated, stage):
    configured = isolated.return_value["config"]
    account = "price_default"
    configured["ronghui_account_ids"] = [account]
    calls = []
    params = {**RH, "account_id": account}
    business = _problem_business(calls)
    ref = run(api.PROBLEMS, params, business=business)["items"][0]["problem_ref"]
    calls.clear()
    sequence = {
        "before": [VIEWER], "list": [OWNER, VIEWER], "detail": [OWNER, OWNER, VIEWER],
        "removed": [OWNER, OWNER], "different_person": [OWNER, replace(OWNER, person_id="another")],
        "missing": [],
    }[stage]
    if stage == "removed":
        isolated.side_effect = [isolated.return_value, {"config": {"ronghui_account_ids": ["ronghui_default"]}}]
    refresh = AsyncMock(side_effect=sequence) if sequence else None
    with pytest.raises(ToolProblem, match="客服"):
        asyncio.run(api.execute(api.DETAIL, {**params, "problem_ref": ref}, business=business, principal=USER,
                                access=OWNER, connection_factory=Mock(), refresh_access=refresh))
    steps = [] if stage in ("before", "missing") else ["query", "detail"] if stage == "detail" else ["query"]
    assert calls == [(account, step) for step in steps]


def test_desktop_private_problem_query_and_detail_require_an_explicit_configured_account(isolated):
    import secrets
    from contextlib import asynccontextmanager

    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared.memory import create_connected_server_and_client_session as connected
    from agent.boyi_mcp import server
    from scripts import boyi_mcp_unified as desktop
    from tests.test_boyi_mcp_server import HOST, _app, _client, _grant

    async def check():
        key = secrets.token_urlsafe(32)
        binding = {**_grant(key), "platforms": sorted(server.PLATFORMS), "tools": sorted(desktop.REMOTE)}
        app = _app(key, binding=binding, connection_factory=Mock())
        app.state.access = replace(app.state.access, super_admin=True)
        isolated.return_value = {"config": {"ronghui_account_ids": ["ronghui_default", "price_default"],
                                            "yunda_account_ids": ["yunda_default"]}}
        calls = []
        app.state.business.invoke = _problem_business(calls).invoke

        @asynccontextmanager
        async def connect():
            async with _client(app, key) as http:
                async with streamable_http_client(f"https://{HOST}/mcp", http_client=http) as (rx, tx, _):
                    async with ClientSession(rx, tx) as remote:
                        await remote.initialize()
                        yield remote

        async with desktop.unified(connect) as local, connected(local) as session:
            catalog = {t.name: t for t in (await session.list_tools()).tools}
            for name in api.PROBLEM_TOOLS:
                schema = catalog[name].inputSchema
                assert "account_id" in schema["required"] and "best_default" not in schema["properties"]["account_id"]["enum"]
                assert catalog[name].annotations.readOnlyHint
            for wrong in (RH, {**RH, "account_id": "yunda_default"}, {**RH, "account_id": "ronghui_daxiang_s"},
                          {**RH, "account_id": "price_default", "current_site_only": False},
                          {**YD, "account_id": "yunda_default", "external_id": "1192"}):
                assert (await session.call_tool(api.PROBLEMS, wrong)).isError
            assert not calls
            for ticket, account, field in ((RH, "price_default", "listed_image_count"), (YD, "yunda_default", "reply_count")):
                scope = {**ticket, "account_id": account}
                result = await session.call_tool(api.PROBLEMS, scope)
                assert not result.isError and result.structuredContent["returned"] == 1
                ref = result.structuredContent["items"][0]["problem_ref"]
                detail = await session.call_tool(api.DETAIL, {**scope, "problem_ref": ref})
                assert not detail.isError and detail.structuredContent[field] == 1
                assert PRIVATE not in str((result, detail))
                assert calls[-3:] == [(account, "query"), (account, "query"), (account, "detail")]
            before = len(calls)
            app.state.access = replace(app.state.access, super_admin=False)
            assert (await session.call_tool(api.PROBLEMS, scope)).isError
            assert len(calls) == before

    asyncio.run(check())


def test_original_ronghui_problem_identifiers_are_opaque_and_never_accepted_in_user_inputs():
    key = "A" * 19 + "+/Q=="
    assert api._problem_id("ronghui", key)
    assert not api._problem_id("yunda", key)
    for invalid in (key[:-1], key + "=", " " + key, key + "\n", "../a", "a:b", True, None):
        assert not api._problem_id("ronghui", invalid)
    with pytest.raises(ToolProblem):
        run(api.PROBLEMS, {**RH, "account_id": "price_default", "external_id": key})


def test_private_mcp_uses_scoped_account_no_writes_and_revocation():
    import secrets
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from tests.test_boyi_mcp_server import HOST, PERSON, _app, _client, _grant

    async def check():
        key = secrets.token_urlsafe(32)
        binding = {**_grant(key), "platforms": ["yunda"], "tools": sorted(api.NAMES)}
        app = _app(key, binding=binding, connection_factory=Mock())
        app.state.access = replace(VIEWER, person_id=PERSON)
        row = {"platform": "yunda", "account_id": "mock-yd", "source_direction": "published",
               "external_id": "TEST-1", "waybill_no": YD["waybill_no"], "registered_at": DAYS["date_to"],
               "status": "已回复", "reply_text": PRIVATE}
        app.state.business.invoke.return_value = {"ok": True, "data": {
            "ok": True, "platform": "yunda", "account_id": "mock-yd", "action": "query", "rows": [row],
            "stats": {"total": 1, "returned": 1}}}
        async with _client(app, key) as client:
            async with streamable_http_client(f"https://{HOST}/mcp", http_client=client) as (rx, tx, _):
                async with ClientSession(rx, tx) as session:
                    await session.initialize()
                    tools = (await session.list_tools()).tools
                    assert {t.name for t in tools} == {api.CASES, api.DETAIL, api.PROBLEMS}
                    for tool in tools:
                        assert tool.annotations.readOnlyHint and not tool.annotations.destructiveHint
                        assert tool.inputSchema["properties"]["platform"]["enum"] == ["yunda"]
                    for name, args in ((api.PROBLEMS, RH), (api.PROBLEMS, {**YD, "account_id": "other"}),
                                       ("customer-service-reply", YD), (api.WORK, WORK)):
                        assert (await session.call_tool(name, args)).isError
                    app.state.business.invoke.assert_not_awaited()
                    result = await session.call_tool(api.PROBLEMS, YD)
                    assert not result.isError and result.structuredContent["returned"] == 1
                    assert PRIVATE not in result.content[0].text
                    assert app.state.business.invoke.await_args.args[1]["account_id"] == "mock-yd"
                    app.state.access = replace(app.state.access, console={})
                    assert (await session.call_tool(api.PROBLEMS, YD)).isError
                    app.state.business.invoke.assert_awaited_once()

    asyncio.run(check())
