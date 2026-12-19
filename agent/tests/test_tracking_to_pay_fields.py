"""To-pay amount and goods payment stay separate in both tracking results."""

from agent.tms_runtime.scripts import ronghui_tms_tracking as ronghui
from agent.tms_runtime.scripts import yunda_waybill_tracking as yunda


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
    from agent.direct_tool_router import format_track_waybill_reply

    for amount, expected in (("20.50", "20.50 公斤"), (0, "0 公斤"), ("", "无数据"), ("异常", "重量格式异常")):
        detail = {"Gross_Weight": "88", "Settlement_Total_Number": amount}
        payload = {
            "type": "yunda", "tracking_number": "900000001", "route_rows": [{"description": "测试扫描"}],
            "waybill_info": yunda._build_waybill_info(detail, "900000001"),
        }
        reply = format_track_waybill_reply({"success": True, "data": payload})
        assert f"结算重量：{expected}" in reply
        assert "结算重量：88" not in reply
