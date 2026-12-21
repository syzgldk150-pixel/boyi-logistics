"""司机结算核对表。只排版已保存的候选行，不确认费用或创建结算单。"""

from decimal import Decimal

from shared.finance.delivery_bills import DELIVERY_FEE_TYPE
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


def _ronghui(line, details):
    """保留保存时的金额、符号和计入标记，不按当前规则重算历史收入。"""
    types = line["ronghui_types"]
    settled = _number(line["ronghui_amount"]) if line["ronghui_amount"] is not None else None
    delivery = _number(line["ronghui_delivery_fee"]) if line["ronghui_delivery_fee"] is not None else None
    if types is not None and not isinstance(types, list):
        raise ValueError("融辉结算分项无效")
    groups = {}
    counted = Decimal(0)
    for item in types or ():
        kind = item["type"]
        if (not isinstance(kind, str) or not kind.strip() or kind in groups
                or type(item["count"]) is not int or item["count"] < 1 or not isinstance(item["counted"], bool)):
            raise ValueError("融辉结算分项缺失或重复")
        amount = _number(item["amount"])
        groups[kind] = amount
        if item["counted"]:
            counted += amount
        details.append([line["tracking_number"], line["arrival_date"] or "待填", kind, amount,
                        item["count"], item["date"] or "—", item["counted"]])
    if delivery != groups.get(DELIVERY_FEE_TYPE):
        raise ValueError("融辉派送费与分项不符")
    if types is None:
        status = "未留明细"
    elif not types:
        status = "无数据"
    elif settled is None:
        status = "暂无实结"
    elif counted != settled:
        status = "分项不符，待核对"
    else:
        status = "已核对"
    return delivery, settled, status


def delivery_draft_xlsx(data, draft=None) -> bytes:
    """导出当前草稿或未分组运单。司机应付只计已确认行，网点实结另列。"""
    driver = data["driver"]["name"]
    name = draft["name"] if draft is not None else "未分组运单"
    totals = data["totals"]
    if not driver or not name or totals["count"] != len(data["confirmed"]):
        raise ValueError("司机或结算行信息不完整")
    rows = [
        ["司机", "结算草稿", "单号", "计费日期", "日期来源", "件数", "结算重量（kg）",
         "司机派送费", "增值费", "其他增值费", "其他增值费原因", "应付合计", "到付", "状态",
         "融辉派送费", "融辉实结", "分项核对"],
    ]
    details = [["单号", "计费日期", "融辉结算类型", "金额（元）", "笔数", "最近结算日", "计入实结"]]
    deliveries, settlements = [], []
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
            delivery, settled, status = _ronghui(line, details)
            if delivery is not None:
                deliveries.append(delivery)
            if status == "已核对":
                settlements.append(settled)
            rows.append([
                driver, name, code, date or "待填", _source(line) if date else "—",
                str(line["pieces"]) if line["pieces"] is not None else "—",
                _number(line["settlement_weight"]) if line["settlement_weight"] is not None else "—",
                _number(fee) if fee is not None else ("待填" if pending else "—"),
                "待填" if pending and added is None else _number(added),
                _number(line["extra_fee"]), line["extra_fee_reason"],
                "待填" if pending else _number(line["payable_total"]), _number(line["to_pay_amount"]),
                "待填" if pending else "已确认", delivery if delivery is not None else "—",
                settled if settled is not None else "—", status,
            ])
    if not seen or (draft is not None and len(seen) != draft["item_count"]):
        raise ValueError("结算草稿单数不符")
    rows.append([
        "仅已确认合计", f"{totals['count']} 单", None, None, None, None, None,
        _number(totals["delivery"]), _number(totals["value_added"]), _number(totals["extra"]), None,
        _number(totals["payable"]), _number(totals["to_pay"]), None,
    ])
    rows.append([
        "融辉合计", f"{len(seen)} 单", *([None] * 12),
        sum(deliveries) if len(deliveries) == len(seen) else "待核对",
        sum(settlements) if len(settlements) == len(seen) else "待核对",
        f"已核对 {len(settlements)}/{len(seen)} 单",
    ])
    return write_xlsx(
        "司机结算草稿", rows, widths=(18, 28, 26, 16, 16, 8, 18, 16, 14, 14, 28, 14, 14, 12, 16, 16, 26),
        extra_sheets=[("融辉费用明细", details, (26, 16, 30, 16, 10, 16, 14))],
    )
