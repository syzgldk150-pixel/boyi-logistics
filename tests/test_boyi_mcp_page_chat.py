"""Console shortcuts must read the same platform, account and day as the MCP tools."""
from dataclasses import replace
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent.agent_actions.business_actions import BusinessActions
from agent.boyi_mcp import ToolProblem, page_chat
from agent.chat_text_queries import ChatTextQueries
from agent.orchestration.models import ActorType
from shared.identity_permissions import AGENT, chat_scope
from shared.platform_reports import ACCOUNTS, OPERATION, SCOPE_NOTES
from tests.test_boyi_mcp_prepayment import ACCESS

TODAY = date(2026, 12, 30)


@pytest.mark.parametrize("text,identity,report,bill", [
    ("查融辉大祥站的快件跟踪单号R12345678901", "price_default", "快件跟踪", "R12345678901"),
    ("查融辉操作场快件跟踪新单号R12345678901", "ronghui_default", "快件跟踪新", "R12345678901"),
    ("查询韵达快件跟踪单号99999999999", "yunda_default", "快件跟踪", "99999999999"),
    ("查百世延期派送登记记录，运单号82900000001", "best_default", "延期派送登记记录", "82900000001"),
    ("查看百世快件跟踪查询单号82900000001", "best_default", "快件跟踪查询", "82900000001"),
])
def test_tracking_uses_an_explicit_account_and_number(text, identity, report, bill):
    query = page_chat.page_args(text, TODAY)
    assert query["account_id"] == identity and query["report"] == report and query["waybill_no"] == bill
    assert "date_from" not in query
    with pytest.raises(ToolProblem):
        page_chat.page_args("查融辉快件跟踪单号R12345678901", TODAY)


@pytest.mark.parametrize("text,identity,report", [
    ("帮我查昨天融辉大祥站的收到问题件", "price_default", "收到问题件查询"),
    ("查询昨天的融辉邵阳大祥s站的收到问题件查询", "ronghui_daxiang_s", "收到问题件查询"),
    ("查询昨天韵达一级网点的交易明细及汇总查询（按天汇总）", "yunda_default", "交易明细及汇总查询（按天汇总）"),
    ("查昨天百世快运网点签收查询", "best_default", "签收查询"),
    ("查昨天的韵达问题件发布", "yunda_default", "问题件发布"),
    ("查昨天韵达问题件查询", "yunda_default", "问题件查询"),
    ("查昨天韵达发布给我的问题件", "yunda_default", "问题件查询（发布给我的）"),
    ("查昨天韵达我发布的问题件", "yunda_default", "问题件查询（我发布的）"),
])
def test_exact_read_names(text, identity, report):
    result = page_chat.page_args(text, TODAY)
    assert result["account_id"] == identity and result["report"] == report
    assert result["action"] == "query" and result["page"] == 1
    assert result["date_from"] == result["date_to"] == "2026-12-29"


@pytest.mark.parametrize("text", [
    "查询韵达融辉原站报表清单", "查看融辉大祥站自提部的收到问题件", "查韵达大祥站的报表清单", "查融辉收到问题件",
    "查询融辉未知账号的原站报表", "查询韵达昨天的原站报表清单", "查询昨天和今天百世的签收查询",
    "查韵达原站报表然后提交", "查询韵达任意人的问题件发布", "查询韵达一级网点的某个报表",
])
def test_never_guess_scope(text):
    with pytest.raises(ToolProblem):
        page_chat.page_args(text, TODAY)


def test_basic_query_grammar_does_not_intercept_other_chat():
    assert page_chat.page_args("请查韵达和百世昨天和今天的物流轨迹", TODAY) is None
    assert page_chat.page_args("发布韵达的问题件", TODAY) is None
    assert page_chat.page_args("查韵达原站报表清单", TODAY) == {
        "platform": "yunda", "account_id": "yunda_default", "action": "list"}
    fields = page_chat.page_args("查融辉操作场的寄件运单查询，运单号ab123456，第3页", TODAY)
    assert fields["waybill_no"] == "AB123456" and fields["page"] == 3


def test_assistant_turn_only_returns_verified_results_to_current_admin():
    who = SimpleNamespace(actor_type=ActorType.CONSOLE_ADMIN, actor_id="7", roles=("admin",),
                          authenticated_by="mysql_admin_session", channel=AGENT)
    live = replace(ACCESS.for_channel(AGENT), super_admin=True)
    identity = Mock()
    calls = []
    revoke = False

    def invoke(operation, params, principal, request_id):
        assert operation == OPERATION and principal["actor_id"] == "7"
        calls.append(params)
        if revoke:
            identity.for_actor.return_value = ACCESS.for_channel(AGENT)
        label = dict(ACCOUNTS["ronghui"])["price_default"]
        return {"ok": True, "data": {**params, "account": label, "status": "read", "total": 1,
                "fetched_at": "2026-12-30 10:20:30", "menu": "问题件管理/收到问题件查询", "max_days": 7,
                "scope_note": SCOPE_NOTES["问题件管理/收到问题件查询"],
                "date_basis": "登记日期", "requires_waybill": False, "waybill_filter": True,
                "page_size": 20, "has_more": False, "columns": [{"field": "state", "title": "状态"},
                    {"field": "BILL_CODE", "title": "运单号"}, {"field": "REGISTER_DATE", "title": "登记日期"}],
                "rows": [{"state": "合成已核对", "BILL_CODE": "R12345678901", "REGISTER_DATE": "2026/12/29 19:20:20"}]}}

    identity.for_actor.return_value = ACCESS.for_channel(AGENT)
    actions = BusinessActions(invoke=invoke, cs_accounts=lambda: [], identity_access=identity)
    chat = ChatTextQueries(None, business_actions=actions, today=lambda: TODAY)
    query = "查昨天融辉大祥站的收到问题件"
    assert chat.reply(who, query, "1").audit_error_code == "PRIVATE_CHAT_ONLY"
    with chat_scope("private"):
        assert not chat.reply(who, query, "2").tool_calls
        assert not calls
        identity.for_actor.return_value = live
        response = chat.reply(who, query, "3")
        assert response.audit_error_code is None and "合成已核对" in response.content
        assert len(calls) == response.tool_calls == 1
        revoke = True
        response = chat.reply(who, query, "4")
        assert response.audit_error_code == "REPORT_QUERY_FAILED"
        assert "合成已核对" not in response.content and len(calls) == 2


@pytest.mark.parametrize("text", [
    "查昨天百世路由查询 目的地湖南省/长沙市/雨花区",
    "查询昨天百世路由查询到湖南省/长沙市/雨花区",
    "帮我查昨天百世到湖南省/长沙市/雨花区的路由",
])
def test_route_requires_one_destination_and_shows_the_queried_district(text):
    args = page_chat.page_args(text, TODAY)
    assert args == dict(platform="best", account_id="best_default", report="路由查询", destination="湖南省/长沙市/雨花区",
                        action="query", page=1, date_from="2026-12-29", date_to="2026-12-29")
    reply = page_chat.report_text(dict(args, fetched_at="2026-12-30 09:00:00", rows=[], date_basis="星期"))
    assert "湖南省/长沙市/雨花区" in reply and "无数据" in reply
    for unsafe in ("查百世路由查询", "查百世路由查询到雨花区", text + "第2页", text + "和湖南省/长沙市/岳麓区"):
        with pytest.raises(ToolProblem):
            page_chat.page_args(unsafe, TODAY)


@pytest.mark.parametrize("words,report", [
    ("收到的问题件", "本公司问题件处理"),
    ("本公司问题件处理（接收方）", "本公司问题件处理"),
    ("登记的问题件", "本公司问题件处理（登记方）"),
    ("发出的问题件", "本公司问题件处理（登记方）"),
    ("本公司问题件处理（登记方）", "本公司问题件处理（登记方）"),
])
def test_best_issues_require_one_read_direction_and_keep_the_waybill(words, report):
    args = page_chat.page_args(f"查昨天百世{words}，运单号82900000001", TODAY)
    assert args == dict(platform="best", account_id="best_default", report=report, action="query", page=1,
                        date_from="2026-12-29", date_to="2026-12-29", waybill_no="82900000001")


def test_best_issue_questions_do_not_submit_or_guess_a_role():
    for text in ("查百世问题件", "查百世收到和登记的问题件", "查百世收到的问题件和登记的问题件"):
        with pytest.raises(ToolProblem):
            page_chat.page_args(text, TODAY)
    assert page_chat.page_args("给百世登记问题件", TODAY) is None
    assert page_chat.page_args("查询百世问题件登记（历史）", TODAY)["report"] == "问题件登记（历史）"


@pytest.mark.parametrize("scope,account,received,reported", [
    ("融辉操作场", "ronghui_default", "收到问题件查询", "登记问题件查询"),
    ("融辉大祥站", "price_default", "收到问题件查询", "登记问题件查询"),
    ("融辉大祥S站", "ronghui_daxiang_s", "收到问题件查询", "登记问题件查询"),
    ("融辉自提部", "ronghui_self_pickup_problem", "收到问题件查询", "登记问题件查询"),
    ("韵达", "yunda_default", "问题件查询（发布给我的）", "问题件查询（我发布的）"),
    ("百世", "best_default", "本公司问题件处理", "本公司问题件处理（登记方）"),
])
def test_issue_directions_use_the_same_words_across_original_menus(scope, account, received, reported):
    for phrase, target in (("收到的问题件", received), ("登记的问题件", reported), ("发出的问题件", reported)):
        args = page_chat.page_args(f"查昨天{scope}的{phrase}", TODAY)
        assert args["account_id"] == account and args["report"] == target and args["action"] == "query"
        assert args["date_from"] == args["date_to"] == "2026-12-29"
    for ambiguous in (f"查{scope}问题件", f"查{scope}收到和发出的问题件"):
        with pytest.raises(ToolProblem):
            page_chat.page_args(ambiguous, TODAY)
    assert page_chat.page_args(f"上传{scope}的问题件", TODAY) is None
    assert page_chat.page_args(f"发布{scope}的问题件", TODAY) is None
