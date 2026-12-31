"""Synthetic original reports. No external logins, agreements, files or writes."""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
from dataclasses import replace
from datetime import date
import json
import secrets
from types import SimpleNamespace
from unittest.mock import Mock

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import pytest

from agent.boyi_mcp import ToolProblem, reports
from agent.boyi_mcp.http import ReportReads
from agent.tms_runtime import platform_reports as service
from agent.tms_runtime.direct_business import DirectBusinessError, DirectBusinessService
from agent.tms_runtime.report_table import Report, cell, table
from shared.identity_permissions import SUPER_ADMIN
from shared.identity_routes import business_permission
from shared.platform_reports import OPERATION, checked
from tests.test_boyi_mcp_server import HOST, _app, _client, _grant

BASE = {"platform": "best", "account_id": "best_default"}
PARAMS = {**BASE, "action": "query", "report": "签收查询"}
SPEC = Report("签收查询", "派送/签收查询", "签收日期", True)
TODAY = date(2026, 12, 30)


@pytest.mark.parametrize("update", [
    {"action": "save"}, {"action": "list"}, {"report": ""}, {"report": " a "}, {"url": "/home"},
    {"platform": "ronghui"}, {"account_id": "wrong"}, {"account_id": []}, {"account_id": 1},
    {"page_size": 5000}, {"page": True}, {"page": 3.1}, {"page": 0}, {"page": 5001},
    {"date_from": "2026-12-30"}, {"date_to": "2026-12-30"}, {"raw_form": {}},
    {"date_from": "2026-12-25", "date_to": "2026-12-22"}, {"date_from": "2026-12-23", "date_to": "2026-12-30"},
    {"date_from": "2026-12-30", "date_to": "2026-12-31"}, {"waybill_no": "aa/1234"},
    {"waybill_no": "ab123456\n"}, {"actor_id": "7"}, {"cookies": {}}, {"site": "other"},
])
def test_scope(update):
    with pytest.raises(ValueError):
        checked({**PARAMS, **update}, today=TODAY)


def test_report_specific_rules_dates_and_exact_number():
    seven = checked({**PARAMS, "date_from": "2026-12-24", "date_to": "2026-12-30"}, today=TODAY)
    assert SPEC.prepare(seven)["date_from"] == "2026-12-24"
    assert SPEC.prepare(PARAMS)["date_from"] == SPEC.prepare(PARAMS)["date_to"]
    with pytest.raises(ValueError):
        replace(SPEC, max_days=3).prepare(seven)
    with pytest.raises(ValueError):
        replace(SPEC, basis="").prepare(seven)
    with pytest.raises(ValueError):
        replace(SPEC, required_number=True).prepare(seven)
    with pytest.raises(ValueError):
        replace(SPEC, waybill=False).prepare({**seven, "waybill_no": "AB12345678"})
    assert business_permission(OPERATION) == SUPER_ADMIN


@pytest.mark.parametrize("rows,total", [([], 1), ([{}], 1), ([{"status": ""}], 1), ([], True), ([], -1),
                                         ([{"status": "a"}], 2), ([{"status": "a"}], 0)])
def test_malformed_table(rows, total):
    with pytest.raises(DirectBusinessError):
        table({"page": 1}, [("status", "状态")], rows, total)


def test_no_implicit_columns_or_zero_and_truncated_pages():
    columns = [("status", "状态"), ("amount", "余额"), ("mobile", "代理人"), ("note", "地址")]
    raw = {"status": 0, "amount": "0.00", "mobile": "never", "note": "never", "hidden": "never"}
    result = table({"page": 1}, columns, [raw], 1)
    assert result["rows"] == [{"status": 0, "amount": "0.00"}]
    assert "never" not in json.dumps(result)
    assert table({"page": 1}, columns, [], 0)["status"] == "no_data"
    assert table({"page": 2}, columns, [raw], 21)["has_more"] is False
    with pytest.raises(DirectBusinessError, match="超出"):
        table({"page": 2}, columns, [], 20)
    for bad in ("<img>", "https://a", "\n", {}, float("nan")):
        with pytest.raises(DirectBusinessError):
            cell(bad)


def provider(monkeypatch):
    reader = Mock()
    reader.available.return_value = [SPEC]
    reader.read.side_effect = lambda spec, q: table(q, [("status", "状态")], [{"status": 0}], 1)
    connection = Mock()
    connection.return_value = nullcontext(reader)
    monkeypatch.setattr(service, "_adapter", lambda p: SimpleNamespace(open_reports=connection, REPORTS=[SPEC]))
    monkeypatch.setattr(service, "_profile", lambda q: "profile")
    return reader


def test_exact_live_menu_and_profile_checked_before_and_after(monkeypatch):
    reader = provider(monkeypatch)
    assert service.read_report({**BASE, "action": "list"}, timeout_sec=30)["reports"] == [SPEC.describe()]
    assert service.read_report(PARAMS, timeout_sec=30)["rows"] == [{"status": 0}]
    assert reader.read.call_count == 1
    for entries in ([SPEC, SPEC], []):
        reader.available.return_value = entries
        with pytest.raises(DirectBusinessError):
            service.read_report(PARAMS, timeout_sec=30)
    assert reader.read.call_count == 1
    reader.available.return_value = [SPEC]
    with pytest.raises(DirectBusinessError):
        service.read_report({**PARAMS, "report": "任意页面"}, timeout_sec=30)
    monkeypatch.setattr(service, "_profile", Mock(side_effect=["profile", "other"]))
    with pytest.raises(DirectBusinessError, match="变更"):
        service.read_report(PARAMS, timeout_sec=30)


def test_response_rejects_cross_scope(monkeypatch):
    provider(monkeypatch)
    params = checked(PARAMS)
    data = service.read_report(params, timeout_sec=30)
    for update in ({"account_id": "other"}, {"page": 2}, {"rows": []}, {"status": "no_data"}, {"total": 3}):
        with pytest.raises(ToolProblem):
            reports.result(params, {"ok": True, "data": {**data, **update}})


def test_sdk_private_super_admin_scope_and_revocation(monkeypatch):
    async def run():
        credential = secrets.token_urlsafe(32)
        app = _app(credential, binding={**_grant(credential), "tools": sorted(reports.NAMES)})
        reader = provider(monkeypatch)
        calls = []

        async def track(operation, account_ids, handler):
            calls.append((operation, account_ids))
            return await handler()

        direct = DirectBusinessService(registry=None, invocation_service=SimpleNamespace(call_read=track))
        direct.register_read(OPERATION, service.platform_reports_async)
        app.state.business.invoke = direct.invoke
        async with _client(app, credential) as client:
            async with streamable_http_client(f"https://{HOST}/mcp", http_client=client) as (rx, tx, _):
                async with ClientSession(rx, tx) as session:
                    await session.initialize()
                    assert not (await session.list_tools()).tools
                    actor = app.state.access
                    app.state.access = replace(actor, super_admin=True)
                    visible = (await session.list_tools()).tools
                    assert {t.name for t in visible} == reports.NAMES
                    assert all(t.annotations.readOnlyHint and
                               t.inputSchema["properties"]["account_id"]["enum"] == ["best_default"] for t in visible)
                    schema = next(t for t in visible if t.name == reports.QUERY).inputSchema
                    hint = schema["properties"]["report"]["description"]
                    assert "本公司问题件处理（登记方）" in hint and "仅查既有记录" in hint
                    assert "问题件发布" not in hint and "收到问题件查询" not in hint
                    for bad in ({}, {**BASE, "url": "other"}, {**BASE, "action": "delete"},
                                {**BASE, "platform": "yunda"}, {**BASE, "account_id": "yunda_default"}):
                        assert (await session.call_tool(reports.LIST, bad)).isError
                    assert not calls
                    result = await session.call_tool(reports.LIST, BASE)
                    assert not result.isError and result.structuredContent["reports"] == [SPEC.describe()]
                    query = {**BASE, "report": SPEC.name}
                    result = await session.call_tool(reports.QUERY, query)
                    assert not result.isError and result.structuredContent["rows"] == [{"status": 0}]
                    assert calls == [(OPERATION, ("best_default",))] * 2
                    app.state.access = actor
                    assert (await session.call_tool(reports.QUERY, query)).isError
                    assert reader.read.call_count == 1
        grant = next(iter(app.state.boyi_mcp.grants.values()))
        port = ReportReads(direct, replace(grant, tools={reports.LIST}))
        for op, p in (("customer-service-publish", PARAMS), (OPERATION, PARAMS),
                      (OPERATION, {**PARAMS, "action": "save"}), (OPERATION, {"platform": "yunda",
                       "account_id": "yunda_default", "action": "list"})):
            with pytest.raises(PermissionError):
                await port.invoke(op, p)
    asyncio.run(run())


@pytest.mark.parametrize("override", [
    {"account": "非本次账号"}, {"unknown": True}, {"fetched_at": "yesterday"}, {"total": True},
    {"columns": [{"field": "status", "title": "电话号码"}]},
    {"columns": [{"field": "status", "title": "状态"}, {"field": "status", "title": "状态2"}]},
    {"rows": [{"status": "https://example.invalid"}]}, {"rows": [{"status": {"data": "unknown"}}]},
    {"rows": [{"status": "ok", "other": "unknown"}]}, {"date_to": "2021-01-01", "date_from": "2021-01-01"},
    {"date_basis": ""}, {"max_days": 0}, {"requires_waybill": True}, {"waybill_no": "AB123456"},
    {"has_more": True}, {"page_size": False}, {"has_more": 0}, {"page_size": -1}, {"page": True},
    {"period": {"start": "2026-12-30 00:00:00", "end": "2027-01-05 23:59:59"}},
])
def test_report_output_checks_at_consumer(monkeypatch, override):
    provider(monkeypatch)
    params = checked(PARAMS)
    data = service.read_report(params, timeout_sec=30)
    with pytest.raises(ToolProblem):
        reports.result(params, {"ok": True, "data": {**data, **override}})


def test_default_date_can_cross_midnight_only_in_request_budget(monkeypatch):
    provider(monkeypatch)
    params = checked(PARAMS)
    data = {**service.read_report(params, timeout_sec=30), "date_from": "2026-12-30", "date_to": "2026-12-30",
            "fetched_at": "2026-12-31 00:00:10",
            "period": {"start": "2026-12-30 10:30:00", "end": "2026-12-31 10:29:59"}}
    assert reports.result(params, {"ok": True, "data": data}) == data
    with pytest.raises(ToolProblem):
        reports.result(params, {"ok": True, "data": {**data, "fetched_at": "2026-12-31 01:00:00"}})


@pytest.mark.parametrize("change", [
    {"destination": None}, {"destination": "雨花区"}, {"destination": "湖南省/长沙市"},
    {"destination": "湖南省/长沙市/雨花区/街道"}, {"destination": "湖南省/长沙市/雨花区1号"},
    {"destination": "湖南省/长沙市/雨花区\n"}, {"destination": ["雨花区"]}, {"page": 2},
    {"areaId": "213"}, {"dayOfWeek": 3}, {"cityId": 7}, {"waybill_no": "A12345678"},
    {"date_from": "2026-12-28", "date_to": "2026-12-29"}, {"report": "签收查询"},
    {"platform": "yunda", "account_id": "yunda_default"},
])
def test_destination_is_one_administrative_path_only_on_the_best_route(change):
    args = {**BASE, "action": "query", "report": "路由查询", "destination": "湖南省/长沙市/雨花区"}
    assert checked(args, today=TODAY)["page"] == 1
    with pytest.raises(ValueError):
        checked({**args, **change}, today=TODAY)


def test_closed_destination_contract_in_list_and_results():
    from agent.tms_runtime.best_site_views import ROUTE

    args = checked({**BASE, "action": "query", "report": "路由查询", "destination": "湖南省/长沙市/雨花区"})
    menu = ROUTE.describe()
    assert menu["requires_destination"] is True and menu["max_days"] == 1
    day = TODAY.isoformat()
    body = {**args, **menu, "date_from": day, "date_to": day, "fetched_at": day + " 09:10:11",
            "account": dict(reports.ACCOUNTS["best"])["best_default"],
            **table(args, [("weekday", "查询日期")], [], 0)}
    assert reports.result(args, {"ok": True, "data": body})["status"] == "no_data"
    for extra in ({"destination": "湖南省/邵阳市/大祥区"}, {"requires_destination": False}, {"scope_note": "其他"},
                  {"waybill_filter": True}, {"date_basis": ""}, {"menu": "其他"}, {"max_days": 7}):
        with pytest.raises(ToolProblem):
            reports.result(args, {"ok": True, "data": {**body, **extra}})
    stripped = {k: v for k, v in body.items() if k != "requires_destination"}
    with pytest.raises(ToolProblem):
        reports.result(args, {"ok": True, "data": stripped})


def test_best_problem_reports_pin_identity_number_and_complete_page_fingerprint():
    from agent.tms_runtime.best_site_views import _RECEIVED, _REPORTED
    from agent.tms_runtime.report_table import snapshot_table
    from shared.platform_reports import validated_result

    number = "82900000001"
    for spec in (_RECEIVED, _REPORTED):
        params = checked({**PARAMS, "report": spec.name, "waybill_no": number,
                          "date_from": "2026-12-27", "date_to": "2026-12-30"}, today=TODAY)
        rows = [{"code": number, "scanCode": f"P{i}", "registerTime": "2026-12-29 12:44:30"} for i in range(24)]
        columns = (("code", "运单编号"), ("scanCode", "登记单号"), ("registerTime", "登记时间"))
        page = snapshot_table(params, columns, rows, len(rows))
        data = {**params, **spec.describe(), **page, "account": "百世快运网点", "fetched_at": "2026-12-30 12:00:00"}
        assert validated_result(params, {"ok": True, "data": data}) == data
        for change in ({"menu": "其他"}, {"scope_note": "其他"}, {"waybill_filter": False}, {"date_basis": "开单"},
                       {"requires_waybill": True}, {"page_size": 19}, {"total": 501}, {"snapshot": ""},
                       {"rows": [{**page["rows"][0], "registerTime": None}, *page["rows"][1:]]},
                       {"rows": [{**page["rows"][0], "registerTime": "2026-12-31 00:00:00"}, *page["rows"][1:]]},
                       {"rows": [{**page["rows"][0], "code": "82900000002"}, *page["rows"][1:]]}):
            with pytest.raises(ValueError):
                validated_result(params, {"ok": True, "data": {**data, **change}})
        with pytest.raises(ValueError):
            validated_result(params, {"ok": True, "data": {k: v for k, v in data.items() if k != "snapshot"}})
