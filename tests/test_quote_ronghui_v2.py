"""Synthetic examples for Ronghui's live-page quote contract; no credentials."""

import copy
import json

import pytest

from service_v2_plugins.quote_prices_v2.payload.common import QuoteError
from service_v2_plugins.quote_prices_v2.payload.ronghui import _sum_fees, quote


INPUT = {"address": "测试省测试市测试区测试街1号", "weight": "1000", "volume": "1"}


class FakeClient:
    def __init__(self):
        self.calls = []
        self.responses = {
            "ronghui_address": {"success": True, "data": {"code": "S001", "result": [{
                "geoResult": {"province": "测试省", "city": "测试市", "county": "测试区", "town": "测试街"},
                "areaResults": [{"areaName": "测试候选甲"}, {"areaName": "测试目的网点"}],
            }]}},
            "ronghui_match_site": {"success": True, "result": {"p_match_index": 2.0, "p_match_name": "测试目的网点"}},
            "ronghui_destination_name": [{"DESTINATION_NAME": "测试目的网点", "DESTINATION_CODE": "D-TEST", "TYPE": "一级网点"}],
            "ronghui_destination": [{
                "DESTINATION_NAME": "测试目的网点", "DESTINATION_CODE": "D-TEST", "SITE_CODE": "DS-TEST",
                "SITE_NAME": "测试派件网点", "SITE_TYPE": "一级网点", "LEVELS": "一级网点",
                "SUPERIOR_FINANCE_CENTER_CODE": "DF-TEST", "SUPERIOR_FINANCE_CENTER": "测试派件财务中心",
            }],
            "ronghui_site_info": [{
                "SITE_CODE": "DS-TEST", "SITE_NAME": "测试派件网点", "ADDRESS": "测试路88号",
                "PHONE": "010-00000001", "MANAGER_PHONE": "010-00000002",
                "DISPATCH_RANGE": "测试街道", "SPECSERVICE_RANGE": "测试园区需预约",
                "NOT_DISPATCH_RANGE": "测试山村", "EXCEED_TOWN": "测试镇",
                "EXCEED_TOWN_DETAIL": "测试镇须联系网点确认费用", "TIME_OF_ARRIVAL": "隔日",
            }],
            "ronghui_send_site": [{"SITE_CODE": "S-TEST", "SITE_NAME": "测试寄件网点", "PROVINCE": "测试省", "SUPERIOR_FINANCE_CENTER_CODE": "SF-TEST", "SUPERIOR_FINANCE_CENTER": "测试寄件财务中心"}],
            "ronghui_send_center": [{"SITE_CODE": "SC-TEST", "SITE_NAME": "测试寄件中心"}],
            "ronghui_destination_hub": [],
            "ronghui_destination_center": [{"SITE_CODE": "DC-TEST", "SITE_NAME": "测试目的中心"}],
            "ronghui_route": [{"ROUTE_NAME": "测试路线"}],
            "ronghui_weight_ratio": [{"WEIGHT_RATIO": 5000}],
            "ronghui_goods_type": [{"GOODS_CODE": "G-TEST", "GOODS_NAME": "测试货物"}],
            "ronghui_insurance": [{"MIN_LNSURED_FEE": 2000, "MAX_LNSURED_FEE": 50000}],
            "ronghui_quote": {"success": True, "result": {"data": [{"TRANSPORT_FEE": 120, "TRANSFER_FEE_ADD": -5, "REC_PERIOD_FEE_DIS": 7, "INSURANCE_FEE": 3, "INSURANCE": 2000}]}},
        }

    def context(self):
        return {"loginEmpCode": "EMP-TEST", "loginEmpName": "测试员工", "loginSiteCode": "S-TEST", "loginSiteName": "测试寄件网点"}

    def request(self, name, body):
        self.calls.append((name, copy.deepcopy(body)))
        response = self.responses[name]
        if callable(response):
            response = response(body)
        if isinstance(response, Exception):
            raise response
        return copy.deepcopy(response)


def test_quote_matches_live_contract_not_retired_price_procedure():
    client = FakeClient()
    result = quote(client, INPUT)
    assert len(result["quotes"]) == 6
    assert all(row["amount"] == "111.00" for row in result["quotes"])
    assert {row["product_name"] for row in result["quotes"]} == {"精准零担", "融安达", "融速达"}
    selected = next(body for name, body in client.calls if name == "ronghui_destination_name")
    assert selected == {"DESTINATION_NAME": "测试目的网点"}
    requests = [body for name, body in client.calls if name == "ronghui_quote"]
    assert all(body["procedureName"] == "P_CALC_CLIENT_PRICE_SHOW4" for body in requests)
    payload = json.loads(requests[0]["data"])[0]
    assert payload["BL_INSURESTATUS"] == ""
    assert payload["TON_SQUARE"] == "1.00"
    assert payload["INSURANCE"] == "2000"
    assert payload["WEIGHT"] == "1000.00"
    assert payload["VOLUME_WEIGHT"] == "200.00"
    assert payload["REC_MAN_CODE"] == "EMP-TEST"
    assert payload["ACCEPT_COUNTY"] == "测试省|测试市|测试区"
    assert payload["TOWN_NAME"] == "测试市-测试区-测试街"
    assert payload["DISP_UNDERLING_SITE_CODE"] == "DS-TEST"


@pytest.mark.parametrize("weight,volume,count", [(800, 1, 4), (800.01, 1, 6), (3000, 1, 6), (3000.01, 1, 8), (10, 20, 8)])
def test_product_bands_use_settlement_weight(weight, volume, count):
    assert len(quote(FakeClient(), dict(INPUT, weight=str(weight), volume=str(volume)))["quotes"]) == count


@pytest.mark.parametrize("endpoint", ["ronghui_destination_name", "ronghui_destination", "ronghui_send_site", "ronghui_send_center", "ronghui_destination_center", "ronghui_weight_ratio", "ronghui_goods_type", "ronghui_insurance"])
def test_empty_essential_lookup_does_not_use_default_or_old_result(endpoint):
    client = FakeClient()
    client.responses[endpoint] = []
    with pytest.raises(QuoteError, match="无数据"):
        quote(client, INPUT)
    assert not any(name == "ronghui_quote" for name, _ in client.calls)


@pytest.mark.parametrize("endpoint", ["ronghui_destination_name", "ronghui_destination", "ronghui_send_center", "ronghui_destination_center"])
def test_ambiguous_lookup_does_not_take_first(endpoint):
    client = FakeClient()
    client.responses[endpoint] *= 2
    with pytest.raises(QuoteError, match="不唯一"):
        quote(client, INPUT)


def _quoted_route_names(client):
    return {json.loads(body["data"])[0]["ROUTE_NAME"] for name, body in client.calls if name == "ronghui_quote"}


def test_missing_plan_route_is_left_blank_like_the_live_page():
    # 2026-11-24: sending and destination centre are the same 操作场, the
    # platform has no plan route, and the live page still calculates the fee.
    client = FakeClient()
    client.responses["ronghui_route"] = []
    result = quote(client, INPUT)
    assert result["quotes"] and _quoted_route_names(client) == {""}


def test_several_plan_routes_use_the_first_like_the_live_page():
    client = FakeClient()
    client.responses["ronghui_route"] = [{"ROUTE_NAME": "测试路线甲"}, {"ROUTE_NAME": "测试路线乙"}]
    quote(client, INPUT)
    assert _quoted_route_names(client) == {"测试路线甲"}


@pytest.mark.parametrize("value", [{"x": 1}, True, 1.5])
def test_invalid_plan_route_name_fails(value):
    client = FakeClient()
    client.responses["ronghui_route"] = [{"ROUTE_NAME": value}]
    with pytest.raises(QuoteError, match="计划路由"):
        quote(client, INPUT)
    assert not any(name == "ronghui_quote" for name, _ in client.calls)


@pytest.mark.parametrize("index", [0, -1, 3, 1.5, 2.00000001, float("nan"), float("inf"), float("-inf"), True, "2"])
def test_invalid_authoritative_area_index_is_rejected(index):
    client = FakeClient()
    client.responses["ronghui_match_site"]["result"]["p_match_index"] = index
    with pytest.raises(QuoteError, match="服务网点"):
        quote(client, INPUT)


@pytest.mark.parametrize("literal", ["2", "2.0"])
def test_source_json_integral_number_selects_the_authoritative_area(literal):
    client = FakeClient()
    client.responses["ronghui_match_site"] = json.loads(
        '{"success":true,"result":{"p_match_index":' + literal + ',"p_match_name":"测试目的网点"}}'
    )
    index = client.responses["ronghui_match_site"]["result"]["p_match_index"]
    assert type(index) is (float if literal == "2.0" else int)
    result = quote(client, INPUT)
    assert len(result["quotes"]) == 6
    selected = next(body for name, body in client.calls if name == "ronghui_destination_name")
    assert selected == {"DESTINATION_NAME": "测试目的网点"}


def test_area_index_and_name_must_agree():
    client = FakeClient()
    client.responses["ronghui_match_site"]["result"]["p_match_name"] = "测试候选甲"
    with pytest.raises(QuoteError, match="不一致"):
        quote(client, INPUT)


def test_explicit_hub_query_skips_unneeded_centre_query():
    client = FakeClient()
    client.responses["ronghui_destination_hub"] = [{"DESTINATION_CENTER_CODE": "H-TEST", "DESTINATION_CENTER": "测试指定中心"}]
    quote(client, INPUT)
    assert not any(name == "ronghui_destination_center" for name, _ in client.calls)
    route = next(body for name, body in client.calls if name == "ronghui_route")
    assert route["DESTINATION_CENTER_CODE"] == "H-TEST"


@pytest.mark.parametrize("level,mode", [("自提部", "自提"), ("直派部", "派送")])
def test_destination_delivery_mode_constraints(level, mode):
    client = FakeClient()
    client.responses["ronghui_destination"][0]["LEVELS"] = level
    result = quote(client, INPUT)
    assert len(result["quotes"]) == 3
    assert {row["delivery_method"] for row in result["quotes"]} == {mode}


def configure_direct(client, *, level="分拨", covered=True, initial_hall=False):
    source = client.responses["ronghui_destination"][0]
    source["LEVELS"] = "分拨代派部"
    hall = dict(source, SITE_CODE="H-SITE", SITE_NAME="测试服务大厅", LEVELS="分拨服务大厅",
                DESTINATION_CODE="H-DEST", DESTINATION_NAME="测试服务大厅")
    if covered:
        client.responses["ronghui_address"]["data"]["result"][0]["areaResults"].append({"areaName": hall["SITE_NAME"]})
    if initial_hall:
        client.responses["ronghui_match_site"]["result"].update(p_match_index=3, p_match_name=hall["SITE_NAME"])
        client.responses["ronghui_destination_name"][0].update(DESTINATION_NAME=hall["SITE_NAME"], DESTINATION_CODE="H-DEST")
    client.responses["ronghui_destination"] = lambda body: [hall if body["DESTINATION_CODE"] == "H-DEST" else source]
    client.responses["ronghui_destination_center"] = lambda body: (
        [{"LEVELS": level}] if body == {"DISPATCH_SITE_CODE": "DC-TEST"} else
        [{"SITE_CODE": "HC-TEST", "SITE_NAME": "测试大厅中心"}] if body["DISPATCH_SITE_CODE"] == "H-SITE" else
        [{"SITE_CODE": "DC-TEST", "SITE_NAME": "测试分拨中心"}]
    )
    role = "ronghui_yard_hall" if level == "操作场" else "ronghui_hall"
    client.responses[role] = [{"DESTINATION_CODE": "H-DEST", "DESTINATION_NAME": hall["DESTINATION_NAME"]}]
    client.responses["ronghui_site_info"][0].update(SITE_CODE="H-SITE", SITE_NAME=hall["SITE_NAME"])
    client.responses["ronghui_quote"]["result"]["data"][0]["REC_SPECIAL_CAR"] = 9
    return hall


@pytest.mark.parametrize("level,endpoint", [("分拨", "ronghui_hall"), ("操作场", "ronghui_yard_hall")])
def test_direct_delivery_switches_to_covered_hall_before_calculating(level, endpoint):
    client = FakeClient()
    configure_direct(client, level=level)
    result = quote(client, dict(INPUT, volume="0.1"))
    assert (endpoint, {"SITE_CODE": "DC-TEST"}) in client.calls
    assert ("ronghui_destination_center", {"DISPATCH_SITE_CODE": "DC-TEST"}) in client.calls
    assert ("ronghui_route", {"SEND_CENTER_CODE": "SC-TEST", "DESTINATION_CENTER_CODE": "HC-TEST"}) in client.calls
    assert ("ronghui_weight_ratio", {"SEND_SITE_CODE": "S-TEST", "DESTINATION_CODE": "H-DEST"}) in client.calls
    assert ("ronghui_site_info", {"SITE_CODE": "H-SITE"}) in client.calls
    assert result["site_name"] == "测试服务大厅"
    assert "融定制服务：分拨直送" in result["details"]
    assert set(result["delivery_notices"]) == {"派送"}
    assert result["delivery_notices"]["派送"]["selected"] == "分拨直送"
    assert {row["product_name"] for row in result["quotes"]} == {"精准零担", "融安达", "融速达"}
    assert all(row["delivery_method"] == "派送" and row["amount"] == "120.00" for row in result["quotes"])
    requests = [body for name, body in client.calls if name == "ronghui_quote"]
    assert len(requests) == 3
    for call in requests:
        assert call["procedureName"] == "P_CALC_CLIENT_BILL_SHOW4_CALL"
        payload, = json.loads(call["data"])
        assert payload["BL_INSURESTATUS"] == "1" and payload["DISPATCH_MODE"] == "派送"
        assert payload["DESTINATION_CODE"] == "H-DEST" and payload["DESTINATION_CENTER_CODE"] == "HC-TEST"
        assert payload["DISPATCH_SITE_CODE"] == payload["DISP_UNDERLING_SITE_CODE"] == "H-SITE"
    assert not any(name == "ronghui_town_tariff" for name, _ in client.calls)


def test_hall_already_selected_by_map_is_not_switched_again():
    client = FakeClient()
    configure_direct(client, initial_hall=True)
    result = quote(client, INPUT)
    assert all(row["delivery_method"] == "派送" for row in result["quotes"])
    assert not any(name in {"ronghui_hall", "ronghui_yard_hall"} for name, _ in client.calls)
    assert all(json.loads(body["data"])[0]["BL_INSURESTATUS"] == "1"
               for name, body in client.calls if name == "ronghui_quote")


@pytest.mark.parametrize("case,reason", [
    ("outside", "超出"), ("no_hall", "无数据"), ("many_halls", "不唯一"), ("bad_code", "不一致"),
    ("bad_name", "不一致"), ("bad_level", "未匹配到"), ("bad_site", "不属于"), ("centre", "中心类型"),
    ("missing_centre", "无数据"), ("multiple_centres", "不唯一"), ("missing_code", "DESTINATION_CODE"),
])
def test_unverified_hall_never_falls_back_to_pickup_or_original_site(case, reason):
    client = FakeClient()
    hall = configure_direct(client, covered=case != "outside", level="其他" if case == "centre" else "分拨")
    if case == "no_hall":
        client.responses["ronghui_hall"] = []
    if case == "many_halls":
        client.responses["ronghui_hall"] *= 2
    if case == "missing_code":
        del client.responses["ronghui_hall"][0]["DESTINATION_CODE"]
    if case in {"missing_centre", "multiple_centres"}:
        lookup = client.responses["ronghui_destination_center"]
        count = 0 if case == "missing_centre" else 2
        client.responses["ronghui_destination_center"] = lambda body: lookup(body) * (count if len(body) == 1 else 1)
    field = {"bad_code": "DESTINATION_CODE", "bad_name": "DESTINATION_NAME",
             "bad_level": "LEVELS", "bad_site": "SITE_NAME"}.get(case)
    if field:
        hall[field] = "不一致"
    with pytest.raises(QuoteError, match=reason) as caught:
        quote(client, INPUT)
    assert "匹配网点：测试派件网点" in caught.value.details
    assert not any(name in {"ronghui_quote", "ronghui_insurance"} for name, _ in client.calls)


@pytest.mark.parametrize("valid_owner,owners", [
    ("SF-TEST", ["SF-TEST"]), (66666, ["SF-TEST", 66666]), (None, ["SF-TEST", 66666]),
])
def test_zero_last_mile_fee_needs_town_price_without_adding_one(valid_owner, owners):
    client = FakeClient()
    configure_direct(client)
    client.responses["ronghui_quote"]["result"]["data"][0]["REC_SPECIAL_CAR"] = "0.00"
    client.responses["ronghui_town_tariff"] = lambda body: [{"FEE": 999}] if body["USE_SITE_CODE"] == valid_owner else []
    if valid_owner:
        result = quote(client, INPUT)
        assert [row["amount"] for row in result["quotes"]] == ["111.00"] * 3
    else:
        with pytest.raises(QuoteError, match="未设置该乡镇"):
            quote(client, INPUT)
    assert [body for name, body in client.calls if name == "ronghui_town_tariff"] == [
        {"SEND_SITE_CODE": "S-TEST", "DISP_SITE_CODE": "测试市-测试区-测试街", "USE_SITE_CODE": owner}
        for owner in owners
    ]


@pytest.mark.parametrize("invalid", [None, False, -1, "NaN"])
def test_direct_delivery_rejects_unknown_last_mile_fee(invalid):
    client = FakeClient()
    configure_direct(client)
    client.responses["ronghui_quote"]["result"]["data"][0]["REC_SPECIAL_CAR"] = invalid
    with pytest.raises(QuoteError):
        quote(client, INPUT)
    assert not any(name == "ronghui_town_tariff" for name, _ in client.calls)


def test_town_tariff_check_does_not_replace_a_missing_subsequent_product_fee():
    client = FakeClient()
    configure_direct(client)
    client.responses["ronghui_town_tariff"] = [{"FEE": 0}]
    first = client.responses["ronghui_quote"]
    first["result"]["data"][0]["REC_SPECIAL_CAR"] = 0
    next_item = copy.deepcopy(first)
    del next_item["result"]["data"][0]["REC_SPECIAL_CAR"]
    fees = iter([first, next_item])
    client.responses["ronghui_quote"] = lambda _: next(fees)
    with pytest.raises(QuoteError, match="末端派送费"):
        quote(client, INPUT)
    assert sum(name == "ronghui_town_tariff" for name, _ in client.calls) == 1


def test_invalid_town_tariff_is_not_an_empty_finance_centre_lookup():
    client = FakeClient()
    configure_direct(client)
    client.responses["ronghui_quote"]["result"]["data"][0]["REC_SPECIAL_CAR"] = 0
    client.responses["ronghui_town_tariff"] = [{}]
    with pytest.raises(QuoteError, match="记录不完整"):
        quote(client, INPUT)
    assert sum(name == "ronghui_town_tariff" for name, _ in client.calls) == 1


def test_site_details_are_bound_to_the_same_underling_as_each_quote():
    client = FakeClient()
    result = quote(client, INPUT)
    assert result["site_name"] == "测试派件网点"
    assert {row["site_name"] for row in result["quotes"]} == {"测试派件网点"}
    assert result["details"] == [
        "匹配网点：测试派件网点", "门店地址：测试路88号", "查询电话：010-00000001",
        "经理电话：010-00000002", "派送范围：测试街道", "特殊区域：测试园区需预约",
        "不派送范围：测试山村", "超远乡镇：测试镇", "超远乡镇详情：测试镇须联系网点确认费用",
        "到件时效：隔日",
    ]
    assert ("ronghui_site_info", {"SITE_CODE": "DS-TEST"}) in client.calls


def test_second_level_details_use_original_page_underling_not_finance_centre():
    client = FakeClient()
    client.responses["ronghui_destination"][0].update({
        "SITE_TYPE": "二级网点", "ENABLE_ACCOUNT_PURPOSE": 1, "BL_PURPOSE_SITE": 1,
        "SUPERIOR_SITE_CODE": "US-TEST", "SUPERIOR_SITE": "测试所属网点",
        "FINANCE_CENTER_CODE": "UF-TEST", "FINANCE_CENTER": "测试财务中心",
    })
    client.responses["ronghui_site_info"][0].update(SITE_CODE="US-TEST", SITE_NAME="测试所属网点")
    result = quote(client, INPUT)
    assert result["site_name"] == "测试所属网点"
    assert ("ronghui_site_info", {"SITE_CODE": "US-TEST"}) in client.calls


@pytest.mark.parametrize("value", [None, "", "  ", "0", 0, 0.0, False])
def test_missing_site_field_is_no_data_not_no_special_area(value):
    client = FakeClient()
    client.responses["ronghui_site_info"][0]["SPECSERVICE_RANGE"] = value
    result = quote(client, INPUT)
    assert "特殊区域：无数据" in result["details"]
    assert len(result["quotes"]) == 6


def test_explicit_no_special_area_is_displayed_only_when_source_says_so():
    client = FakeClient()
    client.responses["ronghui_site_info"][0]["SPECSERVICE_RANGE"] = "无"
    assert "特殊区域：无" in quote(client, INPUT)["details"]


@pytest.mark.parametrize("response,reason", [
    ([], "融辉网点资料无数据"),
    ([{"SITE_CODE": "OTHER-TEST", "ADDRESS": "不得显示的其他网点地址"}], "融辉网点资料与匹配网点不一致"),
    ([{"SITE_CODE": "DS-TEST"}, {"SITE_CODE": "DS-TEST"}], "融辉网点资料匹配不唯一"),
    ({"success": False}, "融辉网点资料返回格式无效"),
    (RuntimeError("BLOCKED_LOGIN"), "账号未登录或登录已失效"),
    (RuntimeError("transport-secret-must-not-appear"), "平台资料请求失败，请稍后重试"),
])
def test_site_detail_failure_keeps_valid_quotes_without_substituting_data(response, reason):
    client = FakeClient()
    client.responses["ronghui_site_info"] = response
    result = quote(client, INPUT)
    assert len(result["quotes"]) == 6
    assert all(row["amount"] == "111.00" for row in result["quotes"])
    assert "门店地址：无数据" in result["details"]
    assert "特殊区域：无数据" in result["details"]
    assert f"网点资料查询失败：{reason}" in result["details"]
    assert "不得显示" not in str(result["details"])
    assert "transport-secret" not in str(result["details"])


def test_quote_calculation_failure_keeps_matched_site_details():
    client = FakeClient()
    client.responses["ronghui_quote"] = {"success": False}
    with pytest.raises(QuoteError, match="未成功") as caught:
        quote(client, INPUT)
    assert "查询电话：010-00000001" in caught.value.details
    assert "特殊区域：测试园区需预约" in caught.value.details


@pytest.mark.parametrize("value", [None, False, 0, -1, "NaN", "Infinity"])
def test_invalid_volume_ratio_is_not_replaced_with_5000(value):
    client = FakeClient()
    client.responses["ronghui_weight_ratio"][0]["WEIGHT_RATIO"] = value
    with pytest.raises(QuoteError):
        quote(client, INPUT)


def test_failed_price_response_does_not_produce_zero():
    client = FakeClient()
    client.responses["ronghui_quote"] = {"success": False, "result": {"data": []}}
    with pytest.raises(QuoteError, match="未成功"):
        quote(client, INPUT)


def test_fee_sum_matches_page_signed_adjustment_and_six_discounts():
    assert _sum_fees({"TRANSPORT_FEE": 50, "TRANSFER_FEE_ADD": -5, "REC_PERIOD_FEE_DIS": 7, "INSURANCE": 3000, "TRANSPORT_ALIEN_FEE": None}) == "38.00"
    assert _sum_fees({"TRANSPORT_FEE": 0}) == "0.00"
    # 2026-12-06 线上实测（深圳宝安 30.5kg 0.29 方，融速达派送）：原页新增旺季操作费、出港支线费、旺季费折让；
    # REC_ARRIVAL_FEE 原页没有费用框，不计入。折让取绝对值再减。
    live = {"REC_DISPATCH_FEE": 15.0, "SCAN_FEE": 0.0, "REC_DISPATCH_FEE_DIS": 7.5, "TRANSPORT_ALIEN_FEE": None,
            "INSURANCE": 1000.0, "REC_DEPARTURE_FEE": 0.0, "PERIOD_FEE": 1.0, "OPERATE_FEE": 2.32, "TRANSPORT_FEE": 19.6,
            "TRANSFER_FEE_ADD": -2.1, "REC_ARRIVAL_FEE": 9.0, "INSURANCE_FEE": 8.0, "TARIFF_FEE": 5.0,
            "REC_PEAK_FEE": 1.4, "REC_PEAK_FEE_DIS": 0.0, "TRANSFER_FEE": 2.8}
    assert _sum_fees(live) == "45.52"
    assert _sum_fees({**live, "REC_PEAK_FEE_DIS": -0.4, "REC_DEPARTURE_FEE": 3}) == "48.12"


@pytest.mark.parametrize("row", [{}, {"INSURANCE": 3000}, {"TRANSPORT_FEE": None}, {"TRANSPORT_FEE": ""}, {"TRANSPORT_FEE": True}, {"TRANSPORT_FEE": "NaN"}, {"TRANSPORT_FEE": 5, "REC_PERIOD_FEE_DIS": 8}, {"NEW_FEE": 3}])
def test_invalid_or_changed_fee_shape_fails(row):
    with pytest.raises(QuoteError):
        _sum_fees(row)


def _second_level(client, **flags):
    row = {"DESTINATION_NAME": "测试目的网点", "DESTINATION_CODE": "D-TEST", "TYPE": "二级网点",
           "SUPERIOR_SITE_CODE": "D-UP"}
    row.update(flags)
    client.responses["ronghui_destination_name"] = [{k: v for k, v in row.items() if v is not _OMIT}]
    client.responses["ronghui_destination"][0]["DESTINATION_CODE"] = "D-UP"


_OMIT = object()


@pytest.mark.parametrize("enabled,purpose", [(_OMIT, _OMIT), (None, None), (1, 1), (0, None), (None, 0), ("x", "0")])
def test_second_level_site_without_page_condition_keeps_its_own_code(enabled, purpose):
    # The live page compares these flags with JS ``==``: an omitted/null field
    # matches neither 0 nor 1, so the site's own destination code is kept.
    client = FakeClient()
    _second_level(client, ENABLE_ACCOUNT_PURPOSE=enabled, BL_PURPOSE_SITE=purpose)
    client.responses["ronghui_destination"][0]["DESTINATION_CODE"] = "D-TEST"
    result = quote(client, INPUT)
    assert result["quotes"]
    assert ("ronghui_destination", {"DESTINATION_CODE": "D-TEST"}) in client.calls


@pytest.mark.parametrize("enabled,purpose", [(1, 0), ("1", "0"), (1.0, ""), (True, "  ")])
def test_second_level_account_purpose_site_uses_superior_code(enabled, purpose):
    client = FakeClient()
    _second_level(client, ENABLE_ACCOUNT_PURPOSE=enabled, BL_PURPOSE_SITE=purpose)
    result = quote(client, INPUT)
    assert result["quotes"]
    assert ("ronghui_destination", {"DESTINATION_CODE": "D-UP"}) in client.calls


@pytest.mark.parametrize("enabled,purpose,reason", [
    (0, 1, "网点暂停派送"), ("0", "1", "网点暂停派送"), (0, 0, "无此网点"), ("", "0", "无此网点"),
])
def test_second_level_closed_site_fails_with_page_message(enabled, purpose, reason):
    client = FakeClient()
    _second_level(client, ENABLE_ACCOUNT_PURPOSE=enabled, BL_PURPOSE_SITE=purpose)
    with pytest.raises(QuoteError, match=f"测试目的网点】{reason}"):
        quote(client, INPUT)
    assert not [name for name, _ in client.calls if name == "ronghui_destination"]


def test_unexpected_flag_type_fails_closed():
    client = FakeClient()
    _second_level(client, ENABLE_ACCOUNT_PURPOSE=[1], BL_PURPOSE_SITE=0)
    with pytest.raises(QuoteError, match="网点标识字段格式无效"):
        quote(client, INPUT)
