"""韵达逐票交易与新湘账单的核对。原站读取在事务外，结果和费用一次提交。"""

import json
import re
from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from shared.finance.business import require
from shared.finance.db import fetchall, fetchone, json_text, request_sha256
from shared.finance.errors import FinanceValidationError
from shared.finance.yunda_routes import chunks

SYNC_TIMEOUT = 15 * 60
_CONFLICT = "原有流水与韵达逐票明细不一致，请核对流水号、日期和金额。"
_MISSING = "未匹配实扣，韵达暂未返回这票的扣款或退款。"


def last_sync(c, statement_id):
    """Use the same book-scoped audit events as staging. Do not mutate the signed statement."""
    c.execute(
        "SELECT result_json,TIMESTAMPDIFF(SECOND,created_at,CURRENT_TIMESTAMP) AS elapsed FROM finance_events "
        "WHERE target_type='xinxiang' AND target_id=%s AND action IN ('xinxiang.stage','xinxiang.refresh',"
        "'xinxiang.synced') ORDER BY id DESC LIMIT 1", (str(statement_id),),
    )
    row = fetchone(c)
    sync = json.loads(row["result_json"]).get("sync") if row else None
    if sync and sync["status"] == "running" and row["elapsed"] >= SYNC_TIMEOUT:
        return {"status": "failed", "message": "本次拉取超时或服务已重启，请重新拉取实扣。"}
    return sync


def sync_summary(sync):
    return {k: v for k, v in sync.items() if k not in ("job", "issues", "checks")} if sync else None


def _check(lines):
    items = sorted((f["line_key"], str(f["business_date"]), format(f["amount"], ".4f"), f["label"]) for f in lines)
    return request_sha256("xinxiang.fees", "yunda", items)


def verify_ticket(sync, number, charges):
    if not sync:  # Statements imported before automatic matching still have their original evidence.
        return None
    if sync["status"] == "running":
        return "正在拉取韵达实扣，请稍候。"
    if sync["status"] == "failed":
        return sync["message"]
    if reason := sync["issues"].get(number):
        return reason
    if sync["checks"].get(number) != _check(charges):
        return "流水在匹配后发生变化，请重新拉取实扣。"
    return None


def _line(row):
    """Use the signed amount for this ticket. trade_amount is the group total, never a fallback."""
    serial, number = row["serial_no"], row["shipment_id"]
    timestamp, direction = row["trade_time"], row["trade_type_name"]
    parent, sub = row["project_parent_name"], row["project_sub_name"]
    amount = row["setlm_exp"]
    require(isinstance(serial, str) and re.fullmatch(r"[a-zA-Z0-9_-]+", serial)
            and len(serial) + 1 + len(number) <= 180, "交易流水号异常。")
    require(isinstance(timestamp, str) and re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", timestamp), "交易时间异常。")
    date = datetime.strptime(timestamp, "%Y-%m-%d %H:%M:%S").date()
    require(isinstance(parent, str) and parent.strip() and (sub is None or isinstance(sub, str)), "费用项目异常。")
    label = " / ".join(s.strip() for s in (parent, sub) if s and s.strip())
    require(len(label) <= 180 and type(amount) in (int, str) and re.fullmatch(r"-?\d{1,16}(?:\.\d{1,4})?", str(amount)),
            "交易金额或费用项目异常。")
    cost = Decimal(amount)
    require((direction == "扣款" and cost >= 0) or (direction == "退款" and cost <= 0), "交易方向与金额不符。")
    return {"serial": serial, "line_key": f"{serial}:{number}", "waybill": number, "amount": -cost,
            "business_date": date, "label": label, "trade_time": timestamp, "direction": direction}


def _existing(c, account, numbers, serials):
    """Also look up a previous manual import identified by the unsplit wallet serial."""
    previous = defaultdict(list)
    by_serial = {}
    for field, values in (("waybill", numbers), ("line_key", serials)):
        for part, marks in chunks(sorted(values)):
            c.execute(
                "SELECT id,book_id,waybill,line_key,amount,business_date,label,selected_order,inactive "
                "FROM finance_order_charges WHERE provider='yunda' AND account=%s "
                f"AND {field} IN ({marks}) ORDER BY id FOR UPDATE", (account, *part),
            )
            for item in fetchall(c):
                if field == "waybill":
                    previous[item["waybill"]].append(item)
                else:
                    by_serial[item["line_key"]] = item
    return previous, by_serial


def _match(c, number, incoming, old, by_serial):
    if any(f["book_id"] != c.book_id and not f["inactive"] for f in old):
        return [], "扣款账套不一致，请核对归属。"
    if any(f["selected_order"] and not f["inactive"] for f in old):
        return [], "流水已被普通开单选用，请核对该原单。"
    if not incoming:
        return [], _MISSING
    unused = {f["line_key"]: f for f in old if not f["inactive"]}
    additions = []
    for line in incoming:
        keys = (line["serial"], line["line_key"])
        matches = [by_serial[key] for key in keys if key in by_serial]
        if not matches:
            additions.append(line)
            continue
        if len(matches) != 1:
            return [], _CONFLICT
        existing = matches[0]
        if (existing["book_id"] != c.book_id or existing["waybill"] != number or existing["inactive"]
                or existing["amount"] != line["amount"] or existing["business_date"] != line["business_date"]
                or (existing["line_key"] == line["line_key"] and existing["label"] != line["label"])):
            return [], _CONFLICT
        unused.pop(existing["line_key"], None)
    return ([], _CONFLICT) if unused else (additions, None)


def reconcile(c, source, raw, blocked, batch):
    numbers = {r["运单编号"] for r in source["rows"]}
    account = source["account"]
    lines = defaultdict(list)
    keys, serials = set(), set()
    issues = dict(blocked)
    for row in raw:
        require(isinstance(row, dict) and row.get("shipment_id") in numbers, "交易明细超出结账单范围。")
        number, serial = row["shipment_id"], row.get("serial_no")
        require(isinstance(serial, str) and serial.strip(), "交易流水号缺失。")
        key = f"{serial}:{number}"
        require(key not in keys, "交易流水与运单号重复。")
        keys.add(key)
        try:
            item = _line(row)
        except (FinanceValidationError, ValueError, TypeError, KeyError, ArithmeticError):
            # The ticket is known. Exclude all its rows, even valid ones, without losing other tickets.
            issues[number] = "这票交易的日期、项目、金额或方向异常，请核对韵达明细。"
            continue
        serials.add(item["serial"])
        lines[number].append(item)
    existing, by_serial = _existing(c, account, numbers, keys | serials)
    checks, additions = {}, []
    for number in sorted(numbers - issues.keys()):
        old = existing[number]
        new, reason = _match(c, number, lines[number], old, by_serial)
        if reason:
            issues[number] = reason
        else:
            checks[number] = _check([f for f in old if not f["inactive"]] + new)
            additions.extend(new)
    require(len(issues) + len(checks) == len(numbers), "匹配的票数不一致。")
    for part, _ in chunks(additions):
        c.executemany(
            "INSERT INTO finance_order_charges(book_id,provider,account,waybill,line_key,label,business_date,"
            "amount,raw_json,batch) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            [(c.book_id, "yunda", account, f["waybill"], f["line_key"], f["label"], f["business_date"],
              f["amount"], json_text({"source": "trade_bill_es", **f}), batch) for f in part],
        )
        require(c.rowcount == len(part), "实扣流水写入条数不一致。")
    return {"status": "complete", "matched": len(checks), "transactions": len(raw), "added": len(additions),
            "issues": issues, "checks": checks}
