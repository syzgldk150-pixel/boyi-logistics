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
        identity.for_actor.return_value = replace(ACCESS.for_channel(AGENT), console={})
        assert not chat.reply(who, query, "no-console").tool_calls
        with pytest.raises(PermissionError):
            actions.turn(who).read_prepayment({"platform": "best", "account_id": "best_default", "action": "balance"})
        identity.for_actor.return_value = replace(ACCESS.for_channel(AGENT), agent={"business.query": "direct"})
        assert not chat.reply(who, query, "4").tool_calls
    assert len(calls) == 7
    assert report_chat.bill_args("查询昨天融辉大祥S站的预付款明细", TODAY)["account_id"] == "ronghui_daxiang_s"
