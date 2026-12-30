"""韵达分部对账。校验同一个月的原站页和一级逐票金额，所有内部金额均为整数分。"""

import datetime as dt
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from shared.finance.db import json_text, request_sha256
from shared.finance.errors import FinanceValidationError
from shared.finance.models import month_bounds, parse_month
from shared.finance.platform_bills import valid_yunda_number

REPORTS = {
    "primary_waybill": "一级运单交易", "primary_cash": "一级资金流水",
    "secondary_cash": "二级资金流水", "branches": "分部账户",
    "secondary_waybill": "二级单号交易明细", "secondary_bill": "二级对账单", "customer": "客服奖罚",
    "dispatch": "派件运单费用表", "send": "寄件运单费用表",
}
BILL_ACTION = "branch_statement"
BATCH = 50


def check(ok, reason):
    if not ok:
        raise FinanceValidationError(reason, code="YUNDA_SOURCE_INVALID")


def cents(value):
    if isinstance(value, bool) or value is None or not re.fullmatch(r"-?\d+(?:\.\d+)?", str(value)):
        raise FinanceValidationError("原站金额缺失或格式异常，请核对来源。")
    try:
        amount = Decimal(str(value))
        check(amount.is_finite() and abs(amount) < 10**12 and amount == amount.quantize(Decimal("0.01")),
              "金额超过范围或精度超过分，请核实原始明细。")
        return int(amount * 100)
    except InvalidOperation:
        raise FinanceValidationError("原站金额格式异常，请核对来源。") from None


def text(row, key):
    value = row.get(key)
    return str(value).strip() if type(value) in (str, int) else ""


def required(row, key, label):
    value = text(row, key)
    check(value and len(value) <= 160, f"{label}缺失或过长，请核对来源。")
    return value


def waybill(row):
    value = text(row, "shipment_id")
    check(not value or valid_yunda_number(value), "运单号格式异常，请核实源表。")
    return value


def trade_time(row, month, field="trade_time"):
    value = required(row, field, "交易时间")
    try:
        parsed = dt.datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        raise FinanceValidationError("交易时间格式异常，请重新核对。") from None
    check(parsed.strftime("%Y-%m") == month, "资金交易时间超出账期，请重新核对。")
    return value


def period_dates(month):
    return tuple(str(x) for x in month_bounds(parse_month(month)))


def page_rows(kind, pages, *, size=None):
    """Validate page order and totals, including an explicit successful zero-result response."""
    label = REPORTS[kind]
    total = None
    result = []
    seen = set()
    for number, page in enumerate(pages, 1):
        check(isinstance(page, dict) and page.get("kind") == kind and not page.get("loading"),
              f"{label}读取未完成或来源不符。")
        if number == 1:
            total = page.get("total")
            if size is None:
                size = page.get("page_size")
            check(type(total) is int and 0 <= total <= 200000 and type(size) is int and 0 < size <= 2000,
                  f"{label}未返回有效总数或分页大小。")
        rows = page.get("rows")
        check(page.get("page") == number and page.get("page_size") == size and total == page.get("total")
              and isinstance(rows, list) and (number == 1 or len(result) < total)
              and len(rows) == min(size, total - len(result)) and all(isinstance(r, dict) for r in rows),
              f"{label}第 {number} 页缺行、错页或总条数变化，请重新取数。")
        fingerprint = request_sha256(kind, "page", rows)
        check(fingerprint not in seen, f"{label}第 {number} 页与前页重复，请重新取数。")
        seen.add(fingerprint)
        result.extend(rows)
    check(total is not None and len(result) == total, f"{label}缺页，不能出具账单。")
    return result


def validate_primary(month, rows):
    groups = defaultdict(list)
    accounts, seen = set(), set()
    for r in rows:
        serial = required(r, "serial_no", "一级交易流水")
        bill = waybill(r)
        when = trade_time(r, month)
        project = required(r, "project_parent_name", "一级费用项目")
        accounts.add((required(r, "branch_code", "一级网点编码"), required(r, "branch_name", "一级网点名称")))
        amount = cents(r.get("setlm_exp"))
        key = (serial, bill, project, text(r, "project_sub_name"), text(r, "project_id"), when,
               required(r, "trade_type_name", "交易方向"), amount, text(r, "prpmt_serial_no"))
        check(key not in seen, "一级逐票明细存在无法区分的重复行，请复核流水和分页。")
        seen.add(key)
        groups[serial].append(r)
    check(len(accounts) <= 1, "一级运单交易混入多个资金账户。")
    for lines in groups.values():
        totals = {cents(r.get("trade_amount")) for r in lines}
        check(totals == {sum(cents(r["setlm_exp"]) for r in lines)},
              "同一流水逐票金额之和与交易金额不符，请核对漏页和重复行。")
    return accounts, groups


def stable_key(kind, **fields):
    return request_sha256("yunda.branch", kind, fields)


def ordered(rows):
    return sorted(rows, key=lambda x: (x.get("time", ""), x.get("number", ""), x.get("key", ""), json_text(x)))


def cash_delta(row):
    # The site leaves the opposite side as an empty string. A missing column is a source error.
    check("income" in row and "expend" in row and not (row["income"] == row["expend"] == ""),
          "资金流水的收入或支出列异常。")
    income, expense = (0 if row[k] == "" else cents(row[k]) for k in ("income", "expend"))
    check(income >= 0 and expense >= 0 and not (income and expense), "同笔收支方向异常，请核对原账。")
    delta = income - expense
    if text(row, "trade_type") and delta:
        check(text(row, "trade_type") == ("1" if delta > 0 else "0"), "资金流水交易类型与收支方向不一致。")
    check(cents(row.get("old_amount")) + delta == cents(row.get("new_amount")),
          "资金流水期初余额加收入减支出与期末余额不符。")
    return delta


def cash_index(month, rows):
    result = {}
    for row in rows:
        trade_time(row, month)
        serial = required(row, "serial_no", "资金交易流水号")
        check(serial not in result, "资金交易流水号重复，请重新核对分页。")
        required(row, "branch_code", "开户网点编码")
        required(row, "branch_name", "开户网点")
        required(row, "project_name", "资金费用项目")
        cash_delta(row)
        result[serial] = row
    return result


def fund_scope(month, sources):
    accounts, groups = validate_primary(month, sources["primary_waybill"])
    primary = cash_index(month, sources["primary_cash"])
    secondary = cash_index(month, sources["secondary_cash"])
    accounts.update((text(r, "branch_code"), text(r, "branch_name")) for r in primary.values())
    if not accounts:
        # A month without transactions must still identify the local parent unambiguously.
        child_codes = {text(r, "branch_code") for r in sources["branches"]}
        accounts = {(text(r, "super_branch_code"), text(r, "super_branch_name")) for r in sources["branches"]
                    if text(r, "super_branch_code") in child_codes}
    check(len(accounts) == 1, "未能核实唯一的本地一级资金账户。")
    parent, parent_name = next(iter(accounts))
    check(parent and parent_name, "一级资金账户编码或名称缺失。")
    branches = {}
    for row in sources["branches"]:
        if (text(row, "super_branch_code"), text(row, "super_branch_name")) != (parent, parent_name):
            continue
        if text(row, "branch_status") != "正常" or text(row, "account_status") != "正常":
            continue
        code = required(row, "branch_code", "分部编码")
        name = required(row, "branch_name", "分部名称")
        check(code != parent and code not in branches, "同编码对应多个二级账户，请核实归属。")
        branches[code] = name
    check(branches, "未找到本地有效二级预付款账户。")
    for row in secondary.values():
        check(branches.get(text(row, "branch_code")) == text(row, "branch_name"),
              "二级资金流水与本地有效分部的全名或编码不符。")
    return parent, parent_name, dict(sorted(branches.items())), groups, primary, secondary


def verify_funding(groups, primary):
    check(groups.keys() == primary.keys(), "一级逐票交易与资金流水号未能完整对应，请检查查询范围。")
    for serial, group in groups.items():
        cash = primary[serial]
        check(all(text(r, "trade_time") == text(cash, "trade_time")
                  and text(r, "project_parent_name") == text(cash, "project_name")
                  and text(r, "project_sub_name") == text(cash, "sub_project_name") for r in group),
              "一级逐票明细的交易时间或费用项目与资金流水不符。")
        check(-sum(cents(r["setlm_exp"]) for r in group) == cash_delta(cash),
              "一级实收实扣与逐票明细合计不符。")


def remark_refs(row):
    labels = {"单号", "运单号", "运单编号", "快运单号", "运单", "货号", "工单号", "仲裁单号"}
    refs = row.get("remark_ids", [])
    check(isinstance(refs, list) and all(isinstance(r, dict) for r in refs), "交易备注标识格式异常。")
    return tuple(sorted((text(t, "label"), t["value"]) for t in refs
                        if text(t, "label") in labels and valid_yunda_number(t.get("value"))))


def explicit_numbers(row):
    numbers = {v for k, v in remark_refs(row) if k in ("运单号", "运单编号", "快运单号", "运单")}
    if number := waybill(row):
        numbers.add(number)
    return numbers


def explicit_number(row):
    numbers = explicit_numbers(row)
    return next(iter(numbers)) if len(numbers) == 1 else ""


def customer_key(row, *, customer=False):
    if customer:
        return (text(row, "trade_date")[:10], waybill(row), text(row, "fee_parent_name"),
                text(row, "fee_sub_name"), cents(row.get("expense_amount")) - cents(row.get("income_amount")),
                remark_refs(row))
    return (text(row, "trade_time")[:10], waybill(row), text(row, "project_parent_name"),
            text(row, "project_sub_name"), cents(row.get("setlm_exp")), remark_refs(row))


def customer_evidence(month, rows):
    index = defaultdict(list)
    for r in rows:
        key = customer_key(r, customer=True)
        check(key[0].startswith(month + "-") and key[2], "客服奖罚交易日期或项目不完整。")
        index[key].append(r)
    return index


def secondary_delta(row):
    check("shou_ru" in row and "zhi_chu" in row and (row["shou_ru"] == "") != (row["zhi_chu"] == ""),
          "二级逐票收支方向缺失或冲突。")
    income = row["shou_ru"] != ""
    value = cents(row["shou_ru"] if income else row["zhi_chu"])
    check(value >= 0, "二级逐票收支列出现负数，请核对原始方向。")
    return value if income else -value


def secondary_mismatches(month, details, cash):
    """Some Yunda pages split a second between requests. Amounts alone cannot repair an overlapping page."""
    actual, observed = defaultdict(int), defaultdict(int)
    for r in details:
        check(text(r, "fee_belong") == "分部" and text(r, "branch_code_lb") == "21",
              "二级单号交易明细混入其他层级。")
        delta = secondary_delta(r)
        key = (trade_time(r, month), required(r, "branch_code", "分部编码"), required(r, "branch_name", "分部全名"),
               required(r, "project_parent_name", "费用项目"), text(r, "project_sub_name"), delta > 0)
        observed[key] += delta
    for r in cash:
        delta = cash_delta(r)
        key = (trade_time(r, month), text(r, "branch_code"), text(r, "branch_name"),
               text(r, "project_name"), text(r, "sub_project_name"), delta > 0)
        actual[key] += delta
    return {k[0][:10] for k in actual.keys() | observed.keys() if actual.get(k) != observed.get(k)}


def verify_secondary(month, sources):
    details = sources["secondary_waybill"]
    if details:
        check(not secondary_mismatches(month, details, sources["secondary_cash"]),
              "二级单号交易明细与分部实账按时间、分部、项目或方向核对不一致。")


def repair_secondary(month, sources, read_day):
    """Re-read disputed days, not isolated duplicate rows. Genuine identical charges can coexist."""
    details = sources["secondary_waybill"]
    if not details:
        return []
    days = sorted(secondary_mismatches(month, details, sources["secondary_cash"]))
    if not days:
        return []
    repaired = [r for r in details if r["trade_time"][:10] not in days]
    for day in days:
        batch = read_day(day)
        check(all(text(r, "trade_time")[:10] == day for r in batch), "重新核对的二级明细超出指定日期。")
        repaired.extend(batch)
    check(len(details) == len(repaired), "原站重新查询后明细条数变化，请重新读取整月。")
    check(not secondary_mismatches(month, repaired, sources["secondary_cash"]),
          "重新核对后仍有二级实账未对平，请核查原站明细。")
    sources["secondary_waybill"] = repaired
    return days
