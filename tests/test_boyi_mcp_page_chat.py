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
from shared.platform_reports import ACCOUNTS, OPERATION, PROBLEM_REPORTS, SCOPE_NOTES
from shared.problem_registration import account_options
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


@pytest.mark.parametrize("query", [
    "查昨天融辉大祥站的收到问题件", "查昨天融辉大祥站单号R12345678901有没有收到过问题件",
    "查昨天融辉大祥站单号R12345678901是否上传过问题件",
])
def test_assistant_turn_only_returns_verified_results_to_current_admin(query):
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
        menu = "问题件管理/" + params["report"]
        return {"ok": True, "data": {**params, "account": label, "status": "read", "total": 1,
                "fetched_at": "2026-12-30 10:20:30", "menu": menu, "max_days": 7,
                "scope_note": SCOPE_NOTES[menu],
                "date_basis": "登记日期", "requires_waybill": False, "waybill_filter": True,
                "page_size": 20, "has_more": False, "columns": [{"field": "state", "title": "状态"},
                    {"field": "BILL_CODE", "title": "运单号"}, {"field": "REGISTER_DATE", "title": "登记日期"}],
                "rows": [{"state": "合成已核对", "BILL_CODE": "R12345678901", "REGISTER_DATE": "2026/12/29 19:20:20"}]}}

    identity.for_actor.return_value = ACCESS.for_channel(AGENT)
    actions = BusinessActions(invoke=invoke, cs_accounts=lambda: [], identity_access=identity)
    chat = ChatTextQueries(None, business_actions=actions, today=lambda: TODAY)
    assert chat.reply(who, query, "1").audit_error_code == "PRIVATE_CHAT_ONLY"
    with chat_scope("private"):
        assert not chat.reply(who, query, "2").tool_calls
        assert not calls
        identity.for_actor.return_value = live
        response = chat.reply(who, query, "3")
        assert response.audit_error_code is None and "合成已核对" in response.content
        assert len(calls) == response.tool_calls == 1
        if "单号" in query:
            direction = int("上传" in query)
            assert calls[0] == dict(platform="ronghui", account_id="price_default", action="query", page=1,
                                    report=PROBLEM_REPORTS["ronghui"][direction], waybill_no="R12345678901",
                                    date_from="2026-12-29", date_to="2026-12-29")
            assert ("收件记录", "登记记录")[direction] in response.content and "未上传或登记" in response.content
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


@pytest.mark.parametrize("question,platform,account,role,number,start", [
    ("帮我查近 7 天融辉大祥站单号 R12345678901 有没有登记过问题件？",
     "ronghui", "price_default", 1, "R12345678901", "2026-12-24"),
    ("查看昨天融辉邵阳大祥s站的运单号：r12345678901是否已接收过问题件。",
     "ronghui", "ronghui_daxiang_s", 0, "R12345678901", "2026-12-29"),
    ("查询韵达运单号123456789最近七天是否上传过问题件", "yunda", "yunda_default", 1, "123456789", "2026-12-24"),
    ("查最近7天韵达问题件登记记录，单号123456789", "yunda", "yunda_default", 1, "123456789", "2026-12-24"),
    ("查看昨天百世单号82900000001的问题件登记记录", "best", "best_default", 1, "82900000001", "2026-12-29"),
    ("查昨天百世快运网点运单号82900000001是否收到过问题件", "best", "best_default", 0, "82900000001", "2026-12-29"),
    ("查2026-12-24至2026-12-30融辉操作场问题件登记查重，单号R12345678901",
     "ronghui", "ronghui_default", 1, "R12345678901", "2026-12-24"),
])
def test_prior_problem_question_scopes(question, platform, account, role, number, start):
    args = page_chat.page_args(question, TODAY)
    end = "2026-12-30" if start == "2026-12-24" else start
    assert args == dict(platform=platform, account_id=account, report=PROBLEM_REPORTS[platform][role],
                        action="query", page=1, date_from=start, date_to=end, waybill_no=number)
    assert page_chat.page_args(question.rstrip("？。") + "第2页", TODAY) == {**args, "page": 2}
    phrase = page_chat.report_text(dict(args, fetched_at="2026-12-30 11:00:00", rows=[], date_basis="登记时间"))
    assert start in phrase and end in phrase and "无数据" in phrase and "不能据此重复提交" in phrase


@pytest.mark.parametrize("account", account_options(), ids=lambda row: row["account_id"])
def test_question_from_review_matches_current_account(account):
    p = account["platform"]
    number = {"ronghui": "R12345678901", "yunda": "123456789", "best": "82000000001"}[p]
    label = account["label"].replace(" · ", "")
    query = page_chat.page_args(f"查近7天{label}单号{number}有没有登记过问题件", TODAY)
    assert query["platform"] == p and query["account_id"] == account["account_id"]
    assert query["report"] == PROBLEM_REPORTS[p][1] and query["waybill_no"] == number
    assert query["date_from"] == "2026-12-24" and query["date_to"] == TODAY.isoformat()


@pytest.mark.parametrize("text", [
    "查韵达单号123456789有没有登记过问题件", "查近7天融辉单号R12345678901有没有登记过问题件",
    "查近7天融辉大祥站是否登记过问题件", "查近7天韵达单号R12345678901是否登记过问题件",
    "查近7天韵达百世单号123456789是否登记过问题件", "查近7天单号123456789是否登记过问题件",
    "查昨天韵达单号123456789和单号123456780有没有登记过问题件",
    "查昨天韵达单号123456789收到和登记的问题件", "查昨天韵达单号123456789有没有登记过问题件然后提交",
    "查昨天韵达单号1234 56789有没有登记过问题件", "查昨天韵达登记的问题件单号1234 56789",
    "查昨天韵达运单 号：1234 56789是否已登记过问题件",
    "查昨天融辉大祥站单号R1234567890有没有登记过问题件", "查昨天韵达单号123456789的问题件登记记录，单号123456790",
    "查昨天融辉大单号R12345678901祥站是否登记过问题件", "查昨天韵达运单号X123456789是否登记过问题件",
    "查2026-12-22至2026-12-30百世单号82900000001是否收到过问题件",
    "查昨天韵达单号123456789有没有登记过问题件，问题件内容是箱损",
])
def test_problem_history_never_joins_or_guesses_input(text):
    with pytest.raises(ToolProblem):
        page_chat.page_args(text, TODAY)
    assert page_chat.page_args("帮我上传融辉大祥站单号R12345678901的问题件", TODAY) is None


_IMAGES = "查近7天融辉大祥站收到的单号R12345678901问题件各列了几张图"
_REPLIES = "查昨天韵达发布的单号310000001问题件有几条回复"


@pytest.mark.parametrize("message,source,answer", [
    (_IMAGES, "received", "列出 2 张图片"),
    ("查昨天融辉大祥站单号R12345678901登记的问题件图片数量", "registered", "列出 2 张图片"),
    (_REPLIES, "published", "2 条回复"),
    ("查昨天韵达运单号310000001收到的问题件有多少条回复", "query", "2 条回复"),
])
def test_problem_counts_by_record_for_one_private_account(message, source, answer):
    who = SimpleNamespace(actor_type=ActorType.CONSOLE_ADMIN, actor_id="7", roles=("admin",),
                          authenticated_by="mysql_admin_session", channel=AGENT)
    identity = Mock()
    identity.for_actor.return_value = replace(ACCESS.for_channel(AGENT), super_admin=True)
    args = page_chat._detail_args(message, TODAY)
    account = {key: args[key] for key in ("platform", "account_id")}
    selected = [account]
    calls = []
    failure = None

    def invoke(operation, params, principal, request_id):
        assert principal["actor_id"] == "7" and request_id
        assert all(params[key] == value for key, value in account.items())
        assert params["waybill_no"] == args["waybill_no"]
        calls.append(operation)
        data = {**account, "ok": True}
        if operation == "customer-service-query":
            assert params["direction"] == args["direction"] and params["page"] == 1
            assert params.get("current_site_only", False) == (account["platform"] == "ronghui")
            rows = [] if failure == "empty" else [
                {**account, "source_direction": source, "external_id": str(1000 + i),
                 "waybill_no": args["waybill_no"], "registered_at": f"2026-12-29 10:2{i}:00"}
                for i in (0, 2)]
            data.update(action="query", rows=rows, stats={"total": len(rows), "returned": len(rows),
                        "current_site_only": True, "total_authoritative": True})
        else:
            assert operation == "customer-service-detail" and params["source_direction"] == source
            count = int(params["external_id"]) - 1000
            data.update(action="detail", external_id=params["external_id"])
            number = "999999999" if count and failure == "wrong" else args["waybill_no"]
            if account["platform"] == "ronghui":
                data.update(item={**params, "waybill_no": number}, details=[{}, {"attachments": [
                    {"is_image": True, "path": "internal-only"}] * count}])
            else:
                data.update(details={"prob_main_id": int(params["external_id"]), "ship_no": number,
                                     "reply": [{"reply_text": "internal-only"}] * count})
            if count and failure == "revoke":
                identity.for_actor.return_value = ACCESS.for_channel(AGENT)
            if not count and failure == "deselect":
                selected.clear()
        return {"ok": True, "data": data}

    actions = BusinessActions(invoke=invoke, cs_accounts=lambda: selected, identity_access=identity)
    chat = ChatTextQueries(None, business_actions=actions, today=lambda: TODAY)
    assert chat.reply(who, message, "group").audit_error_code == "PRIVATE_CHAT_ONLY"
    assert not calls
    with chat_scope("private"):
        response = chat.reply(who, message, "1")
        assert response.audit_error_code is None and answer in response.content
        assert "2026-12-29 10:20:00" in response.content and "2026-12-29 10:22:00" in response.content
        assert ("列出 0 张图片" if account["platform"] == "ronghui" else "0 条回复") in response.content
        assert "internal-only" not in response.content and "1002" not in response.content
        assert "未上传" in response.content and "problem_ref" not in response.content
        assert ("问题件发布页" in response.content) == (source == "published")
        assert calls == ["customer-service-query", "customer-service-detail", "customer-service-detail"]
        assert response.tool_calls == 3 and response.decisions[0].action_id == "logistics.problem_details"
        for failure in ("empty", "wrong", "deselect", "revoke", "denied"):
            calls.clear()
            selected[:] = [account]
            response = chat.reply(who, message, failure)
            assert "2026-12-29 10:20:00" not in response.content and answer not in response.content
            if failure == "empty":
                assert response.audit_error_code is None and "无数据" in response.content
            else:
                assert response.audit_error_code == "REPORT_QUERY_FAILED" and "无数据" not in response.content
            assert len(calls) == response.tool_calls == {
                "empty": 1, "wrong": 3, "deselect": 2, "revoke": 3, "denied": 0}[failure]


@pytest.mark.parametrize("text", [
    _IMAGES.replace("大祥站", ""), _IMAGES.replace("近7天", ""), _IMAGES.replace("收到", "上传"),
    _IMAGES.replace("收到", "收单号R12345678901到"), _REPLIES.replace("310000001", "3100 00001"),
    _IMAGES.replace("几张图", "几条回复"), _REPLIES.replace("几条回复", "几张图"),
    _REPLIES.replace("发布", "我发布"), _REPLIES.replace("发布", "发布和收到"),
    "查昨天百世收到的单号82900000001问题件有几张图", "查昨天韵达单号310000001问题件有几条回复",
    "查昨天融辉大祥站单号R12345678901，单号R12345678902收到的问题件有几张图",
])
def test_mismatched_counts_must_not_fall_back_to_other_queries(text):
    with pytest.raises(ToolProblem):
        page_chat._detail_args(text, TODAY)
    assert page_chat._detail_args("帮我上传融辉大祥站单号R12345678901的问题件", TODAY) is None


def test_problem_details_block_trials_and_duplicate_accounts():
    import asyncio

    who = SimpleNamespace(actor_id="7", roles=("admin",))
    access = Mock()
    access.for_actor.return_value = replace(ACCESS.for_channel(AGENT), super_admin=True)
    invoke = Mock()
    before_read = Mock()
    args = page_chat._detail_args(_IMAGES, TODAY)
    for trial, amount in ((True, 1), (False, 0), (False, 2)):
        actions = BusinessActions(invoke=invoke, cs_accounts=lambda: [args] * amount, identity_access=access)
        with chat_scope("private"), pytest.raises(ToolProblem):
            asyncio.run(actions.turn(who, trial=trial).read_problem_details(args, before_read))
    invoke.assert_not_called()
    before_read.assert_not_called()


def test_console_message_api_dispatches_bill_and_issue_once_without_model_or_write():
    import asyncio
    from uuid import uuid4

    from agent.boyi_mcp import prepayment
    from agent.harness.sessions import InMemoryHarnessSessionRepository
    from agent.harness_api import (HarnessMessageRequest, HarnessSessionRequest, create_harness_session_response,
                                   post_harness_message_response)
    from agent.harness_application import HarnessConversationService
    from agent.orchestration.models import Actor
    from tests.test_boyi_mcp_prepayment import fixture as bill_response

    who = Actor(ActorType.CONSOLE_ADMIN, "7", roles=("admin",), authenticated_by="mysql_admin_session")
    account = {"platform": "yunda", "account_id": "yunda_default"}
    identity = Mock()
    identity.for_actor.return_value = replace(ACCESS.for_channel(AGENT), super_admin=True)
    calls = []

    def invoke(operation, params, principal, request_id):
        assert principal == {"actor_id": "7", "roles": ["admin"]} and request_id
        calls.append(operation)
        if operation == prepayment.OPERATION:
            return bill_response(params)
        assert params["platform"] == "yunda" and params["account_id"] == "yunda_default"
        data = {**account, "ok": True}
        if operation == "customer-service-query":
            assert params["direction"] == "my_published" and params["waybill_no"] == "310000001"
            data.update(action="query", rows=[{**account, "waybill_no": "310000001", "external_id": "847",
                        "source_direction": "published", "registered_at": "2026-12-29 11:22:33"}],
                        stats={"total": 1, "returned": 1, "total_authoritative": True})
        else:
            assert operation == "customer-service-detail" and params["external_id"] == "847"
            data.update(action="detail", external_id="847", details={
                "prob_main_id": 847, "ship_no": "310000001", "reply": [{"reply_text": "本次不展示"}]})
        return {"ok": True, "data": data}

    actions = BusinessActions(invoke=invoke, cs_accounts=lambda: [account], identity_access=identity)
    chat = ChatTextQueries(None, business_actions=actions, today=lambda: TODAY)
    factory = Mock(side_effect=AssertionError("unexpected model dispatch"))
    service = HarnessConversationService(repository=InMemoryHarnessSessionRepository(), text_queries=chat,
                                         identity_access=identity, sidecar_factory=factory)
    providers = dict(conversation_provider=lambda: service, actor_provider=lambda _: who, tools_provider=lambda *_: [])

    async def check():
        start = await create_harness_session_response(HarnessSessionRequest(request_uuid=str(uuid4())), None, **providers)

        async def send(message, request_id):
            body = HarnessMessageRequest(session_id=start["data"]["session_id"], message=message, request_uuid=request_id)
            result = await post_harness_message_response(body, None, **providers)
            assert result["ok"] and not result["data"]["plugin_invocations"]
            return result["data"]

        bills = await send("查询今天的预付款账单", str(uuid4()))
        assert "韵达分部" in bills["assistant_message"] and "百世" in bills["assistant_message"]
        assert bills["tool_calls"] == len(calls) == 7
        uid = str(uuid4())
        one = await send(_REPLIES, uid)
        assert one["tool_calls"] == 2 and "1 条回复" in one["assistant_message"] and "本次不展示" not in str(one)
        assert (await send(_REPLIES, uid))["message_id"] == one["message_id"]
        identity.for_actor.return_value = ACCESS.for_channel(AGENT)
        denied = await send(_REPLIES, str(uuid4()))
        assert "1 条回复" not in denied["assistant_message"] and denied["tool_calls"] == 0
        assert calls[7:] == ["customer-service-query", "customer-service-detail"]
        factory.assert_not_called()

    asyncio.run(check())
