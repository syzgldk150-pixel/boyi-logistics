"""Offline transport tools use invented records. They cannot issue commands or approve prices."""

import json
from copy import deepcopy

import pytest

from agent.boyi_mcp.transport import TOOLS, execute

BILL = {"platform": "ronghui", "waybill_no": "R90000000001"}
DRAFT = {
    "sender_name": "虚构发货人", "sender_phone": "00000001", "receiver_name": "虚构收货人",
    "receiver_phone": "00000002", "receiver_address": "示例园区零号楼", "destination_site": "示例站",
    "goods_name_lines": "测试纸箱\n测试空袋", "package_type_lines": "箱\n袋", "quantity_lines": "2\n4",
    "weight_kg": "6.25", "volume_m3": "0.080", "open_date": "2026-01-05",
    "delivery_method": "派送", "receipt_required": False,
}
PRINT = {
    **BILL, "mode": "first", "last_print": "not_printed", "matched_count": 1,
    "source_account_bound": True, "voided": False, "label_ready": True, "print_requested": False,
}
SIGN = {
    **BILL, "total": 2, "arrived": 2, "delivered": True, "signed": False, "hold": False,
    "collection_status": "zero", "sign_codes": [BILL["waybill_no"] + "0001"],
    "receipt_required": True, "receipt_no": "H00001", "receipt_codes": ["H00001"],
}
ROW = {**BILL, "direction": "send", "receipt_no": "H00001", "photo_count": 1}
RECEIPT = {**BILL, "direction": "send", "rows": [ROW], "total": 1, "receipt_no": "H00001"}
CASES = {
    "prepare_waybill_draft": {"platform": "best", "waybill": DRAFT},
    "precheck_waybill_update": {**BILL, "before": {"receiver_name": "甲"}, "after": {"receiver_name": "乙"}},
    "precheck_waybill_print": PRINT,
    "precheck_delivery_sign": SIGN,
    "precheck_receipt": RECEIPT,
}


@pytest.mark.parametrize("name", CASES)
def test_tools_are_closed_side_effect_free_and_cannot_be_elevated(name):
    tool = next(t for t in TOOLS if t["name"] == name)
    assert tool["inputSchema"]["additionalProperties"] is False
    original = deepcopy(CASES[name])
    result = execute(name, CASES[name])
    assert result["executed"] is False and result["platform_verified"] is False
    assert result["status"] == ("human_required" if name == "prepare_waybill_draft" else "prechecked")
    assert not result["blockers"]
    assert CASES[name] == original
    for extra in ("execute", "actor", "account_id", "confirmed", "payment_method", "freight_fee"):
        with pytest.raises(ValueError) as exc:
            execute(name, {**original, extra: "不应返回"})
        assert extra not in str(exc.value) and "不应返回" not in str(exc.value)


@pytest.mark.parametrize("platform", ("best", "yunda", "ronghui"))
def test_draft_handoff_minimizes_contact_information_and_does_not_issue_a_number(platform):
    result = execute("prepare_waybill_draft", {"platform": platform, "waybill": DRAFT})
    assert result["total_pieces"] == 6
    assert result["draft"]["volume_m3"] == "0.080"
    assert result["draft"]["receipt_required"] is False
    assert "waybill_no" not in result
    assert result["handoff_path"] == "/ocr?mode=" + platform
    for field in ("receiver_name", "receiver_phone", "receiver_address", "sender_name", "sender_phone"):
        assert DRAFT[field] not in json.dumps(result, ensure_ascii=False)


def test_missing_draft_information_is_explicit_and_does_not_invent_values():
    result = execute("prepare_waybill_draft", {"platform": "yunda", "waybill": {"weight_kg": "0"}})
    assert result["status"] == "blocked"
    assert result["total_pieces"] is None and "volume_m3" in result["missing_fields"]
    assert result["draft"] == {"weight_kg": "0"}


@pytest.mark.parametrize("change", [
    {"payment_method": "现付"}, {"cod_amount": "0"}, {"insurance_amount": "10"}, {"transfer_fee": "1"},
    {"open_date": "2026-02-30"}, {"quantity_lines": "1\n0"}, {"quantity_lines": "4"},
    {"weight_kg": "NaN"}, {"volume_m3": "-1"}, {"sender_phone": "00000001，00000002"},
    {"receipt_required": 1}, {"waybill_no": "不允许领号"},
])
def test_draft_and_update_reject_invalid_or_monetary_fields(change):
    with pytest.raises(ValueError):
        execute("prepare_waybill_draft", {"platform": "best", "waybill": {**DRAFT, **change}})
    with pytest.raises(ValueError):
        execute("precheck_waybill_update", {**BILL, "before": DRAFT, "after": {**DRAFT, **change}})


def test_update_requires_corresponding_fields_and_indicates_possible_price_changes():
    result = execute("precheck_waybill_update", {
        **BILL, "before": {"weight_kg": "2", "volume_m3": "1.00"}, "after": {"weight_kg": "3", "volume_m3": "1"},
    })
    assert result["status"] == "blocked" and result["potential_price_fields"] == ["weight_kg"]
    with pytest.raises(ValueError):
        execute("precheck_waybill_update", {**BILL, "before": {}, "after": {"receiver_name": "甲"}})
    assert execute("precheck_waybill_update", {**BILL, "before": DRAFT, "after": DRAFT})["status"] == "blocked"


@pytest.mark.parametrize("change", [
    {"last_print": "unknown"}, {"last_print": "printed"}, {"mode": "reprint"}, {"matched_count": 2},
    {"voided": True}, {"source_account_bound": False}, {"label_ready": False}, {"print_requested": True},
    {"platform": "best", "waybill_no": "8000000001"}, {"platform": "yunda", "waybill_no": "39000000001"},
])
def test_print_refuses_unsupported_missing_or_duplicate_jobs(change):
    assert execute("precheck_waybill_print", {**PRINT, **change})["status"] == "blocked"


def test_yunda_reprint_is_still_only_a_check_and_has_no_print_log_readback():
    params = {**PRINT, "platform": "yunda", "waybill_no": "39000000001",
              "mode": "reprint", "last_print": "printed", "open_date": "2026-01-08"}
    result = execute("precheck_waybill_print", params)
    assert not result["executed"] and "无可回读" in result["print_log_check"] and not result["blockers"]


@pytest.mark.parametrize("number,platform", [
    ("R900000000010001", "ronghui"), ("82000000001001", "best"), ("R90000000001", "yunda"),
])
def test_wrong_platform_and_child_codes_never_target_another_bill(number, platform):
    with pytest.raises(ValueError):
        execute("precheck_waybill_print", {**PRINT, "waybill_no": number, "platform": platform})


@pytest.mark.parametrize("change", [
    {"collection_status": "nonzero"}, {"collection_status": "unknown"}, {"signed": True}, {"hold": True},
    {"arrived": 1}, {"delivered": False}, {"receipt_codes": ["H00002"]}, {"receipt_required": False},
    {"sign_codes": ["R90000000002", BILL["waybill_no"]]}, {"sign_codes": ["H00001"]}, {"sign_codes": []},
    {"platform": "best", "waybill_no": "8000000001"},
])
def test_signature_requires_consistent_delivery_and_barcode_facts(change):
    assert execute("precheck_delivery_sign", {**SIGN, **change})["status"] == "blocked"


def test_no_assumed_zero_or_assumed_delivery():
    result = execute("precheck_delivery_sign", BILL)
    assert result["status"] == "blocked" and any("代收" in item for item in result["blockers"])


@pytest.mark.parametrize("change", [
    {"total": 2}, {"rows": [], "total": 0}, {"rows": [ROW, ROW], "total": 2}, {"rows": [{**ROW, "direction": "receive"}]},
    {"rows": [{**ROW, "platform": "best"}]}, {"receipt_no": "H00002"},
    {"platform": "yunda", "waybill_no": "39000000001", "direction": "receive"},
])
def test_receipt_never_silently_selects_an_ambiguous_record(change):
    assert execute("precheck_receipt", {**RECEIPT, **change})["status"] == "blocked"


def test_receipt_distinguishes_no_photos_from_missing_metadata():
    for value in (0, None):
        row = {**ROW, "photo_count": value}
        if value is None:
            del row["photo_count"]
        result = execute("precheck_receipt", {**RECEIPT, "rows": [row]})
        assert result["photo_count"] == value and result["status"] == "blocked"


def test_receipt_accepts_projected_rows_and_distinguishes_unknown_identifiers():
    projected = {**ROW, "receipt_status": "已签回", "audit_status": None, "signed_confirmed": None}
    assert execute("precheck_receipt", {**RECEIPT, "rows": [projected]})["status"] == "prechecked"
    for field in ("waybill_no", "receipt_no"):
        missing = {**projected, field: None}
        assert execute("precheck_receipt", {**RECEIPT, "rows": [missing]})["status"] == "blocked"


def test_hidden_fields_and_unregistered_tool_are_not_disclosed():
    with pytest.raises(ValueError) as err:
        execute("precheck_receipt", {**RECEIPT, "rows": [{**ROW, "internal_id": "敏感原文"}]})
    assert "敏感原文" not in str(err.value) and "internal_id" not in str(err.value)
    with pytest.raises(ValueError, match="不存在"):
        execute("create_waybill", {})
