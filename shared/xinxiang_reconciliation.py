"""韵达新湘对账。整期按运单编号汇总，只在最终结账时舍入。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from decimal import Decimal, Inexact, localcontext
import re

from shared.finance.money import format_money, quantize_money, to_decimal

PICKERS = ("罗君", "阳爱芳")
COLUMNS = (
    "运单编号", "寄件人", "寄件手机", "收货人", "收货电话", "货物名称", "包装类型", "派送方式",
    "件数", "结算重量", "录单运费", "支付类型", "到付款", "发件日期", "取件员",
)
RATES = {"piece": Decimal("0.6"), "order": Decimal("1.2"), "weight": Decimal("0.03")}
_NUMBER = re.compile(r"-?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?")


def parse_day(value: str) -> date:
    try:
        day = date.fromisoformat(value)
        if day.isoformat() == value:
            return day
    except (ValueError, TypeError):
        pass
    raise ValueError("日期必须为有效的 YYYY-MM-DD")


def _decimal_text(number: Decimal, *, money: bool = False) -> str:
    """去掉无意义尾零，但保留分以下的精度。"""
    whole, _, fraction = format(number, "f").partition(".")
    fraction = fraction.rstrip("0")
    if money:
        fraction = fraction.ljust(2, "0")
    return f"{whole}.{fraction}" if fraction else whole


def parse_number(value: str, field_name: str) -> Decimal:
    """Validate raw grouping before any upstream field adapter removes commas."""
    if not _NUMBER.fullmatch(value):
        raise ValueError(f"{field_name}缺失或无效")
    return to_decimal(value)


def _normalize(row: dict[str, str], start: date, end: date) -> None:
    if not row["运单编号"] or "*" in row["运单编号"]:
        raise ValueError("运单编号缺失或不完整")
    if not start <= parse_day(row["发件日期"]) <= end:
        raise ValueError("发件日期超出查询范围")
    for key in ("件数", "结算重量", "录单运费", "到付款"):
        value = row[key]
        if key == "到付款" and not value:
            continue
        number = parse_number(value, key)
        if key == "件数" and (number < 0 or number != number.to_integral_value()):
            raise ValueError("件数必须是非负整数")
        if key == "结算重量" and number < 0:
            raise ValueError("结算重量不能为负数")
        row[key] = _decimal_text(number, money=key in ("录单运费", "到付款"))


def settlement_totals(
    rows: list[dict[str, str]], *, freight: Decimal | None = None, rates=None, carry: Decimal = Decimal(0)
) -> dict:
    """同一份费率和汇总口径。原站预览用录单价，做账时须明确提供已核实的实扣。"""
    prices = RATES if rates is None else rates
    # 中间值不按日、不按单、不按费用项目舍入。
    with localcontext() as ctx:
        ctx.prec = 50
        ctx.traps[Inexact] = True
        pieces = sum(int(row["件数"]) for row in rows)
        weight = sum(Decimal(row["结算重量"]) for row in rows)
        cost = sum(Decimal(row["录单运费"]) for row in rows) if freight is None else freight
        piece_fee = pieces * prices["piece"]
        order_fee = len(rows) * prices["order"]
        weight_fee = weight * prices["weight"]
        # 同一张结账单分批核实时，带上已制证部分未舍入合计与实记金额的差额。
        total = cost + piece_fee + order_fee + weight_fee + carry
        ctx.traps[Inexact] = False
        return {
            "orders": len(rows),
            "pieces": pieces,
            "weight": _decimal_text(weight),
            "cost": _decimal_text(cost, money=True),
            "piece_fee": _decimal_text(piece_fee, money=True),
            "order_fee": _decimal_text(order_fee, money=True),
            "weight_fee": _decimal_text(weight_fee, money=True),
            **({"carry": _decimal_text(carry, money=True)} if carry else {}),
            "total": format_money(total),
        }


def settlement_adjustment(freight: Decimal, previous: Decimal, billed: Decimal) -> dict:
    """先对原结账期累计应收舍入到分，再减已入账额，避免补退费重复舍入。"""
    with localcontext() as ctx:
        ctx.prec = 50
        carry = previous - billed
        change = quantize_money(previous + freight) - billed
        return {
            "cost": _decimal_text(freight, money=True),
            **({"carry": _decimal_text(carry, money=True)} if carry else {}),
            "total": format_money(change),
        }


def build_statement(
    rows: Iterable[Mapping[str, object]], *, start: str, end: str, errors: Iterable[str] = (),
) -> dict:
    """只返回对账列。上游任一来源不完整时，仍可预览可信明细，但不公布部分账款。"""
    first, last = parse_day(start), parse_day(end)
    if first > last:
        raise ValueError("开始日期不能晚于结束日期")
    issues = list(errors)
    by_code: dict[str, dict[str, str]] = {}
    conflicts: set[str] = set()
    excluded_codes: set[str] = set()
    for index, raw in enumerate(rows, 1):
        try:
            if not isinstance(raw, Mapping):
                raise ValueError("运单数据格式无效")
            picker = raw.get("取件员")
            if not isinstance(picker, str) or not picker.strip() or "*" in picker:
                raise ValueError("取件员归属不明确")
            if picker.strip() not in PICKERS:
                excluded_codes.add(str(raw.get("运单编号") or "").strip())
                continue
            row = {}
            for key in COLUMNS:
                value = raw.get(key)
                if value is not None and (isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal))):
                    raise ValueError(f"{key}格式无效")
                row[key] = "" if value is None else str(value).strip()
            _normalize(row, first, last)
            code = row["运单编号"]
            previous = by_code.setdefault(code, row)
            if previous != row and code not in conflicts:
                conflicts.add(code)
                raise ValueError("同一运单编号对应的明细不一致")
        except ValueError as exc:
            issues.append(f"第 {index} 条运单：{exc}")

    if overlap := excluded_codes.intersection(by_code):
        conflicts.update(overlap)
        issues.append(f"{len(overlap)} 个运单编号同时归属其他取件员，请核对。")
    details = [row for code, row in by_code.items() if code not in conflicts]
    summary = None
    if details and not issues:
        try:
            summary = settlement_totals(details)
        except (ArithmeticError, ValueError):
            issues.append("计费数据超出可精确计算的范围，请核对原始运单。")
    return {
        "start": start, "end": end, "rows": details, "summary": summary, "errors": issues,
        "status": "incomplete" if issues else "ready" if details else "empty",
    }


def validate_statement(statement: dict) -> None:
    """Excel 和 PDF 共用同一份校验，防止下载不完整或与预览不符的账单。"""
    if statement.get("status") != "ready" or statement.get("errors") or not statement.get("rows"):
        raise ValueError("账单为空或未核对完整，无法导出。")
    rows = statement["rows"]
    checked = build_statement(rows, start=statement["start"], end=statement["end"])
    summary = checked["summary"]
    if not summary or checked["rows"] != rows or summary != statement.get("summary"):
        raise ValueError("账单明细与汇总不一致，请重新查询。")
