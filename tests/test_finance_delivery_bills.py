"""财务 · 派件账单的纯规则（shared.finance.delivery_bills）。数据均为虚构。"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from shared.finance.delivery_bills import (
    build_bill,
    parse_value_added,
    value_added_basis,
    value_added_types_for,
    delivery_fee,
    describe_rule,
    parse_codes,
    parse_driver_id,
    parse_driver_name,
    parse_extra_fee,
    parse_rule_form,
    parse_settings,
    ronghui_fee_fields,
    segment_examples,
    select_delivery_rule,
    settlement_entries,
    summarize_settlement,
    _type_view,
    type_counted,
)
from shared.finance.errors import FinanceValidationError

D = dt.date
SETTINGS = {"include_types": [], "exclude_types": [], "value_added_types": ["付上楼费收入", "付卸货费"],
            "no_fee_methods": ["自提"]}


def seg(start, first_weight, first_price, extra_price):
    return {"from": start, "first_weight": first_weight, "first_price": first_price, "extra_price": extra_price}


def rule(effective="2026-11-01", start="10", base="30", extra="0.5", rounding="exact", rule_id=1, segments=None):
    segments = segments or [seg("0", base, start, extra)]
    parsed = parse_rule_form({"effective_from": effective, "segments": segments, "rounding": rounding})
    return {"id": rule_id, "effective_from": effective, "status": "active", "content": parsed["content"],
            "segments": segments, "rounding": rounding}


# 用户 2026-11-25 给的形状（数字虚构）：每段有自己的首重价和续重单价，正好等于下一段起点按下一段算。
SEGMENTS = [seg("0", "1", "5", "1"), seg("50", "50", "30", "0.5"), seg("200", "200", "100", "0.3")]


def settle(code, kind, amount, date="2026-11-05", weight="45.5", pieces="3", deleted="否"):
    return {"BILL_CODE": code, "BALANCE_TYPE": kind, "BALANCE_CUR_MONEY": amount, "BALANCE_DATE": f"{date} 10:00:00",
            "SETTLEMENT_WEIGHT": weight, "PIECE_NUMBER": pieces, "BL_DEL": deleted}


@pytest.mark.parametrize(("weight", "rounding", "expected"), [
    ("20", "exact", "10.00"), ("30", "exact", "10.00"), ("45.5", "exact", "17.75"),
    ("30.2", "ceil_kg", "10.50"), ("31", "ceil_kg", "10.50"), ("0", "exact", "10.00"),
])
def test_delivery_fee_start_price_plus_overweight(weight, rounding, expected):
    amount, steps = delivery_fee(rule(rounding=rounding), Decimal(weight))
    assert str(amount) == expected
    assert steps[-1] == f"合计 {expected}"


@pytest.mark.parametrize(("weight", "expected"), [
    ("0.5", "5.00"), ("1", "5.00"), ("49.9", "53.90"),  # 第 1 段：5 + 超过 1kg 部分 × 1
    ("50", "30.00"), ("120", "65.00"), ("199.99", "105.00"),  # 正好 50 按第 2 段：30 + 超过 50kg 部分 × 0.5
    ("200", "100.00"), ("250", "115.00"),  # 第 3 段不设上限
])
def test_delivery_fee_by_weight_segments(weight, expected):
    amount, steps = delivery_fee(rule(segments=SEGMENTS), Decimal(weight))
    assert str(amount) == expected
    assert steps[-1] == f"合计 {expected}" and "这一档" in steps[0]


def test_segments_with_whole_kilogram_rounding():
    amount, _ = delivery_fee(rule(segments=SEGMENTS, rounding="ceil_kg"), Decimal("120.2"))
    assert str(amount) == "65.50"  # 30 + 71 × 0.5


def test_describe_rule_lists_every_segment():
    text = describe_rule({"segments": SEGMENTS, "rounding": "exact"})
    assert text.startswith("0–50 公斤：起步价 5 元（含 1 公斤），超出每公斤 1 元；50–200 公斤：")
    assert text.endswith("200 公斤以上：起步价 100 元（含 200 公斤），超出每公斤 0.3 元；超出部分按实际重量；正好在分界按下一段算")


def test_segment_examples_show_each_range_start_and_last_kilogram():
    # 每段给起点和到下一段前 1 公斤的金额，最后一段只给起点；分界前后的变化一眼可见。
    examples = segment_examples(rule(segments=SEGMENTS))
    assert examples == [
        [{"weight": "0", "amount": "5.00"}, {"weight": "49", "amount": "53.00"}],
        [{"weight": "50", "amount": "30.00"}, {"weight": "199", "amount": "104.50"}],
        [{"weight": "200", "amount": "100.00"}],
    ]
    # 不足 1 公斤宽的段只给起点。
    narrow = rule(segments=[seg("0", "0", "5", "1"), seg("0.5", "0.5", "6", "1")])
    assert segment_examples(narrow) == [[{"weight": "0", "amount": "5.00"}], [{"weight": "0.5", "amount": "6.00"}]]


def test_rule_form_errors_point_at_the_field_people_fill():
    with pytest.raises(FinanceValidationError, match="第 2 段的“到”必须大于这一段的起点 50 公斤"):
        parse_rule_form({"effective_from": "2026-11-01", "rounding": "exact",
                         "segments": [seg("0", "1", "5", "1"), seg("50", "1", "5", "1"), seg("40", "1", "5", "1")]})
    with pytest.raises(FinanceValidationError, match="第 2 段的起步价"):
        parse_rule_form({"effective_from": "2026-11-01", "rounding": "exact",
                         "segments": [seg("0", "1", "5", "1"), seg("50", "50", "", "0.5")]})


def test_rule_form_rejects_bad_input():
    def form(**changes):
        return {"effective_from": "2026-11-01", "segments": SEGMENTS, "rounding": "exact", **changes}

    for bad in (form(segments=[seg("0", "30", "-1", "1")]), form(rounding="round"), form(effective_from="2026/11/01"),
                form(segments=[seg("0", "30", "1.00001", "1")]), form(segments=[]),
                form(segments=[seg("5", "1", "5", "1")]),  # 第 1 段必须从 0 起
                form(segments=[seg("0", "1", "5", "1"), seg("50", "1", "5", "1"), seg("50", "1", "5", "1")]),
                form(segments=[seg("0", "1", "5", "1"), {"from": "50", "first_weight": "50"}]),
                form(start_price="10")):
        with pytest.raises(FinanceValidationError):
            parse_rule_form(bad)


def test_counted_types_default_to_payments_with_overrides():
    assert type_counted("付派送费", [], [])
    assert type_counted("付上楼费收入", [], [])
    assert not type_counted("派到付款", [], [])
    assert not type_counted("收工单罚款", [], [])
    assert type_counted("收工单罚款", ["收工单罚款"], [])
    assert not type_counted("付回单服务费", [], ["付回单服务费"])


def test_settlement_rows_group_by_waybill_and_skip_unrelated():
    grouped = settlement_entries([
        settle("r001", "付派送费", "40.5"), settle("R001", "派到付款", "-300"), settle("R001", "付到付款手续费", "3"),
        settle("", "收系统费", "-15"), settle("R002", "付派送费", "20", deleted="是"),
    ])
    assert set(grouped) == {"R001"}
    summary = summarize_settlement(grouped["R001"], [], [])
    assert summary["amount"] == Decimal("43.5")
    assert summary["value_added"] == Decimal("0") and summary["other_income"] == Decimal("3")
    assert summary["settled"] and summary["settled_on"] == "2026-11-05"
    assert summary["settlement_weight"] == Decimal("45.5") and summary["pieces"] == 3
    assert [item["type"] for item in summary["types"]] == ["付派送费", "付到付款手续费", "派到付款"]
    assert summary["to_pay"] == Decimal("300")  # 到付＝派到付款的相反数，不进融辉结算金额


@pytest.mark.parametrize("weight,reason", [("47", "重量不一致"), ("", "缺少结算重量"),
                                            ("-1", "缺少结算重量"), ("无效", "缺少结算重量")])
def test_split_fee_requires_reliable_weight_for_driver_only(weight, reason):
    settlements = settlement_entries([
        settle("R001", "付派送费", "30"), settle("R001", "付派送费", "1.25", weight=weight),
        settle("R003", "付派送费", "20"),
    ])
    bill = build_bill(arrivals=arrivals(), settlements=settlements, known_arrivals=[], missing_dates=[],
                      settings=SETTINGS, rules=[rule()], items={})
    blocked, valid = bill["rows"]
    assert blocked["ronghui_delivery_fee"] == "31.2500" and blocked["settlement_weight"] is None
    assert not blocked["can_confirm"] and reason in blocked["problems"][0]
    assert blocked["delivery_fee"] is blocked["payable_total"] is None
    assert valid["can_confirm"] and bill["summary"]["blocked_count"] == 1
    assert bill["summary"]["payable_total"] == valid["payable_total"]


def test_ronghui_fee_fields_distinguish_zero_missing_and_duplicate_groups():
    entries = settlement_entries([
        settle("R001", "付派送费", "9"), settle("R001", "付派送费", "-9"),
        settle("R001", "付派送费折让", "-2"), settle("R001", "付仓储费收入", "26"),
    ])
    fields = ronghui_fee_fields(summarize_settlement(entries["R001"], [], [])["types"])
    assert fields["ronghui_delivery_fee"] == "0.0000"
    parts = fields["ronghui_types"]
    assert parts[0]["count"] == 2 and len(parts) == 3
    assert ronghui_fee_fields(parts[1:])["ronghui_delivery_fee"] is None
    with pytest.raises(FinanceValidationError, match="分组重复"):
        ronghui_fee_fields([*parts, parts[0]])


def test_settlement_rows_fail_closed_on_changed_page():
    with pytest.raises(FinanceValidationError):
        settlement_entries([{"BILL_CODE": "R1", "BALANCE_TYPE": "付派送费"}])
    with pytest.raises(FinanceValidationError):
        settlement_entries([settle("R1", "付派送费", "abc")])
    with pytest.raises(FinanceValidationError):
        settlement_entries([settle("R1", "付派送费", "1", deleted="未知")])


def test_value_added_and_other_income_split_counted_types():
    # 2026-11-26：增值费＝设置里的增值费结算类型；其余计入的（付派送费除外）是其他收入；不计入的两边都不算。
    grouped = settlement_entries([
        settle("R001", "付派送费", "40"), settle("R001", "付上楼费收入", "35.36"), settle("R001", "付卸货费", "10"),
        settle("R001", "付代收货款手续费", "2.5"), settle("R001", "付等通知放货费", "5"), settle("R001", "派到付款", "-300"),
        settle("R001", "付异形件加收", "8"), settle("R001", "付派送费折让", "-19.5"),
    ])
    summary = summarize_settlement(grouped["R001"], [], ["付异形件加收"], ["付上楼费收入", "付卸货费"])
    assert summary["amount"] == Decimal("73.36")
    assert summary["value_added"] == Decimal("45.36") and summary["other_income"] == Decimal("7.5")
    parts = {item["type"]: item["part"] for item in summary["types"]}
    assert parts == {"付派送费": "delivery", "付上楼费收入": "value_added", "付卸货费": "value_added",
                     "付代收货款手续费": "other", "付等通知放货费": "other", "派到付款": "", "付异形件加收": "",
                     "付派送费折让": "delivery"}


def test_settings_validation():
    parsed = parse_settings({"include_types": ["收工单罚款"], "exclude_types": []})
    assert "lookahead_days" not in parsed
    assert parsed["value_added_types"] == ["付上楼费收入", "付卸货费", "付清点费收入"] and parsed["no_fee_methods"] == ["自提"]
    custom = parse_settings({"include_types": [], "exclude_types": [],
                             "value_added_types": ["付上楼费收入"], "no_fee_methods": ["自提", "预约自提"]})
    assert custom["value_added_types"] == ["付上楼费收入"] and custom["no_fee_methods"] == ["自提", "预约自提"]
    for bad in ({"lookahead_days": 40, "include_types": [], "exclude_types": []},
                {"lookahead_days": True, "include_types": [], "exclude_types": []},
                {"include_types": ["a"], "exclude_types": ["a"]},
                {"include_types": [], "exclude_types": [], "other": 1},
                {"include_types": [], "exclude_types": [], "value_added_types": ["付派送费"]},
                {"include_types": [], "exclude_types": [], "value_added_types": ["付派送费折让"]},
                {"include_types": [], "exclude_types": ["付卸货费"], "value_added_types": ["付卸货费"]},
                {"include_types": [], "exclude_types": [], "no_fee_methods": [""]}):
        with pytest.raises(FinanceValidationError):
            parse_settings(bad)


def arrivals():
    return [
        {"tracking_number": "R001", "arrival_date": "2026-11-04", "goods_name": "家具", "delivery_method": "派送"},
        {"tracking_number": "R002", "arrival_date": "2026-11-04", "goods_name": "百货", "delivery_method": "自提"},
        {"tracking_number": "R003", "arrival_date": "2026-11-05", "goods_name": "床垫", "delivery_method": "派送"},
    ]


def test_build_bill_only_settled_waybills_with_totals():
    settlements = settlement_entries([
        settle("R001", "付派送费", "40.5"), settle("R001", "付上楼费收入", "12"), settle("R001", "付代收货款手续费", "2"),
        settle("R001", "派到付款", "-120"),
        settle("R002", "付回单服务费", "3"),  # 只有回单服务费：派送费没结算，不进账单
        settle("R003", "付派送费", "18", weight="20", pieces="1"), settle("R003", "付卸货费", "15"),
        settle("R009", "付派送费", "25", date="2026-11-05"),  # 到货表里没有
    ])
    # 迁移 093 时期人工保存的增值费（open 行）不再计入，增值费只看融辉结算明细。
    items = {"R003": {"status": "open", "value_added_total": "99.0000", "revision": 2, "lines": [{"fee_name": "上楼费"}]}}
    bill = build_bill(arrivals=arrivals(), settlements=settlements,
                      known_arrivals=["R001", "R002", "R003"], missing_dates=["2026-11-20"],
                      settings=SETTINGS, rules=[rule()], items=items)
    rows = {row["tracking_number"]: row for row in bill["rows"]}
    assert set(rows) == {"R001", "R003"}
    assert rows["R001"]["ronghui_amount"] == "54.5000" and rows["R001"]["delivery_fee"] == "17.7500"
    assert rows["R001"]["value_added_total"] == "12.0000" and rows["R001"]["other_income"] == "2.0000"
    assert rows["R001"]["payable_total"] == "29.7500" and rows["R001"]["can_confirm"]
    assert rows["R003"]["delivery_fee"] == "10.0000" and rows["R003"]["payable_total"] == "25.0000"
    assert rows["R003"]["item_revision"] == 2 and not rows["R003"]["no_delivery_fee"]
    assert [row["tracking_number"] for row in bill["unsettled"]] == ["R002"]
    assert bill["missing_in_arrival"] == [{"tracking_number": "R009", "settled_on": "2026-11-05", "ronghui_amount": "25.0000"}]
    summary = bill["summary"]
    assert (summary["arrival_count"], summary["settled_count"], summary["unsettled_count"]) == (3, 2, 1)
    assert summary["ronghui_total"] == "87.5000" and summary["payable_total"] == "54.7500"
    assert summary["difference_total"] == "32.7500" and summary["value_added_total"] == "27.0000"
    assert summary["other_income_total"] == "2.0000"
    # 2026-12-02：到付列＋顶部到付合计，只显示、不进应付和差额。
    assert rows["R001"]["to_pay_amount"] == "120.0000" and rows["R003"]["to_pay_amount"] is None
    assert summary["to_pay_total"] == "120.0000" and summary["to_pay_count"] == 1


def test_uploaded_codes_limit_bill_keep_upload_order_and_explain_absent():
    settlements = settlement_entries([
        settle("R001", "付派送费", "40.5"), settle("R003", "付派送费", "18", weight="20"),
        settle("R009", "付派送费", "25"), settle("R008", "付派送费", "30", date="2026-10-20"),
    ])
    codes = parse_codes([" r003", "R001", "R001", "R009", "R007", "R005", "R008", ""])
    assert codes == ["R003", "R001", "R009", "R007", "R005", "R008"]
    bill = build_bill(arrivals=arrivals(), settlements=settlements,
                      known_arrivals=["R001", "R003", "R007"], missing_dates=[], settings=SETTINGS, rules=[rule()],
                      items={}, codes=codes)
    assert [row["tracking_number"] for row in bill["rows"]] == ["R003", "R001"]  # 按上传顺序，不按日期
    assert bill["unsettled"] == [] and [row["tracking_number"] for row in bill["missing_in_arrival"]] == ["R009", "R008"]
    assert bill["summary"]["arrival_count"] == 2 and bill["summary"]["ronghui_total"] == "58.5000"
    assert bill["codes"]["count"] == 6
    reasons = {item["tracking_number"]: item["reason"] for item in bill["codes"]["absent"]}
    assert list(reasons) == ["R007", "R005"]
    assert "不在所选范围" in reasons["R007"] and "每日到货表" in reasons["R005"]
    assert build_bill(arrivals=arrivals(), settlements=settlements,
                      known_arrivals=[], missing_dates=[], settings=SETTINGS, rules=[rule()], items={})["codes"] is None


def test_parse_codes_rejects_bad_lists():
    assert parse_codes(None) is None and parse_codes([" ", ""]) is None
    for bad in ("R001", ["R 001"], ["R001;"], [True], ["-"], [f"R{index}" for index in range(5001)]):
        with pytest.raises(FinanceValidationError):
            parse_codes(bad)


def test_self_pickup_has_no_delivery_fee_and_still_confirms():
    settlements = settlement_entries([
        settle("R002", "付派送费", "6", weight=""), settle("R002", "付上楼费收入", "20"),
    ])
    bill = build_bill(arrivals=arrivals(), settlements=settlements,
                      delivery_methods={"R002": {"delivery_method": "自提"}},
                      known_arrivals=[], missing_dates=[], settings=SETTINGS, rules=[], items={})
    row = bill["rows"][0]
    assert row["tracking_number"] == "R002" and row["no_delivery_fee"]
    # 自提不需要派送费规则，也不需要结算重量。
    assert row["delivery_fee"] is None and row["delivery_rule_id"] is None and row["problems"] == []
    assert row["payable_total"] == "20.0000" and row["can_confirm"]
    assert "不算派送费" in row["delivery_steps"][0]
    # 预约自提按设置决定。
    other = build_bill(arrivals=[{**arrivals()[1], "delivery_method": "预约自提"}], settlements=settlements,
                       known_arrivals=[], missing_dates=[], settings=SETTINGS, rules=[rule()], items={})["rows"][0]
    assert not other["no_delivery_fee"] and not other["can_confirm"]
    assert "缺少结算重量" in other["problems"][0]


def test_build_bill_without_rule_blocks_confirmation_and_keeps_confirmed_amounts():
    settlements = settlement_entries([settle("R001", "付派送费", "40.5"), settle("R003", "付派送费", "30")])
    confirmed = {"R003": {"status": "confirmed", "value_added_total": "0", "revision": 1, "delivery_fee": "9.0000",
                          "delivery_rule_id": 7, "delivery_steps": ["旧规则"], "payable_total": "9.0000",
                          "ronghui_amount": "28.0000", "lines": []}}
    bill = build_bill(arrivals=arrivals(), settlements=settlements,
                      known_arrivals=[], missing_dates=[], settings=SETTINGS,
                      rules=[rule(effective="2026-12-01")], items=confirmed)
    rows = {row["tracking_number"]: row for row in bill["rows"]}
    assert not rows["R001"]["can_confirm"] and rows["R001"]["delivery_fee"] is None
    assert "派送费规则" in rows["R001"]["problems"][0]
    assert rows["R003"]["status"] == "confirmed" and rows["R003"]["delivery_fee"] == "9.0000"
    assert "与确认时" in rows["R003"]["problems"][0]
    assert bill["summary"]["blocked_count"] == 1


def test_latest_rule_on_or_before_arrival_date_applies():
    settlements = settlement_entries([settle("R001", "付派送费", "40", weight="10")])
    rules = [rule(effective="2026-10-01", start="8", rule_id=1), rule(effective="2026-11-04", start="12", rule_id=2),
             rule(effective="2026-11-10", start="99", rule_id=3)]
    bill = build_bill(arrivals=arrivals()[:1], settlements=settlements,
                      known_arrivals=[], missing_dates=[], settings=SETTINGS,
                      rules=rules, items={})
    row = bill["rows"][0]
    assert row["delivery_rule_id"] == 2 and row["delivery_fee"] == "12.0000"


def test_fingerprint_changes_with_saved_state():
    settlements = settlement_entries([settle("R001", "付派送费", "40")])
    kwargs = dict(arrivals=arrivals()[:1], settlements=settlements,
                  known_arrivals=[], missing_dates=[], settings=SETTINGS, rules=[rule()])
    first = build_bill(**kwargs, items={})["rows"][0]["fingerprint"]
    second = build_bill(**kwargs, items={"R001": {"status": "open", "value_added_total": "5", "revision": 1}})["rows"][0]
    third = build_bill(**{**kwargs, "settlements": settlement_entries([settle("R001", "付派送费", "40"),
                                                                        settle("R001", "付卸货费", "5")])}, items={})
    assert third["rows"][0]["fingerprint"] not in {first, second["fingerprint"]}
    assert first != second["fingerprint"]


def test_driver_rule_applies_when_set_otherwise_default():
    """2026-12-01：司机单独的派送费规则优先（按执行日期），没有就用默认那套。"""
    default = rule(effective="2026-11-01", start="10", rule_id=1)
    own = {**rule(effective="2026-11-03", start="20", rule_id=2), "driver_id": 9}
    rules = [default, own]
    assert select_delivery_rule(rules, D(2026, 11, 6), 9)["id"] == 2
    assert select_delivery_rule(rules, D(2026, 11, 2), 9)["id"] == 1  # 早于司机第一版：用默认
    assert select_delivery_rule(rules, D(2026, 11, 6), 8)["id"] == 1  # 别的司机没单独设
    assert select_delivery_rule(rules, D(2026, 11, 6))["id"] == 1  # 没分配
    settlements = settlement_entries([settle("R001", "付派送费", "40", weight="10"), settle("R003", "付派送费", "30", weight="10")])
    items = {"R001": {"status": "open", "revision": 1, "driver_id": 9}}
    bill = build_bill(arrivals=arrivals(), settlements=settlements,
                      known_arrivals=[], missing_dates=[], settings=SETTINGS, rules=rules, items=items,
                      drivers={9: "张师傅"})
    rows = {row["tracking_number"]: row for row in bill["rows"]}
    assert rows["R001"]["driver_name"] == "张师傅" and rows["R001"]["delivery_rule_id"] == 2
    assert rows["R001"]["delivery_fee"] == "20.0000" and "张师傅" in rows["R001"]["delivery_steps"][0]
    assert rows["R003"]["driver_id"] is None and rows["R003"]["delivery_rule_id"] == 1
    moved = build_bill(arrivals=arrivals(), settlements=settlements,
                       known_arrivals=[], missing_dates=[], settings=SETTINGS, rules=rules,
                       items={"R001": {"status": "open", "revision": 2, "driver_id": None}})
    assert moved["rows"][0]["fingerprint"] != rows["R001"]["fingerprint"]


def test_driver_name_and_id_validation():
    assert parse_driver_name("  张 师傅 ") == "张 师傅"
    for bad in ("", "  ", None, "x" * 41, "张\n三", 5):
        with pytest.raises(FinanceValidationError):
            parse_driver_name(bad)
    assert parse_driver_id("12") == 12 and parse_driver_id(None, allow_none=True) is None
    for bad in (None, "0", "-1", "a", True, 1.5):
        with pytest.raises(FinanceValidationError):
            parse_driver_id(bad)


def test_extra_fee_counts_in_payable_and_is_locked_after_confirmation():
    """2026-12-03：其他增值费人工录入、默认 0，算进应付；确认后取确认时记下的应付。"""
    settlements = settlement_entries([settle("R001", "付派送费", "40.5"), settle("R001", "付上楼费收入", "12"),
                                      settle("R003", "付派送费", "18", weight="20", pieces="1")])
    items = {"R001": {"status": "open", "extra_fee": "8.5000", "extra_fee_reason": "搬上 6 楼", "revision": 3, "lines": []}}
    bill = build_bill(arrivals=arrivals(), settlements=settlements,
                      known_arrivals=["R001", "R003"], missing_dates=[], settings=SETTINGS, rules=[rule()], items=items)
    rows = {row["tracking_number"]: row for row in bill["rows"]}
    assert rows["R001"]["extra_fee"] == "8.5000" and rows["R001"]["extra_fee_reason"] == "搬上 6 楼"
    assert rows["R001"]["payable_total"] == "38.2500"  # 17.75 + 12 + 8.5
    assert rows["R003"]["extra_fee"] == "0.0000" and rows["R003"]["extra_fee_reason"] == ""
    assert bill["summary"]["extra_fee_total"] == "8.5000" and bill["summary"]["payable_total"] == "48.2500"
    before = rows["R001"]["fingerprint"]
    items["R001"]["extra_fee"] = "9.0000"
    again = build_bill(arrivals=arrivals(), settlements=settlements,
                       known_arrivals=["R001", "R003"], missing_dates=[], settings=SETTINGS, rules=[rule()], items=items)
    assert again["rows"][0]["fingerprint"] != before


def test_parse_extra_fee_needs_reason_and_non_negative_amount():
    assert parse_extra_fee({"amount": "12.5", "reason": "  上 楼  "}) == (Decimal("12.5000"), "上 楼")
    assert parse_extra_fee({"amount": "0", "reason": "旧原因"}) == (Decimal("0.0000"), "")
    assert parse_extra_fee({"amount": "", "reason": None}) == (Decimal("0.0000"), "")
    for payload, message in (({"amount": "5"}, "原因"), ({"amount": "-1", "reason": "x"}, "0 到"),
                             ({"amount": "abc", "reason": "x"}, "有效数字"), ({"amount": "1", "reason": "x" * 201}, "200"),
                             ({"amount": "1", "reason": "x", "other": 1}, "无效")):
        with pytest.raises(FinanceValidationError, match=message):
            parse_extra_fee(payload)


# -- 每版规则勾选算给司机的增值费（2026-12-04 用户定） ---------------------------------------------

def test_value_added_selection_validation():
    assert parse_value_added(None) is None
    assert parse_value_added([]) == []
    good = parse_value_added([{"fee_kind": "k1", "fee_name": "上楼费", "ronghui_type": " 付上楼费收入 "}])
    assert good == [{"fee_kind": "k1", "fee_name": "上楼费", "ronghui_type": "付上楼费收入"}]
    # 2026-12-06：几项费用可以对同一个结算类型，钱只算一次、说明里合在一起写。
    shared = parse_value_added([{"fee_kind": "k7", "fee_name": "开箱清点", "ronghui_type": "付清点费收入"},
                                {"fee_kind": "k9", "fee_name": "码放", "ronghui_type": "付清点费收入"},
                                {"fee_kind": "k1", "fee_name": "上楼费", "ronghui_type": "付上楼费收入"}])
    assert len(shared) == 3
    rule = {"effective_from": "2026-11-14", "value_added": shared}
    assert value_added_types_for(rule, {"value_added_types": []}) == ["付清点费收入", "付上楼费收入"]
    assert "开箱清点/码放（付清点费收入）、上楼费（付上楼费收入）" in value_added_basis(rule)
    for bad, text in [
        ([{"fee_kind": "k1", "fee_name": "上楼费", "ronghui_type": ""}], "还没选对应的融辉结算类型"),
        ([{"fee_kind": "k1", "fee_name": "上楼费", "ronghui_type": "付派送费折让"}], "算派送费"),
        ([{"fee_kind": "k1", "fee_name": "上楼费", "ronghui_type": "付上楼费收入"},
          {"fee_kind": "k1", "fee_name": "上楼费", "ronghui_type": "付卸货费"}], "勾选了两次"),
        ([{"fee_kind": "k1", "fee_name": "上楼费", "ronghui_type": "付上楼费收入", "amount": "9"}], "无效"),
        ("上楼费", "无效"),
    ]:
        with pytest.raises(FinanceValidationError, match=text):
            parse_value_added(bad)


def test_rule_selection_decides_value_added_per_row():
    settlements = settlement_entries([
        settle("R001", "付派送费", "40.5"), settle("R001", "付上楼费收入", "12"), settle("R001", "付卸货费", "5"),
        settle("R002", "付派送费", "10"), settle("R002", "付卸货费", "7"),
    ])
    chosen = {**rule(), "revision": 3,
              "value_added": [{"fee_kind": "k1", "fee_name": "上楼费", "ronghui_type": "付上楼费收入"}]}
    kwargs = dict(arrivals=arrivals()[:2], settlements=settlements,
                  delivery_methods={"R002": {"delivery_method": "自提"}},
                  known_arrivals=[], missing_dates=[], settings=SETTINGS, items={})
    rows = {row["tracking_number"]: row for row in build_bill(**kwargs, rules=[chosen])["rows"]}
    # 只勾了上楼费：卸货费算其他收入；自提单也按同一版规则分增值费。
    assert rows["R001"]["value_added_total"] == "12.0000" and rows["R001"]["other_income"] == "5.0000"
    assert rows["R002"]["value_added_total"] == "0.0000" and rows["R002"]["other_income"] == "7.0000"
    assert rows["R001"]["value_added_rule_id"] == 1 and rows["R001"]["value_added_rule_revision"] == 3
    assert "上楼费（付上楼费收入）" in rows["R001"]["value_added_basis"]
    # 规则没勾过（2026-12-04 前的规则）沿用设置里的两种类型。
    old = {row["tracking_number"]: row for row in build_bill(**kwargs, rules=[rule()])["rows"]}
    assert old["R001"]["value_added_total"] == "17.0000" and "设置" in old["R001"]["value_added_basis"]
    nothing = build_bill(**kwargs, rules=[{**chosen, "value_added": []}])["rows"][0]
    assert nothing["value_added_total"] == "0.0000" and "不算" in nothing["value_added_basis"]
    # 勾选改了（版本号变）指纹也变，旧快照不能确认。
    again = build_bill(**kwargs, rules=[{**chosen, "revision": 4}])["rows"][0]
    assert again["fingerprint"] != rows["R001"]["fingerprint"]


def test_settlement_remarks_are_shown_per_type_but_not_part_of_amounts():
    """2026-12-06：详情里每个结算类型下面写融辉备注（如“付其他费用”里的“拆托费”），只给人看，不进确认记录。"""
    rows = [{"BILL_CODE": "R9", "BALANCE_TYPE": "付其他费用", "BALANCE_CUR_MONEY": "10", "BALANCE_DATE": "2026-11-05 08:00:00",
             "BL_DEL": "否", "REMARK": "【自动扣款】拆托费"},
            {"BILL_CODE": "R9", "BALANCE_TYPE": "付清点费收入", "BALANCE_CUR_MONEY": "20", "BALANCE_DATE": "2026-11-05 08:00:00",
             "BL_DEL": "否", "REMARK": "【自动扣款】码放费"},
            {"BILL_CODE": "R9", "BALANCE_TYPE": "付清点费收入", "BALANCE_CUR_MONEY": "5", "BALANCE_DATE": "2026-11-05 08:00:00",
             "BL_DEL": "否", "REMARK": "【自动扣款】码放费"},
            {"BILL_CODE": "R9", "BALANCE_TYPE": "付派送费", "BALANCE_CUR_MONEY": "30", "BALANCE_DATE": "2026-11-05 08:00:00",
             "BL_DEL": "否", "SETTLEMENT_WEIGHT": "10", "PIECE_NUMBER": "1"}]
    summary = summarize_settlement(settlement_entries(rows)["R9"], [], [], ["付清点费收入", "付其他费用"])
    assert summary["remarks"] == {"付其他费用": ["【自动扣款】拆托费"], "付清点费收入": ["【自动扣款】码放费"]}
    assert summary["value_added"] == Decimal("35")
    assert all("remarks" not in item for item in _type_view(summary["types"]))


def test_station_ownership_uses_actual_delivery_settlement_even_after_transfer():
    all_sites = [{**a, "destination_station": "其他原目的站"} for a in arrivals()]
    entries = settlement_entries([settle("R001", "付派送费", "20.53"), settle("R002", "付上楼费收入", "2"),
                                  {**settle("R003", "付派送费", "18"), "BL_DEL": "是"}])
    inputs = dict(arrivals=all_sites, settlements=entries, known_arrivals=[], missing_dates=[], settings=SETTINGS,
                  rules=[rule()], items={})
    monthly = build_bill(**inputs)
    assert [r["tracking_number"] for r in monthly["rows"]] == ["R001"]
    assert monthly["summary"]["arrival_count"] == 1 and monthly["unsettled"] == []
    scanned = build_bill(**inputs, codes=["R003", "R001", "R002"])
    assert scanned["codes"]["absent"] == [] and scanned["rows"] == monthly["rows"]
    assert [r["tracking_number"] for r in scanned["unsettled"]] == ["R003", "R002"]
