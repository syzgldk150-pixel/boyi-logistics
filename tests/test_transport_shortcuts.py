"""Offline tests for deterministic chat reads and their shared authorization path."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent.channel_chat import reply_to_feishu
from agent.chat_text_queries import ChatTextQueries
from agent.core import AgentCore
from agent.direct_tool_router import direct_tool_request_from_text, is_reserved_feishu_command_text
from agent.orchestration.models import Actor, ActorType
from agent.transport_shortcuts import parse_transport_shortcut
from tests.chat_runtime_support import configure_chat
from tests.identity_support import granted
from tests.test_identity_interfaces import MutableAuthority


def _payload(number="977808459", *, status="派送中", **values):
    return {
        "type": "yunda", "tracking_number": number,
        "route_rows": [{"scan_time": "2026/9/7 9:17", "scan_station": "示例站", "status": status,
                        "description": "内部说明不得输出", "contact": "网点电话不得输出"}],
        "summary": {"route_count": 1, "status": status},
        "waybill_stub": {"recipient_name": "客户姓名不得输出", "recipient_address": "客户地址不得输出"},
        **values,
    }


def _read(reader, message):
    return ChatTextQueries(reader).reply("actor", message, "event")


@pytest.mark.parametrize("message, platform, code, signed", [
    ("麻烦帮我查下韵达 977808459 现在到哪里了？", "yunda", "977808459", False),
    ("请问 r00014513348 这票签了没", "ronghui", "R00014513348", True),
    ("查询百世快运物流轨迹：82345678901", "best", "82345678901", False),
    ("韵达 82345678901 是否已签收", "yunda", "82345678901", True),
    ("帮我看一下这票融辉 R00014513348 的签收情况", "ronghui", "R00014513348", True),
    ("查一下快递单号977808459", "yunda", "977808459", False),
    ("查件 82345678901", "best", "82345678901", False),
])
def test_recognize_whole_request_and_use_shared_provider_rules(message, platform, code, signed):
    query = parse_transport_shortcut(message)
    assert not query.clarification and query.sign_status is signed
    assert [t.params() for t in query.tickets] == [{"provider": platform, "tracking_number": code}]
    assert is_reserved_feishu_command_text(message)


@pytest.mark.parametrize("message", [
    "查一下 AI", "查 2026", "这票运单什么状态", "这单签收了吗", "这个件到哪了", "不查韵达 977808459", "不要查韵达 977808459，977808460", "不要帮我查件",
    "韵达 977808459 不用查了", "签收 977808459", "请帮我签收韵达 977808459", "补签收 977808459",
    "查韵达 977808459 然后签收", "查件 977808459 和打印 977808460", "上传回单 977808459",
    "查完改地址 977808459", "取消查件 977808459", "帮我查 977808459 并确认开单",
    "查韵达 977808459 后付款", "查件 977808459 并支付 12 元", "查询运费 977808459",
    "这票 977808459 驳回了吗", "韵达 977808459 发给小王", "你能查运单吗", "签收", "打印",
])
def test_non_queries_never_become_tracking_or_implicit_quotes(message):
    assert parse_transport_shortcut(message) is None
    assert direct_tool_request_from_text(message) is None
    reader = Mock()
    _read(reader, message)
    reader.assert_not_called()


@pytest.mark.parametrize("message, reason", [
    ("帮我查一下物流", "运单号"), ("签收了吗？", "运单号"),
    ("查询韵达 977808459 和百世 82345678901", "一个平台"),
    ("查件 977808459、977808460", "一个平台"), ("977808459，977808460", "一个平台"),
    ("查韵达 977808459、R00014513348", "第 2 票"), ("查件 13800000000", "手机号"),
    ("查韵达 977808459、977808459", "重复"),
    ("韵达 " + " ".join(str(977808459 + i) for i in range(6)), "最多"),
    ("查件 " + "2" * 41, "过长"),
])
def test_ambiguous_requests_clarify_before_any_read(message, reason):
    reader = Mock()
    reply = _read(reader, message)
    assert reason in reply.content and reply.tool_calls == 0
    reader.assert_not_called()


def test_batch_preempts_price_parsing_and_returns_individual_sanitized_results_in_order():
    text = "查一下韵达 977808459，977808460，977808461 的签收状态"
    assert direct_tool_request_from_text("查韵达 977808459，977808460") is None
    reader = Mock(side_effect=[
        {"success": True, "data": _payload(status="签收")},
        {"success": False, "error": "原站错误不得输出"},
        {"success": True, "data": _payload("977808461")},
    ])
    reply = _read(reader, text)
    assert reply.tool_calls == 3 and reply.audit_error_code == "FIXED_QUERY_FAILED"
    assert "不得输出" not in reply.content
    first, second, third = reply.content.splitlines()
    assert "977808459" in first and "示例站 签收" in first
    assert "977808460" in second and "查询失败" in second
    assert "977808461" in third and "无法据此确认签收" in third
    assert len({call.args[3] for call in reader.call_args_list}) == 3
    assert [call.args[:3] for call in reader.call_args_list] == [
        ("actor", "track_waybill", {"provider": "yunda", "tracking_number": str(977808459 + i)})
        for i in range(3)
    ]


@pytest.mark.parametrize("update", [
    {"type": "best"}, {"tracking_number": "977808460"}, {"summary": {"route_count": 2}},
    {"route_rows": [{"scan_time": "2026-02-31 12:00:00"}]},
    {"route_rows": [{"scan_time": "2026-10-05 12:00:00", "status": "签收"}],
     "summary": {"route_count": 1, "status": "未签收"}},
    {"route_rows": [{"scan_time": "2026-10-05 12:00:00", "status": "签收", "description": "已撤销签收"}],
     "summary": {"route_count": 1, "status": "签收"}},
    {"route_rows": [{"scan_time": "2026-10-05 12:00:00", "status": "签收"},
                    {"scan_time": "2026-10-05 12:00:00", "status": "拒签"}],
     "summary": {"route_count": 2}},
])
def test_mismatched_or_unreliable_data_never_claims_an_answer(update):
    reply = _read(Mock(return_value={"success": True, "data": _payload(**update)}), "977808459 签收了吗")
    assert reply.audit_error_code == "FIXED_QUERY_FAILED"
    assert "最新扫描 2026" not in reply.content and "未查到" not in reply.content


def test_scan_sorting_and_no_records_differ_from_query_failure():
    rows = [{"scan_time": "2026-09-07 13:00:00", "status": "到达"},
            {"scan_time": "2026/10/4 9:02", "status": "签收"}]
    reader = Mock(side_effect=[
        {"success": True, "data": _payload(route_rows=rows, summary={"route_count": 2})},
        {"success": True, "data": _payload("977808460", route_rows=[], summary={"route_count": 0})},
    ])
    reply = _read(reader, "韵达 977808459、977808460 签收了吗")
    assert "2026-10-04 09:02:00 签收" in reply.content and "暂无扫描记录" in reply.content
    assert not reply.audit_error_code


def test_deadline_stops_new_reads_without_replaying_completed_items(monkeypatch):
    monkeypatch.setattr("agent.chat_text_queries.monotonic", Mock(side_effect=[0, 0, 26]))
    reader = Mock(return_value={"success": True, "data": _payload()})
    reply = _read(reader, "韵达 977808459，977808460")
    assert "派送中" in reply.content and "等待时间" in reply.content
    assert reply.tool_calls == reader.call_count == 1 and reply.audit_error_code


def test_legacy_commands_and_explicit_prices_remain_intact():
    for text in ("查物流 977808459", "977808459", "百世 82345678901", "000777777"):
        assert direct_tool_request_from_text(text)["tool_name"] == "track_waybill"
    for text in ("湖南省示例市，100", "报价 湖南省示例市，100"):
        assert direct_tool_request_from_text(text)["tool_name"] == "quote_prices_v2"


def test_common_chat_reader_rechecks_permissions_per_ticket_and_never_calls_model():
    authority = MutableAuthority("ai.chat", "business.query")
    def read_once(params):
        authority.state = granted("ai.chat")
        return _payload(params["tracking_number"])
    handler = Mock(side_effect=read_once)
    core = AgentCore(direct_tool_runners={"track_waybill": handler})
    core.llm = SimpleNamespace(chat=AsyncMock(side_effect=AssertionError("no decision model")))
    service, calls = configure_chat(core, authority=authority)
    actor = Actor(ActorType.CONSOLE_ADMIN, "17", ("admin",), authenticated_by="mysql_admin_session")
    message = "帮我查韵达 977808459，977808460，977808461"
    result = asyncio.run(core.handle_message(message, actor=actor, source="console"))
    assert "派送中" in result["reply"] and "权限" in result["reply"] and "本批已停止" in result["reply"]
    assert len(calls) == 2 and handler.call_count == 1
    for channel in ("ou-test", "wechat:mock-device"):
        trusted = Actor(ActorType.FEISHU_USER, channel, ("admin",), authenticated_by="feishu_admin_binding")
        reply = reply_to_feishu(service, actor=trusted, chat_id=channel, event_id="test-event", message=message)
        assert "权限" in reply["reply"]
    assert len(calls) == 4 and handler.call_count == 1
    core.llm.chat.assert_not_awaited()
