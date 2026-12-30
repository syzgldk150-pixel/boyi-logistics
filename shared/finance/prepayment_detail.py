"""Validate the money and date shown on a single original prepayment entry."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import re

from shared.finance.errors import FinanceValidationError
from shared.finance.money import to_decimal
from shared.finance.yunda_source import cash_delta


def amount(value):
    if not re.fullmatch(r"[+-]?(?:\d{1,18}|\d{1,3}(?:,\d{3}){1,5})(?:\.\d{1,8})?", str(value).strip()):
        raise ValueError("invalid amount")
    return to_decimal(value)


def movement(platform, row):
    """Signed change. Do not infer an amount or a sign from a label."""
    if platform == "yunda":
        try:
            return Decimal(cash_delta(row)) / 100
        except FinanceValidationError:
            raise ValueError("韵达资金流水收支方向或前后余额不符。") from None
    before, change, after = {
        "ronghui": ("BALANCE_PRE_CONFIRM_MONEY", "BALANCE_CUR_MONEY_TEXT", "BALANCE_BACK_CONFIRM_MONEY"),
        "best": ("balanceBefore", "money", "balanceAfter"),
    }[platform]
    delta = amount(row.get(change))
    if amount(row.get(before)) + delta != amount(row.get(after)):
        raise ValueError("预付款流水前后余额与变动金额不符。")
    return delta


def entry_key(platform, row, first, last, *, date_type="BALANCE_DATE"):
    """The source serial identifies a transaction. A waybill can have many transactions."""
    date_field, serial = {"ronghui": (date_type, "BALANCE_ORDER"), "yunda": ("trade_time", "serial_no"),
                          "best": ("calTime", "serialNumber")}[platform]
    stamp, number = row.get(date_field), row.get(serial)
    if (not isinstance(stamp, str)
            or not re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?)?", stamp)
            or not first <= datetime.fromisoformat(stamp).date().isoformat() <= last):
        raise ValueError("预付款流水日期超出查询范围。")
    if type(number) not in (int, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", str(number)):
        raise ValueError("预付款流水号缺失或无法核实。")
    return stamp, str(number)
