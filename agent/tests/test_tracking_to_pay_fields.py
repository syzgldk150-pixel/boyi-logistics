"""Check individual carrier fields and the cargo summary produced by the bot."""

from unittest.mock import Mock, patch

import pytest

from agent.direct_tool_router import format_track_waybill_reply

from agent.tms_runtime.scripts import ronghui_tms_tracking as ronghui
from agent.tms_runtime.scripts import yunda_waybill_tracking as yunda
from tools import track_waybill_tool


def _info_items(info):
    return {item["label"]: item["value"] for section in info for item in section["items"]}


def test_yunda_cod_is_the_to_pay_amount_and_collection_money_is_goods_payment():
    detail = {"Logistics_Id": "900000001", "Payment_Type": "到付", "COD": "90.00", "Collection_Money": "0.00"}

    stub = yunda._build_waybill_stub(detail, "900000001")
    items = _info_items(yunda._build_waybill_info(detail, "900000001"))

    assert stub["payment_type"] == "到付"
    assert stub["to_pay_amount"] == "90.00"
    assert stub["cod_amount"] == "0.00"
    assert items["到付款"] == "90.00"
    assert items["代收货款"] == "0.00"


def test_ronghui_topayment_is_the_to_pay_amount():
    row = {"BILL_CODE": "R900000001", "PAYMENT_TYPE": "到付", "TOPAYMENT": "649", "GOODS_PAYMENT": None}

    detail = ronghui._normalize_api_detail_row(row, "R900000001")
    stub = ronghui._build_waybill_stub(detail, "R900000001")
    items = _info_items(ronghui._build_waybill_info(detail, "R900000001"))

    assert stub["payment_type"] == "到付"
    assert stub["to_pay_amount"] == "649"
    assert items["到付款"] == "649"


def test_receipt_number_reaches_both_tracking_stubs():
    ronghui_detail = ronghui._normalize_api_detail_row({"BILL_CODE": "R900000001", "R_BILLCODE": "hd0000001"}, "R900000001")
    assert ronghui._build_waybill_stub(ronghui_detail, "R900000001")["receipt_number"] == "hd0000001"
    assert yunda._build_waybill_stub({"Logistics_Id": "900000001", "ReturnLogisticsId": "900000009"}, "900000001")["receipt_number"] == "900000009"
    assert ronghui._build_waybill_stub(ronghui._normalize_api_detail_row({"BILL_CODE": "R900000001"}, "R900000001"), "R900000001")["receipt_number"] == ""


def test_yunda_latest_sign_deadline_notice_is_not_a_sign_scan():
    assert yunda._infer_status("快件最晚应签收时间:2026-11-14 23:59:59") == ""
    assert yunda._infer_status("快件已签收，签收人：本人") == "签收"


def test_yunda_summary_uses_settlement_weight_only():
    for amount, expected in (("20.50", "20.50 公斤"), (0, "0 公斤"), ("", "无数据"), ("异常", "重量格式异常")):
        detail = {"Gross_Weight": "88", "Settlement_Total_Number": amount, "Packing_Type": "纸箱"}
        payload = {
            "type": "yunda", "tracking_number": "900000001", "route_rows": [{"description": "测试扫描"}],
            "waybill_info": yunda._build_waybill_info(detail, "900000001"),
        }
        reply = format_track_waybill_reply({"success": True, "data": payload})
        assert f"结算重量：{expected}" in reply
        assert "结算重量：88" not in reply and "计费重量" not in reply
        assert "包装类型：纸箱" in reply


def test_yunda_summary_keeps_live_package_and_recipient_even_if_masked():
    code = "900000001"
    detail = {
        "Logistics_Id": code, "Item_Name": "测试货物", "Packing_Type": "编织袋:2", "Item_Total_Number": 2,
        "Settlement_Total_Number": "12.50", "Buyer_Name": "示**", "Buyer_Mobile": "000****0001",
        "Buyer_Address": "示例新地址", "Buyer_Destination_Dot_Name": "示例新站",
        "Payment_Type": "到付", "COD": "15", "Shipping_Methods": "180",
    }
    payload = yunda._result_from_payload({"rows": [{code: {"logistics": detail}}]}, code)
    payload["route_rows"] = [{"description": "示例扫描"}]
    with (
        patch.object(track_waybill_tool, "call_http_service", return_value={"ok": True, "data": payload}),
        patch.object(track_waybill_tool, "get_waybill_tracking_cache") as cache,
    ):
        result = track_waybill_tool.run_track_waybill({"tracking_number": code, "provider": "yunda"})
    cache.assert_not_called()
    reply = format_track_waybill_reply({"success": True, "data": result})
    assert "货物名称：测试货物\n包装类型：编织袋:2\n货物件数：2 件\n结算重量：12.50 公斤" in reply
    assert "目的站点：示例新站\n派送方式：派送\n付款方式：到付\n到付金额：15 元" in reply
    assert "收货人：示** 000****0001\n收货地址：示例新地址" in reply and "韵达收货信息仍有脱敏" in reply


def test_yunda_summary_is_available_before_the_first_scan():
    code = "900000001"
    session = Mock()
    response = session.post.return_value
    response.status_code, response.text, response.headers = 200, "", {}
    response.json.return_value = {"rows": [{code: {"logistics": {"Logistics_Id": code, "Packing": "纸箱"}, "scanList": []}}]}
    payload = yunda.query_yunda_tracking(session, code, {"decrypt_masked": False})
    reply = format_track_waybill_reply({"success": True, "data": payload})
    assert "暂无路由信息" in reply and "包装类型：纸箱" in reply
    assert "结算重量：无数据" in reply
    response.json.return_value = {"rows": [], "total": 0}
    payload = yunda.query_yunda_tracking(session, code)
    assert "货物信息" not in format_track_waybill_reply({"success": True, "data": payload})


def test_yunda_matches_the_outer_number_before_reading_package_or_scans():
    code = "900000001"
    child = {"logistics": {"Logistics_Id": code, "Packing_Type": "子单包装"},
             "smi": {"1": {"description": "子单先扫描"}, "2": {"description": "子单再扫描"}}}
    main = {"logistics": {"Logistics_Id": code, "Packing_Type": "主单包装"},
            "smi": {"1": {"description": "主单扫描"}}}
    result = yunda._result_from_payload({"rows": [{code + "001": child}, {code: main}]}, code)
    reply = format_track_waybill_reply({"success": True, "data": result})
    assert "包装类型：主单包装" in reply and "主单扫描" in reply and "子单" not in reply
    for rows in ([{code + "001": child}], [{code: main}, {code: main}]):
        with pytest.raises(yunda.YundaWaybillTrackingError, match="唯一匹配"):
            yunda._result_from_payload({"rows": rows}, code)


@pytest.mark.parametrize("bad_source", ["tracking", "original"])
def test_yunda_rejects_detail_for_another_waybill_before_merging(bad_source):
    code, other = "900000001", "900000002"
    detail = {"Logistics_Id": other if bad_source == "tracking" else code}
    original = {"Logistics_Id": other if bad_source == "original" else code}
    with pytest.raises(yunda.YundaWaybillTrackingError, match="单号不一致"):
        yunda._result_from_payload({"logistics": detail}, code, original_detail=original)


def test_yunda_reader_checks_returned_detail_number():
    data = {"type": "yunda", "tracking_number": "900000001", "route_rows": [],
            "waybill_stub": {"waybill_no": "900000002", "package_type": "其他单包装"}}
    with patch.object(track_waybill_tool, "call_http_service", return_value={"ok": True, "data": data}):
        result = track_waybill_tool.run_track_waybill({"tracking_number": "900000001", "provider": "yunda"})
    assert "不一致" in result["error"] and "waybill_stub" not in result
