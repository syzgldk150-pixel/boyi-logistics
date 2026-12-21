"""司机结算核对表。只排版已保存的候选行，不确认费用或创建结算单。"""

from decimal import Decimal

from shared.finance.xlsx import write_xlsx


def _number(value):
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError("金额或重量无效")
    return number


def _source(line):
    if line["date_source"] == "settlement":
        return "融辉结算日"
    if line["date_source"] == "arrival":
        return "首次到货日"
    if line["date_source"] == "manual" or line["entry_source"] == "manual":
        return "人工指定"
    return "原记录"


def delivery_draft_xlsx(data, draft=None) -> bytes:
    """导出当前草稿或未分组运单。合计沿用 Agent 已确认行的汇总，待填行不参与。"""
    driver = data["driver"]["name"]
    name = draft["name"] if draft is not None else "未分组运单"
    totals = data["totals"]
    if not driver or not name or totals["count"] != len(data["confirmed"]):
        raise ValueError("司机或结算行信息不完整")
    rows = [
        ["司机", "结算草稿", "单号", "计费日期", "日期来源", "件数", "结算重量（kg）",
         "司机派送费", "增值费", "其他增值费", "其他增值费原因", "应付合计", "到付", "状态"],
    ]
    seen = set()
    for pending, lines in ((True, data["manual_pending"]), (False, data["confirmed"])):
        for line in lines:
            code = line["tracking_number"]
            if not isinstance(code, str) or not code.strip() or code in seen:
                raise ValueError("单号缺失或重复")
            seen.add(code)
            date = line["arrival_date"]
            if not pending and not date:
                raise ValueError("已确认行缺少计费日期")
            fee, added = line["delivery_fee"], line["value_added_total"]
            rows.append([
                driver, name, code, date or "待填", _source(line) if date else "—",
                str(line["pieces"]) if line["pieces"] is not None else "—",
                _number(line["settlement_weight"]) if line["settlement_weight"] is not None else "—",
                _number(fee) if fee is not None else ("待填" if pending else "—"),
                "待填" if pending and added is None else _number(added),
                _number(line["extra_fee"]), line["extra_fee_reason"],
                "待填" if pending else _number(line["payable_total"]), _number(line["to_pay_amount"]),
                "待填" if pending else "已确认",
            ])
    if not seen or (draft is not None and len(seen) != draft["item_count"]):
        raise ValueError("结算草稿单数不符")
    rows.append([
        "仅已确认合计", f"{totals['count']} 单", None, None, None, None, None,
        _number(totals["delivery"]), _number(totals["value_added"]), _number(totals["extra"]), None,
        _number(totals["payable"]), _number(totals["to_pay"]), None,
    ])
    return write_xlsx("司机结算草稿", rows, widths=(18, 28, 26, 16, 16, 8, 18, 16, 14, 14, 28, 14, 14, 12))
