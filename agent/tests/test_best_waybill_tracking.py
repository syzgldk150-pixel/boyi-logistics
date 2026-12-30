"""Synthetic V5 replies, including interleaved master and parcel scans."""

from __future__ import annotations

import json
from unittest.mock import Mock, patch

import pytest
import requests

from agent.direct_tool_router import format_track_waybill_reply
from agent.harness_read_gateways import ReadOnlyHarnessGateway
from agent.tms_runtime import dispatch
from agent.tms_runtime.direct_business import DirectBusinessError, business_payload
from agent.tms_runtime.errors import TMSAuthStateError
from agent.tms_runtime.scripts import best_waybill_tracking as best, tracking_query
from agent.tracking_number_validation import validate_tracking_number

MAIN = "82900000001"
CHILD = MAIN + "001"
OTHER = MAIN + "002"


def scan(code, kind="揽收", when="2026-01-01 08:00:00", **fields):
    return {"code": MAIN, "scanCode": code, "scanTypeName": kind, "scanDate": when,
            "scanSiteName": "示例站", **fields}


def order(**fields):
    return {"code": MAIN, "transOrderVo": {"code": MAIN, "subCodeList": [CHILD, OTHER],
            "cargo": "合成样品", "amount": 2, "paymentType": "现付", "serviceMode": "站点自提",
            "dispSiteName": "示例目的站", "stateName": "签收", "acceptPerson": "测试收货人",
            "acceptAddress": "测试收货地址", "internalField": "omit-me"},
            "scanList": [scan(MAIN)], **fields}


def response(payload, status=200):
    result = requests.Response()
    result.url = best.TRACE_URL
    result.status_code = status
    result._content = json.dumps(payload).encode() if isinstance(payload, dict) else payload
    return result


def run(reply, number=MAIN):
    def post(method, url, **options):
        assert (method, url) == ("POST", "https://v5.800best.com/ltlv5-war/web/transOrder/searchTransOrderTrace")
        assert options["json"] == {"codeList": [number]} and options["allow_redirects"] is False
        assert 0 < options["timeout"] <= 20
        if isinstance(reply, Exception):
            raise reply
        return options["response_consumer"](reply)

    broker = Mock()
    broker.request_original_page.side_effect = post
    with patch.object(best, "get_session_broker", return_value=broker) as factory:
        result = tracking_query.query_tracking({"tracking_number": number, "session_profile": "best_demo"})
    factory.assert_called_once_with("best_demo")
    broker.request_original_page.assert_called_once()
    return result


def test_mixed_scans_come_from_same_master_and_latest_per_child():
    scans = [
        scan(CHILD, "到件", "2026-01-02 08:00:00", siteName="示例上站"),
        scan(MAIN, "签收", "2026-01-03 08:00:00"),
        scan(CHILD), scan(MAIN), scan(OTHER),
        scan(MAIN, "发件", "2026-01-02 07:00:00", siteName="示例下站"),
    ]
    result = run(response({"code": "200", "voList": [order(scanList=scans)]}))
    assert result["type"] == "best" and result["found"] and result["tracking_number"] == MAIN
    assert result["summary"]["status"] == "签收" and result["summary"]["route_count"] == 3
    assert [row["scan_type"] for row in result["route_rows"]] == ["签收", "发件", "揽收"]
    assert result["route_rows"][1]["description"] == "【示例站】发往【示例下站】"
    assert [(row["child_waybill_no"], row["scan_type"]) for row in result["child_detail_rows"]] == [
        (CHILD, "到件"), (OTHER, "揽收")]
    assert "上一站【示例上站】" in result["child_detail_rows"][0]["description"]
    stub = result["waybill_stub"]
    assert (stub["pieces"], stub["goods_name"], stub["delivery_method"]) == ("2 件", "合成样品", "站点自提")
    assert (stub["recipient_name"], stub["recipient_address"]) == ("测试收货人", "测试收货地址")
    assert "omit-me" not in str(result)


def test_parcel_only_contains_its_own_route_without_master_status():
    item = {"code": CHILD, "scanList": [scan(CHILD, "到件")]}
    result = run(response({"code": "200", "voList": [item]}), CHILD)
    assert result["tracking_number"] == CHILD and result["summary"]["status"] == "到件"
    assert "waybill_stub" not in result and result["child_detail_rows"] == []


def test_only_the_same_orders_confirmed_receipt_barcode_is_excluded():
    pod = "PD12345678"
    item = order(scanList=[scan(MAIN), scan(pod, kind="到件", codeTypeId=72, podCode=pod), scan(CHILD)])
    item["transOrderVo"]["podCode"] = pod
    result = best.build_tracking_result({"voList": [item]}, MAIN)
    assert result["summary"]["route_count"] == 1 and result["route_rows"][0]["scan_type"] == "揽收"
    for bad in ({"code": OTHER}, {"podCode": "PD00000000"}, {"codeTypeId": 69},
                {"codeTypeId": "72"}, {"scanCode": None}, {"scanCode": "PD00000000"}):
        invalid = {**item, "scanList": [{**item["scanList"][1], **bad}]}
        with pytest.raises(best.BestTrackingError):
            best.build_tracking_result({"voList": [invalid]}, MAIN)
    del item["transOrderVo"]["podCode"]
    with pytest.raises(best.BestTrackingError):
        best.build_tracking_result({"voList": [item]}, MAIN)


def test_simultaneous_scans_do_not_pick_a_winner_for_parcel_status():
    scans = [scan(CHILD, "发件"), scan(CHILD, "到件")]
    item = {"code": CHILD, "scanList": scans}
    result = best.build_tracking_result({"voList": [item]}, CHILD)
    reply = format_track_waybill_reply({"success": True, "data": result})
    for kind in ("发件", "到件"):
        assert kind in result["summary"]["status"] and kind in result["summary"]["latest_description"]
        assert kind in reply
    assert "最早路由" not in reply


def test_found_with_no_scans_and_no_matches_are_distinct_including_ai_lookup():
    empty = run(response({"code": "200", "voList": [order(scanList=[])]}))
    missing = run(response({"code": "200", "voList": []}))
    assert empty["found"] and empty["route_rows"] == [] and empty["waybill_stub"]["goods_name"] == "合成样品"
    assert missing["found"] is False and "waybill_stub" not in missing
    lookup = Mock(side_effect=[missing, best.build_tracking_result({"voList": [order()]}, MAIN)])
    gateway = ReadOnlyHarnessGateway(knowledge_search=Mock(), waybill_lookup=Mock(), tracking_lookup=lookup, get_run=Mock())
    assert gateway.tracking({"tracking_number": MAIN}) == {"可用": True, "找到": False, "运单号": MAIN}
    assert gateway.tracking({"tracking_number": MAIN})["轨迹"][0]["网点"] == "示例站"


@pytest.mark.parametrize("items", [
    None, {}, [None], [order(), order()], [order(code=OTHER)], [order(transOrderVo={"code": "other"})],
    [order(transOrderVo={"code": MAIN, "subCodeList": [CHILD, CHILD]})],
    [order(scanList=None)], [order(scanList=[scan(MAIN, scanDate=None)])],
    [order(scanList=[{**scan(MAIN), "code": "other"}])], [order(scanList=[scan(MAIN + "003")])],
    [order(scanList=[scan(MAIN, scanTypeName="")])], [order(scanList=[None])],
])
def test_incomplete_or_ambiguous_result_is_a_failure_in_console_and_bot(items):
    result = run(response({"code": 200, "voList": items}))
    assert not result["ok"] and result["error"] and "route_rows" not in result
    with pytest.raises(DirectBusinessError) as raised:
        business_payload({"ok": False, "data": result})
    assert str(raised.value) == result["error"]


@pytest.mark.parametrize("reply", [
    requests.Timeout("omit-me"), requests.ConnectionError("omit-me"), response(b"omit-me", 503),
    response(b"<html>omit-me</html>"), response({"code": "500", "message": "omit-me"}),
])
def test_transport_failure_does_not_expose_upstream_or_request_login(reply):
    result = run(reply)
    assert result["ok"] is False and "百世" in result["error"] and "扫码" not in result["error"]
    assert "omit-me" not in str(result)


@pytest.mark.parametrize("reply", [response({"code": "40001"}), response(b"", 401)])
def test_expired_session_has_best_login_instructions(reply):
    with pytest.raises(TMSAuthStateError, match="微信扫码登录百世") as raised:
        run(reply)
    assert raised.value.code == "AUTH_REQUIRED"


def test_dispatch_uses_server_account_and_explicit_yunda_wins():
    with patch.object(dispatch, "resolve_account_params", side_effect=lambda params, **kw: {
        **params, "account_id": "demo", "session_profile": kw["default_system"] + "_demo",
    }):
        for number in ("8100000001", MAIN, CHILD):
            _, params = dispatch._prepare_target("tracking_query", {"billCode": number}, True)
            assert params["session_profile"] == "best_demo"
        _, params = dispatch._prepare_target("tracking_query", {"tracking_number": MAIN, "provider": "yunda"}, True)
        assert params["session_profile"] == "yunda_demo"
        with pytest.raises(TMSAuthStateError, match="不能指定"):
            dispatch._prepare_target("tracking_query", {"tracking_number": MAIN, "session_profile": "best_other"}, True)
    with patch.object(dispatch, "resolve_account_params", return_value={}):
        with pytest.raises(TMSAuthStateError, match="启用百世"):
            dispatch._prepare_target("tracking_query", {"tracking_number": MAIN}, False)
    with patch.object(best, "get_session_broker") as broker:
        with pytest.raises(TMSAuthStateError, match="不匹配"):
            best.run_once({"tracking_number": MAIN, "session_profile": "yunda_demo"})
        assert not best.run_once({"tracking_number": "R00000000001"})["ok"]
        broker.assert_not_called()


def test_number_detection_and_explicit_carrier_use_the_same_validation():
    assert validate_tracking_number('="' + MAIN + '"').provider == "best"
    assert validate_tracking_number(CHILD).provider == "best"
    assert validate_tracking_number("977808459").provider == "yunda"
    assert validate_tracking_number(MAIN, provider_hint="韵达").provider == "yunda"
    assert validate_tracking_number("71000000001", provider_hint="百世").ok
    for number in ("8000000000", "8200000000", "8999999999"):
        assert validate_tracking_number(number).params() == {"tracking_number": number, "provider": "best"}
        assert validate_tracking_number(number, provider_hint="韵达").provider == "yunda"
    for number in ("800000000", "7100000001", "81000000001", "81000000000000", MAIN + "01"):
        assert validate_tracking_number(number).provider == "yunda"
    for invalid in (MAIN[:-2], MAIN + "01", MAIN + "ABC"):
        assert not validate_tracking_number(invalid, provider_hint="best").ok
