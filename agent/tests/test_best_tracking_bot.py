"""BEST tracking through the existing fixed chat command and scoped read path."""

import asyncio
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent.direct_readers import invoke_registered_reader
from agent.direct_tool_router import direct_tool_request_from_text, format_track_waybill_reply
from agent.orchestration.models import Actor, ActorType
from agent.tms_runtime import dispatch, routes
from agent.tms_runtime.errors import TMSAuthStateError
from agent.tool_registry import ToolRegistry
from feishu import message_handler
from tools import tms_tool, track_waybill_tool

MAIN = "82900000001"
CHILD = MAIN + "001"


@pytest.mark.parametrize("prefix", ["", "查物流 ", "百世 ", "百世快运：", "百世单号", "查百世快运单号 "])
def test_best_fixed_command(prefix):
    request = direct_tool_request_from_text(prefix + MAIN)
    assert request["tool_name"] == "track_waybill"
    assert request["params"] == {"provider": "best", "tracking_number": MAIN}
    assert "local_result" not in request


def test_explicit_carrier_wins_for_numeric_overlap():
    assert direct_tool_request_from_text("韵达 " + MAIN)["params"]["provider"] == "yunda"
    assert direct_tool_request_from_text("百世 71000000001")["params"]["provider"] == "best"
    assert direct_tool_request_from_text("百世 12345")["local_result"]["error_code"] == "INVALID_TRACKING_NUMBER"


def _result(**fields):
    return {"type": "best", "tracking_number": MAIN, "route_rows": [], **fields}


def _read_via_bot(provider_response, number=MAIN):
    """Run the real reader, capability, HTTP route and dispatcher in isolation."""
    from agent.tms_runtime.scripts import best_waybill_tracking

    app = FastAPI()
    app.include_router(routes.router)
    registry = ToolRegistry()

    class Bot:
        async def execute_tool(self, tool_name, params, **kwargs):
            return await invoke_registered_reader(
                catalog=registry, name=tool_name, arguments=params,
                actor=Actor(ActorType.FEISHU_USER, "test-user", ("admin",), authenticated_by="feishu_admin_binding"),
                source="feishu", handler=track_waybill_tool.run_track_waybill,
            )

    def account(params, *, default_system, **kwargs):
        assert default_system == "best"
        return {**params, "account_id": "test-best", "session_profile": "best_test"}

    def post(url, *, timeout, **kwargs):
        assert timeout > 0
        return client.post(url, **kwargs)

    def query(method, url, *, json, **kwargs):
        assert method == "POST" and url == best_waybill_tracking.TRACE_URL
        assert json == {"codeList": [number]}
        if isinstance(provider_response, Exception):
            raise provider_response
        return provider_response

    with (
        TestClient(app) as client,
        patch.object(tms_tool.httpx, "post", post),
        patch.object(dispatch, "resolve_account_params", side_effect=account),
        patch.object(best_waybill_tracking, "get_session_broker") as broker,
        patch.object(track_waybill_tool, "get_waybill_tracking_cache") as cache,
        patch.object(track_waybill_tool, "_merge_feishu_arrival_if_needed") as sheet,
        patch("feishu.bot.get_agent_core", return_value=Bot()),
        patch.object(message_handler, "get_pending", return_value=None),
        patch.object(message_handler, "set_pending") as pending,
        patch.object(message_handler, "_get_admin") as get_admin,
        patch.object(message_handler, "_post_admin") as post_admin,
        patch.object(message_handler, "_reply_text") as reply,
    ):
        broker.return_value.request_original_page.side_effect = query
        asyncio.run(message_handler._process_and_reply(number, "test-user", "test-chat"))
    broker.assert_called_once_with("best_test")
    broker.return_value.request_original_page.assert_called_once()
    for unused in (cache, sheet, pending, get_admin, post_admin):
        unused.assert_not_called()
    messages = [call.args[1] for call in reply.await_args_list]
    assert len(messages) == 2 and messages[0] == "正在查询单号：" + number
    return messages[1]


def test_ten_digit_master_starting_with_eight_is_queried_as_best():
    number = "8100000001"
    reply = _read_via_bot({"code": "200", "voList": [{
        "code": number, "transOrderVo": {"code": number, "cargo": "测试品"},
        "scanList": [{"code": number, "scanCode": number, "scanDate": "2026-01-01 12:30:00",
                      "scanTypeName": "揽收", "scanSiteName": "测试始发站"}],
    }]}, number)
    assert number in reply and "百世快运" in reply and "测试品" in reply and "揽收" in reply


def test_best_bot_displays_latest_and_first_scan_and_same_order_details():
    reply = _read_via_bot({"code": "200", "voList": [{
        "code": MAIN,
        "transOrderVo": {
            "code": MAIN, "cargo": "测试品", "pack": "木箱", "amount": 2, "dispSiteName": "测试目的站",
            "paymentType": "到付", "paymentFee": "18.50", "codMoney": 123, "serviceMode": "派送",
            "acceptPerson": "示例收件人", "acceptPhone": "00000000001", "acceptAddress": "示例地址",
            "actualWeight": 88, "weight": "12.50", "grossWeight": 99,
        },
        "scanList": [
            {"code": MAIN, "scanCode": MAIN, "scanDate": "2026-01-01 12:30:00",
             "scanTypeName": "揽收", "scanSiteName": "测试始发站"},
            {"code": MAIN, "scanCode": MAIN, "scanDate": "2026-01-02 09:00:00",
             "scanTypeName": "签收", "scanSiteName": "测试目的站"},
        ],
    }]})
    assert "百世快运" in reply and "货物名称：测试品\n包装类型：木箱\n货物件数：2 件" in reply
    assert "货物件数：2 件\n计费重量：12.50 公斤\n目的站点：测试目的站" in reply
    assert "结算重量" not in reply
    assert "目的站点：测试目的站\n派送方式：派送\n付款方式：到付\n到付金额：18.50 元" in reply
    assert "收货人：示例收件人 00000000001\n收货地址：示例地址" in reply
    assert "123 元" not in reply and "88 公斤" not in reply and "99 公斤" not in reply
    assert reply.index("最新路由") < reply.index("签收") < reply.index("最早路由") < reply.index("揽收")
    assert "开单" not in reply and "货物跟踪查询电话" not in reply


@pytest.mark.parametrize(("response", "expected"), [
    (TMSAuthStateError("AUTH_REQUIRED", "登录态已失效"), "微信扫码登录百世快运"),
    (TMSAuthStateError("AUTH_PENDING_CODE", "等待扫码"), "微信扫码登录百世快运"),
    (TMSAuthStateError("AUTH_UNAVAILABLE", "服务异常"), "暂不可用"),
    (TMSAuthStateError("ACCOUNT_BINDING_INVALID", "百世账号不唯一"), "百世账号不唯一"),
    ({"code": "200"}, "未返回有效的运单列表"),
])
def test_best_bot_failed_lookup_never_displays_an_empty_route_or_starts_sms(response, expected):
    reply = _read_via_bot(response)
    assert expected in reply and "暂无" not in reply and "韵达" not in reply


@pytest.mark.parametrize("payload", [_result(type="yunda"), _result(tracking_number=CHILD), _result(route_rows=None)])
def test_best_reader_rejects_wrong_carrier_number_or_missing_scans(payload):
    with patch.object(track_waybill_tool, "call_http_service", return_value={"ok": True, "data": payload}):
        result = track_waybill_tool.run_track_waybill({"tracking_number": MAIN})
    assert result["error"] and "raw" not in result


@pytest.mark.parametrize(("weight", "expected"), [(0, "0 公斤"), (None, "无数据"), ("坏数据", "重量格式异常")])
def test_best_billable_weight_never_uses_physical_or_volume_weight(weight, expected):
    from agent.tms_runtime.scripts.best_waybill_tracking import build_tracking_result

    order = {"code": MAIN, "weight": weight, "actualWeight": "44", "grossWeight": "88"}
    data = build_tracking_result({"voList": [{"code": MAIN, "transOrderVo": order, "scanList": []}]}, MAIN)
    reply = format_track_waybill_reply({"success": True, "data": data})
    assert f"计费重量：{expected}" in reply and "结算重量" not in reply
    assert "44 公斤" not in reply and "88 公斤" not in reply


def test_best_child_displays_only_available_scan_once():
    data = _result(tracking_number=CHILD, route_rows=[{"scan_time": "2026-01-01 09:00:00", "description": "揽收"}])
    reply = format_track_waybill_reply({"success": True, "data": data})
    assert reply.count("揽收") == 1 and "最早路由" not in reply and "无数据" not in reply


def test_best_no_match_is_different_from_an_order_without_scans():
    missing = format_track_waybill_reply({"success": True, "data": _result(found=False)})
    empty = format_track_waybill_reply({"success": True, "data": _result(waybill_stub={"goods_name": "测试品"})})
    assert "百世快运未查到该单号" in missing and "暂无扫描" not in missing
    assert "暂无扫描" in empty and "货物名称：测试品" in empty and "未查到" not in empty
    assert "包装类型：无数据" in empty and "货物信息" not in missing
