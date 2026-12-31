"""Isolated SDK and Console checks. Tables represent synthetic businesses only."""
import asyncio
from dataclasses import replace
from datetime import date
import json
import secrets
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from agent.agent_actions.business_actions import BusinessActions
from agent.boyi_mcp import ToolProblem, prepayment as bills, report_chat
from agent.boyi_mcp.http import ReportReads
from agent.chat_text_queries import ChatTextQueries
from agent.orchestration.models import ActorType
from shared.identity_permissions import AGENT, IdentityAccess, chat_scope
from tests.test_boyi_mcp_server import HOST, PERSON, _app, _client, _grant

TODAY = date(2026, 12, 30)
ACCESS = IdentityAccess(active=True, person_id=PERSON, agent={"business.query": "direct", "finance.read": "private"},
                        console={"finance": "view"})


def fixture(q):
    p = q["platform"]
    footer = {}
    extra = {}
    if q["action"] == "branches":
        rows = [{"account": "division01", "branch_code": "201", "branch_name": "测试分部"}]
        fields = [{"field": "account", "title": "账号", "drill": {"tab": "ac_trade_sum_query", "keys": ["account"]}},
                  {"field": "branch_name", "title": "开户户名"}]
    else:
        if p == "ronghui":
            rows = [{"BALANCE_TYPE": "甲", "BALANCE_CUR_MONEY": "0.1"},
                    {"BALANCE_TYPE": "乙", "BALANCE_CUR_MONEY": "-0.10"}]
        elif p == "yunda":
            rows = [{"income": "", "expend": "0.1", "balance_inc_exp": "-0.10"}]
            if "filters" in q:
                rows[0].update(branch_name="测试分部", branch_code="201")
            footer = ["收入:", "0.0", "支出:", "0.10", "收支差(收-支):", "-0.10"]
        else:
            rows = [{"income": "0.30", "expend": "0.2", "net": "0.10", "count": 2}]
            extra["transaction_count"] = 2
        fields = [{"field": k, "title": k} for k in rows[0]]
    rows[0]["raw"] = "never expose"
    return {"ok": True, "data": {**q, "fetched_at": "2026-12-30 09:51:03",
                                 "page": q.get("page", 1), "page_size": q.get("page_size", len(rows)),
                                 "rows": rows, "total": len(rows), "columns": fields, "footer": footer, **extra}}


@pytest.mark.parametrize("change", [
    lambda data, unit: data.update(date_to="2026-12-29"),
    lambda data, unit: data.update(private_notes="never"),
    lambda data, unit: data.update(complete=False),
    lambda data, unit: data["accounts"].pop(0),
    lambda data, unit: data["accounts"].pop(-2),
    lambda data, unit: data["accounts"].append(unit),
    lambda data, unit: unit.update(account_id="other"),
    lambda data, unit: unit.update(account="其他站"),
    lambda data, unit: unit.update(date_basis="无"),
    lambda data, unit: unit.update(status="no_data"),
    lambda data, unit: unit.update(fetched_at="unknown"),
    lambda data, unit: unit.update(total=1),
    lambda data, unit: unit["detail"].update(platform="yunda"),
    lambda data, unit: unit["rows"][0].update(raw="never"),
    lambda data, unit: unit["rows"][0].update(BALANCE_CUR_MONEY="1.00"),
    lambda data, unit: unit["columns"][0].update(source="never"),
    lambda data, unit: unit["totals"].update(net="1.00"),
    lambda data, unit: data["accounts"][-1].update(transaction_count=3),
    lambda data, unit: data["accounts"][-2].update(branch_code="other"),
    lambda data, unit: data["accounts"][-2].update(branch="https://example.invalid"),
])
def test_desktop_rejects_altered_financial_projection(change):
    async def read(q):
        return fixture(q)

    data = asyncio.run(bills.collect({}, read, today=TODAY))
    assert bills.validate_result({}, data, today=TODAY) == data
    assert data["branch_count"] == 1
    change(data, data["accounts"][0])
    with pytest.raises(ValueError):
        bills.validate_result({}, data, today=TODAY)


def test_unavailable_branch_list_cannot_become_success_or_an_authoritative_zero():
    async def read(q):
        if q["action"] == "branches":
            raise TimeoutError
        return fixture(q)

    args = {"platform": "yunda"}
    data = asyncio.run(bills.collect(args, read, today=TODAY))
    assert data["status"] == "partial" and data["branch_count"] is None
    bills.validate_result(args, data, today=TODAY)
    data.update(branch_count=0)
    with pytest.raises(ValueError):
        bills.validate_result(args, data, today=TODAY)


def test_overview_authorized_accounts_and_day():
    calls = []

    async def read(q):
        calls.append(q)
        return fixture(q)

    result = asyncio.run(bills.collect({}, read, today=TODAY))
    items = result["accounts"]
    assert result["status"] == "read" and result["complete"] and len(items) == 6
    assert result["date_from"] == result["date_to"] == TODAY.isoformat()
    assert [q.get("date_type") for q in calls if q["platform"] == "ronghui"] == ["BALANCE_DATE"] * 3
    assert [q["filters"] for q in calls if "filters" in q] == [{"account": "division01", "workType": "branch"}]
    assert items[0]["totals"] == {"income": "0.1", "expense": "0.10", "net": "0.00"}
    assert items[-1]["totals"]["net"] == "0.10"
    assert items[-2]["detail"]["branch"] == "201" and "branch" not in items[-3]["detail"]
    assert "never expose" not in json.dumps(result) and "totals" not in result


@pytest.mark.parametrize("mutate", [
    lambda d: d.update(total=21), lambda d: d.update(account_id="wrong"), lambda d: d.update(platform="best"),
    lambda d: d["rows"][0].update(BALANCE_CUR_MONEY=None),
    lambda d: d["rows"][0].update(BALANCE_CUR_MONEY="nan"),
    lambda d: d["rows"][0].update(BALANCE_CUR_MONEY="1,2"),
    lambda d: d.update(footer={"BALANCE_CUR_MONEY": "1.00"}),
    lambda d: d.update(columns=[]),
])
def test_failure_is_not_an_empty_or_zero_bill(mutate):
    async def read(q):
        out = fixture(q)
        if q["account_id"] == "price_default":
            mutate(out["data"])
        if q["account_id"] == "ronghui_daxiang_s":
            out["data"].update(total=0, rows=[])
        return out

    result = asyncio.run(bills.collect({"platform": "ronghui"}, read, today=TODAY))
    assert result["status"] == "partial" and not result["complete"]
    failed, empty, zero = result["accounts"]
    assert failed["status"] == "failed" and "totals" not in failed
    assert empty["status"] == "no_data" and empty["totals"] is None
    assert zero["status"] == "read" and zero["totals"]["net"] == "0.00"


@pytest.mark.parametrize("change", [
    {"account_id": "yunda_default"}, {"platform": "ronghui", "account_id": "best_default"},
    {"platform": "yunda", "action": "branch_statement"}, {"action": "detail"}, {"date_from": "2026-11-30"},
    {"date_from": "2026-12-31", "date_to": "2026-12-30"}, {"date_from": "2026-11-29", "date_to": "2026-12-31"},
    {"date_type": "FINANCE_DATE"}, {"platform": "rogue"}, {"url": "/finance"}, {"action": "post_payment"},
    {"filters": {"account": "any"}}, {"page": 3},
])
def test_scope_fails_before_any_read(change):
    with pytest.raises(ToolProblem):
        asyncio.run(bills.collect(change, None))


def test_real_http_sdk_finance_permissions_revocation_and_no_cross_scope():
    async def run():
        key = secrets.token_urlsafe(32)
        app = _app(key, binding={**_grant(key), "tools": [bills.NAME]})
        calls = []

        async def invoke(op, params, **kw):
            assert op == bills.OPERATION and kw["principal"]["roles"] == ["admin"]
            assert kw["principal"]["authenticated_by"] == "mcp_client"
            calls.append(params)
            return fixture(params)

        app.state.business.invoke = invoke
        async with _client(app, key) as client:
            async with streamable_http_client(f"https://{HOST}/mcp", http_client=client) as (rx, tx, _):
                async with ClientSession(rx, tx) as session:
                    await session.initialize()
                    assert not (await session.list_tools()).tools
                    app.state.access = ACCESS
                    tool, = (await session.list_tools()).tools
                    assert tool.name == bills.NAME and tool.annotations.readOnlyHint
                    assert tool.inputSchema["properties"]["account_id"]["enum"] == ["best_default"]
                    for bad in ({}, {"platform": "ronghui"}, {"platform": "best", "actor_id": "7"}):
                        assert (await session.call_tool(bills.NAME, bad)).isError
                    assert not calls
                    result = await session.call_tool(bills.NAME, {"platform": "best"})
                    assert not result.isError
                    assert result.structuredContent["accounts"][0]["totals"]["net"] == "0.10"
                    app.state.access = replace(ACCESS, console={})
                    assert (await session.call_tool(bills.NAME, {"platform": "best"})).isError
                    assert len(calls) == 1
        grant = next(iter(app.state.boyi_mcp.grants.values()))
        port = ReportReads(app.state.business, grant)
        for op, args in (("customer-service-publish", calls[0]), (bills.OPERATION, {**calls[0], "action": "post"}),
                         (bills.OPERATION, {"platform": "yunda", "account_id": "yunda_default", "action": "summary"})):
            with pytest.raises(PermissionError):
                await port.invoke(op, args)
    asyncio.run(run())


def test_yunda_head_only_is_exact_and_never_queries_a_branch():
    seen = []

    async def read(q):
        seen.append(q)
        return fixture(q)

    args = report_chat.bill_args("查今天韵达一级网点的预付款账单", TODAY)
    assert args == {"platform": "yunda", "account_id": "yunda_default", "head_only": True,
                    "date_from": "2026-12-30", "date_to": "2026-12-30"}
    report = asyncio.run(bills.collect(args, read, today=TODAY))
    assert bills.validate_result(args, report, today=TODAY) == report
    assert len(seen) == 1 and seen[0]["action"] == "summary" and "filters" not in seen[0]
    assert "head_only" not in seen[0] and len(report["accounts"]) == 1 and report["branch_count"] == 0
    wide = asyncio.run(bills.collect({"platform": "yunda"}, read, today=TODAY))
    with pytest.raises(ValueError):
        bills.validate_result(args, wide, today=TODAY)
    for variant in ({"head_only": False}, {"head_only": 1}, {"branch": "201"}, {"action": "daily"},
                    {"action": "detail"}, {"platform": "best", "account_id": "best_default"}):
        with pytest.raises(ToolProblem):
            bills._scope({**args, **variant}, TODAY)
    with pytest.raises(ToolProblem):
        bills._scope({"head_only": True, "platform": "yunda"}, TODAY)


@pytest.mark.parametrize("text", [
    "今天的预付款账单", "昨天融辉预付款账单", "韵达预付款账单", "今天韵达一级和分部编码201的预付款账单",
    "今天韵达一级预付款按天汇总", "百世预付款明细第2页", "韵达一级预付款余额", "韵达一级的预付款账单并导出",
    "今天全部平台的预付款账单", "今天融辉大祥站和自提部预付款账单", "今天百世预付款账单并提交",
])
def test_reconciliation_requires_one_explicit_account_and_no_other_operation(text):
    with pytest.raises(ToolProblem):
        report_chat.check_args(text, TODAY)


def test_console_bill_check_is_one_read_only_turn_with_fresh_permissions(monkeypatch):
    from agent.boyi_mcp import bill_reconciliation as audit
    from tests.test_boyi_mcp_bill_export import ronghui
    from unittest.mock import AsyncMock

    monkeypatch.setattr(audit.asyncio, "sleep", AsyncMock())
    who = SimpleNamespace(actor_type=ActorType.CONSOLE_ADMIN, actor_id="7", roles=("admin",),
                          authenticated_by="mysql_admin_session", channel=AGENT)
    seen = []
    identity = Mock()
    access = ACCESS.for_channel(AGENT)
    identity.for_actor.return_value = access

    def invoke(operation, params, principal, request_id):
        assert operation == bills.OPERATION and principal["actor_id"] == "7"
        seen.append(params)
        return ronghui(params)

    actions = BusinessActions(invoke=invoke, cs_accounts=lambda: [], identity_access=identity)
    chat = ChatTextQueries(None, business_actions=actions, today=lambda: TODAY)
    message = "帮我核对今天融辉大祥站的预付款账单"
    assert chat.reply(who, message, "1").audit_error_code == "PRIVATE_CHAT_ONLY"
    with chat_scope("private"):
        assert not chat.reply(who, "核对今天的预付款账单", "2").tool_calls and not seen
        reply = chat.reply(who, message, "3")
        assert reply.audit_error_code is None and "核对通过，共 21 笔，2 页" in reply.content
        assert "未生成文件，未记账" in reply.content and "T20" not in reply.content
        assert "净额 -2.10" in reply.content and "1 个零金额分类" in reply.content
        assert len(seen) == reply.tool_calls == 5
        assert all(q["account_id"] == "price_default" for q in seen)
        assert reply.decisions[0].effect == "read" and reply.decisions[0].arguments["action"] == "reconcile"
        seen.clear()
        identity.for_actor.side_effect = lambda *_a, **_kw: replace(access, console={}) if seen else access
        denied = chat.reply(who, message, "4")
        assert denied.audit_error_code and len(seen) == 1 and "净额" not in denied.content
        identity.for_actor.side_effect = None
        seen.clear()
        start = iter((0, report_chat.BILL_CHECK_BUDGET + 1))
        monkeypatch.setattr(report_chat, "monotonic", lambda: next(start))
        late = chat.reply(who, message, "5")
        assert late.audit_error_code and not seen and "超时" in late.content and "核对通过" not in late.content


def test_assistant_uses_private_console_actor_ignores_unknown_scope_and_does_not_call_model():
    who = SimpleNamespace(actor_type=ActorType.CONSOLE_ADMIN, actor_id="7", roles=("admin",),
                          authenticated_by="mysql_admin_session", channel=AGENT)
    calls = []

    def invoke(operation, params, principal, request_id):
        assert operation == bills.OPERATION and principal["actor_id"] == "7"
        calls.append(params)
        return fixture(params)

    identity = Mock()
    identity.for_actor.return_value = ACCESS.for_channel(AGENT)
    actions = BusinessActions(invoke=invoke, cs_accounts=lambda: [], identity_access=identity)
    chat = ChatTextQueries(None, business_actions=actions, today=lambda: TODAY)
    query = "查询今天的预付款账单"
    assert chat.reply(who, query, "1").audit_error_code == "PRIVATE_CHAT_ONLY"
    with chat_scope("private"):
        for invalid in ("请不要查询预付款账单", "帮我查某未知网点今天的预付款明细", "查询前天和昨天的预付款账单"):
            assert not chat.reply(who, invalid, "2").tool_calls
        assert not calls
        reply = chat.reply(who, query, "3")
        assert reply.audit_error_code is None and "韵达分部" in reply.content and "百世" in reply.content
        assert len(calls) == reply.tool_calls == 7
        branch = chat.reply(who, "查今天韵达分部编码201的预付款账单", "3b")
        assert branch.audit_error_code is None and branch.tool_calls == 2 and "测试分部" in branch.content
        assert [q["action"] for q in calls[7:]] == ["branches", "summary"]
        assert calls[-1]["filters"] == {"account": "division01", "workType": "branch"}
        identity.for_actor.return_value = replace(ACCESS.for_channel(AGENT), console={})
        assert not chat.reply(who, query, "no-console").tool_calls
        with pytest.raises(PermissionError):
            actions.turn(who).read_prepayment({"platform": "best", "account_id": "best_default", "action": "balance"})
        identity.for_actor.return_value = replace(ACCESS.for_channel(AGENT), agent={"business.query": "direct"})
        assert not chat.reply(who, query, "4").tool_calls
    assert len(calls) == 9
    assert report_chat.bill_args("查询昨天融辉大祥S站的预付款明细", TODAY)["account_id"] == "ronghui_daxiang_s"


@pytest.mark.parametrize("text,branch", [
    ("查昨天韵达分部编码 201 的预付款账单", "201"),
    ("查韵达分部“测试分部”昨天的预付款汇总", "测试分部"),
    ('查询昨天韵达分部名称："测试分部" 的预付款账单', "测试分部"),
])
def test_named_branch_lookup_uses_live_account_drill_only(text, branch):
    args = report_chat.bill_args(text, TODAY)
    assert args == {"platform": "yunda", "account_id": "yunda_default", "branch": branch,
                    "date_from": "2026-12-29", "date_to": "2026-12-29"}
    calls = []

    async def read(params):
        calls.append(params)
        return fixture(params)

    result = bills.validate_result(args, asyncio.run(bills.collect(args, read, today=TODAY)), today=TODAY)
    assert result["complete"] and result["branch_count"] == len(result["accounts"]) == 1
    assert "测试分部" in report_chat.bill_text(result)
    assert [c["action"] for c in calls] == ["branches", "summary"]
    assert calls[1]["filters"] == {"account": "division01", "workType": "branch"}


def test_branch_name_is_opaque_and_details_preserve_exact_account_and_page():
    args = report_chat.bill_args("查询韵达分部“测试 大祥S站分部”的昨天预付款明细第2页", TODAY)
    assert args == {"platform": "yunda", "account_id": "yunda_default", "branch": "测试 大祥S站分部",
                    "action": "detail", "page": 2, "date_from": "2026-12-29", "date_to": "2026-12-29"}


@pytest.mark.parametrize("message", [
    "查分部201预付款账单", "查百世分部201的预付款账单", "查韵达分部201和分部202预付款账单",
    "查韵达分部“”预付款账单", "查韵达分部20 1预付款明细", "查韵达分部201预付款余额",
    "查全部平台韵达分部201的预付款账单", "查韵达分部201预付款账单并提交", "查韵达分部201预付款明细然后发送",
])
def test_unclear_branch_instruction_does_not_become_a_general_query(message):
    with pytest.raises(ToolProblem):
        report_chat.bill_args(message, TODAY)


@pytest.mark.parametrize("duplicate", [False, True])
def test_named_branch_missing_or_ambiguous_never_uses_parent(duplicate):
    args = report_chat.bill_args("查韵达分部“测试分部”预付款明细", TODAY)
    calls = []

    async def read(params):
        calls.append(params)
        table = fixture(params)
        if duplicate:
            table["data"]["rows"].append({"account": "division02", "branch_code": "202", "branch_name": "测试分部"})
            table["data"]["total"] = 2
        else:
            table["data"]["rows"][0]["branch_name"] = "不匹配"
        return table

    with pytest.raises(ToolProblem, match="未唯一匹配"):
        asyncio.run(bills.collect(args, read, today=TODAY))
    assert [c["action"] for c in calls] == ["branches"]


@pytest.mark.parametrize("key,bad", [("branch_code", "202"), ("branch_name", "其他分部"),
                                     ("branch_name", None), ("branch_code", None)])
def test_branch_rejects_rows_for_another_site_both_at_source_and_desktop(key, bad):
    args = {"platform": "yunda", "account_id": "yunda_default", "branch": "201"}

    async def read(q):
        return fixture(q)

    async def swapped(q):
        out = await read(q)
        if q["action"] == "summary":
            out["data"]["rows"][0][key] = bad
        return out

    failed = asyncio.run(bills.collect(args, swapped, today=TODAY))
    assert not failed["complete"] and failed["accounts"][0]["status"] == "failed"
    assert "totals" not in failed["accounts"][0] and "rows" not in failed["accounts"][0]
    data = asyncio.run(bills.collect(args, read, today=TODAY))
    assert bills.validate_result(args, data, today=TODAY)["complete"]
    data["accounts"][0]["rows"][0][key] = bad
    with pytest.raises(ValueError):
        bills.validate_result(args, data, today=TODAY)


def daily_page(q):
    data = fixture(q)
    if q["action"] == "daily":
        data["data"]["columns"].append({"field": "trade_date", "title": "交易日期"})
        data["data"]["rows"][0]["trade_date"] = q["start"]
    return data


@pytest.mark.parametrize("action", ["summary", "daily"])
def test_explicit_zero_net_is_kept_with_original_empty_cells_but_not_filled_in(action):
    args = {"platform": "yunda", "account_id": "yunda_default", "action": action}
    if action == "summary":
        args["head_only"] = True

    async def read(q):
        report = daily_page(q)
        data = report["data"]
        data["rows"][0].update(branch_code="101", parent_project_name="测试项目", expend="", balance_inc_exp="0.00")
        data["columns"].extend([{"field": key, "title": key} for key in ("branch_code", "parent_project_name")])
        data["footer"] = ["收入", "0.00", "支出", "0.00", "收支差", "0.00"]
        return report

    raw = asyncio.run(bills.collect(args, read, today=TODAY))
    report = bills.validate_result(args, raw, today=TODAY)
    unit, = report["accounts"]
    row, = unit["rows"]
    assert unit["status"] == "read" and row["income"] == row["expend"] == "" and row["balance_inc_exp"] == "0.00"
    assert "可能有相互抵消的流水" in report_chat.bill_text(report)
    if action == "summary":
        assert unit["totals"]["net"] == "0.00"
    for wrong in ("", "0.10", None, "nan"):
        row["balance_inc_exp"] = wrong
        with pytest.raises(ValueError):
            bills.validate_result(args, raw, today=TODAY)


def test_daily_breakdown_requires_one_account_and_keeps_its_dates():
    args = report_chat.bill_args("查最近7天韵达分部编码201预付款按天汇总", TODAY)
    assert args == {"action": "daily", "platform": "yunda", "account_id": "yunda_default", "branch": "201",
                    "date_from": "2026-12-24", "date_to": "2026-12-30"}
    calls = []

    async def read(q):
        calls.append(q)
        return daily_page(q)

    report = asyncio.run(bills.collect(args, read, today=TODAY))
    text = report_chat.bill_text(bills.validate_result(args, report, today=TODAY))
    assert "预付款按天汇总" in text and "交易日期 2026-12-24" in text and "测试分部" in text
    assert "读取于 2026-12-30 09:51:03" in text and "未与明细逐笔核对" in text
    assert calls[1]["action"] == "daily" and calls[1]["filters"]["account"] == "division01"
    head = report_chat.bill_args("查昨天韵达预付款账单按日汇总第2页", TODAY)
    assert "branch" not in head and head["page"] == 2 and head["action"] == "daily"
    for wrong in ("查预付款按天汇总", "查百世预付款按天汇总", "查韵达预付款按天明细", "查韵达预付款逐日余额"):
        with pytest.raises(ToolProblem):
            report_chat.bill_args(wrong, TODAY)


@pytest.mark.parametrize("field,value", [
    ("trade_date", "2026-12-23"), ("trade_date", "2026-12-31"), ("trade_date", None),
    ("trade_date", "2026-02-30"), ("balance_inc_exp", "0.10"), ("expend", "2.0"), ("income", None),
    ("branch_code", "202"), ("branch_name", "未知分部"),
])
def test_daily_breakdown_rejects_off_scope_or_invalid_money_on_both_sides(field, value):
    args = report_chat.bill_args("查最近7天韵达分部编码201预付款按天汇总", TODAY)

    async def intact(q):
        return daily_page(q)

    async def corrupt(q):
        result = daily_page(q)
        if q["action"] == "daily":
            result["data"]["rows"][0][field] = value
        return result

    failed = asyncio.run(bills.collect(args, corrupt, today=TODAY))
    assert failed["status"] == "failed" and "rows" not in failed["accounts"][0]
    valid = asyncio.run(bills.collect(args, intact, today=TODAY))
    valid["accounts"][0]["rows"][0][field] = value
    with pytest.raises(ValueError):
        bills.validate_result(args, valid, today=TODAY)
