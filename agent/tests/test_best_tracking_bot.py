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


def _read_via_bot(provider_response, number=MAIN, *, sites=None):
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

    pending_sites = dict(sites or {})

    def query(method, url, *, json=None, **kwargs):
        if url == best_waybill_tracking.SITE_URL:
            assert method == "POST" and set(kwargs["data"]) == {"siteId"}
            assert kwargs["allow_redirects"] is False and 0 < kwargs["timeout"] <= 10
            site_response = pending_sites.pop(kwargs["data"]["siteId"])
            if isinstance(site_response, Exception):
                raise site_response
            return site_response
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
    assert not pending_sites and broker.return_value.request_original_page.call_count == 1 + len(sites or {})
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
    assert "目的站点：测试目的站\n派送网点电话：运单缺少派送网点标识" in reply
    assert "派送方式：派送\n付款方式：到付\n到付金额：18.50 元" in reply
    assert "收货人：示例收件人 00000000001\n收货地址：示例地址" in reply
    assert "123 元" not in reply and "88 公斤" not in reply and "99 公斤" not in reply
    assert reply.index("最新路由") < reply.index("签收") < reply.index("最早路由") < reply.index("揽收")
    assert "开单" not in reply and "货物跟踪查询电话：测试目的站:缺少网点标识" in reply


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


def _trace():
    order = {"code": MAIN, "dispSiteName": "测试派送站", "dispSiteId": 751, "dispSiteCode": "D751",
             "salePhone": "13900000001", "sendPhone": "13900000002", "acceptPhone": "13900000003",
             "siteInternetPhoneVo": {"parentDispSiteExtensionPrefix": "13900000004,,,"}}
    scan = {"code": MAIN, "scanCode": MAIN, "scanSiteName": "中转站", "scanTypeName": "到件",
            "scanDate": "2026-01-01 12:30:00", "scanSiteId": 111}
    return {"code": 200, "voList": [{"code": MAIN, "transOrderVo": order, "scanList": [scan]}]}


def _site(**fields):
    return {"code": 200, "vo": {"id": 751, "code": "D751", "name": "测试派送站", "phone": "13800000000", **fields}}


def test_best_bot_preserves_service_numbers_and_distinguishes_extensions():
    reply = _read_via_bot(_trace(), sites={
        751: _site(internetPhone="400-000-1234；4000001234", phone="0731-12345678-11,12", salePhone="95000000123"),
    })
    assert "派送网点电话：400-000-1234、0731-12345678 转 11、0731-12345678 转 12、95000000123\n" in reply


def test_best_bot_checks_the_exact_dispatch_site_and_displays_only_its_numbers():
    reply = _read_via_bot(_trace(), sites={751: _site(salePhone="13800000000", internetPhone="0731-12345678,12345679")})
    assert "中转站" in reply
    assert "目的站点：测试派送站\n派送网点电话：0731-12345678、0731-12345679、13800000000\n" in reply
    assert reply.count("13800000000") == 1 and "13900000003" in reply
    assert not any(number in reply for number in ("13900000001", "13900000002", "13900000004"))


@pytest.mark.parametrize(("site", "notice"), [
    (_site(id=752), "与运单不一致"), (_site(code="D752"), "与运单不一致"), (_site(name="中转站"), "与运单不一致"),
    ({"vo": []}, "详情缺失"), (_site(phone=None), "无数据"), (_site(phone="138****0000"), "脱敏"),
    (_site(phone="13800000000\n不应显示"), "格式异常"), (TimeoutError("private"), "查询超时"),
    (TMSAuthStateError("AUTH_UNAVAILABLE", "private"), "响应异常"),
])
def test_best_bot_keeps_scans_without_guessing_the_phone(site, notice):
    reply = _read_via_bot(_trace(), sites={751: site})
    assert "中转站" in reply and "派送网点电话：" in reply and notice in reply
    assert not any(value in reply for value in ("13800000000", "13900000001", "13900000004", "private", "不应显示"))


def test_best_bot_does_not_attach_parent_contacts_to_a_child_or_wrong_order():
    data = _trace()
    item = data["voList"][0]
    item["code"] = item["scanList"][0]["scanCode"] = CHILD
    reply = _read_via_bot(data, CHILD)
    assert "中转站" in reply and "派送网点电话" not in reply
    assert "不匹配" in _read_via_bot(data, MAIN)


def _scan(id_, station, day, kind, other=None, code=MAIN):
    scan = {"code": MAIN, "scanCode": code, "scanTypeName": kind, "scanSiteId": id_,
            "scanSiteCode": f"D{id_}", "scanSiteName": station, "scanDate": f"2026-01-{day:02d} 12:30:00"}
    if other:
        scan.update(siteId=other[0], siteCode=f"D{other[0]}", siteName=other[1])
    return scan


def test_best_bot_lists_every_bracketed_site_by_route_and_keeps_the_destination_separate():
    data = _trace()
    data["voList"][0]["scanList"] = [
        _scan(20, "始发站", 1, "发件", (30, "中转站")),
        _scan(55, "途中站", 2, "到件", (20, "始发站")),
        _scan(40, "扫描站", 3, "到件", (30, "中转站")),
    ]
    reply = _read_via_bot(data, sites={
        751: _site(),
        20: _site(id=20, code="D20", name="始发站", phone="0731-12345678"),
        30: _site(id=30, code="D30", name="中转站", phone="95000000123"),
        40: _site(id=40, code="D40", name="扫描站", internetPhone="04710000000-12345,23456",
                  phone="13800000000", salePhone="13800000000"),
    })
    assert ("路由信息：【扫描站】到件，上一站【中转站】\n"
            "货物跟踪查询电话：扫描站:04710000000 转 12345、04710000000 转 23456、13800000000\n"
            "中转站:95000000123") in reply
    assert ("路由信息：【始发站】发往【中转站】\n"
            "货物跟踪查询电话：始发站:0731-12345678\n中转站:95000000123") in reply
    assert "目的站点：测试派送站\n派送网点电话：13800000000" in reply
    assert reply.count("13800000000") == 2 and "途中站" not in reply


def test_tied_scans_keep_their_own_site_and_failures_do_not_borrow_another_number():
    data = _trace()
    data["voList"][0]["scanList"] = [
        _scan(751, "测试派送站", 2, "到件", (40, "分拨站")),
        _scan(751, "不同网点", 2, "到件", (50, "上一站")),
        _scan(20, "起点", 1, "揽收", (60, "未展示的关联站")),
    ]
    reply = _read_via_bot(data, sites={
        751: _site(), 40: TimeoutError("private"),
        50: _site(id=50, code="D50", name="上一站", phone="0731-12345678"),
        20: _site(id=20, code="D20", name="起点", phone=""),
    })
    assert reply.count("最新路由") == 2
    assert "测试派送站:13800000000\n分拨站:查询超时" in reply
    assert "不同网点:网点信息与运单不一致\n上一站:0731-12345678" in reply
    assert "起点:无数据" in reply and "未展示" not in reply and "private" not in reply
    assert "派送网点电话：13800000000" in reply


def test_child_uses_only_its_own_scans_even_if_master_details_are_returned():
    data = _trace()
    data["voList"][0].update(code=CHILD, scanList=[_scan(30, "子件站", 1, "揽收", code=CHILD)])
    reply = _read_via_bot(data, CHILD, sites={30: _site(id=30, code="D30", name="子件站", phone="0731-12345678")})
    assert reply.count("货物跟踪查询电话：子件站:0731-12345678") == 1
    assert "派送网点电话" not in reply and "测试派送站" not in reply
