"""按司机结算协商的发货费用。分摊只归集业务单成本，付款才是制证来源。"""

import datetime as dt
import json
from decimal import Decimal

from shared.finance.books import positive
from shared.finance.business import require, source_differences
from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.models import (
    month_bounds,
    month_of,
    optional_text,
    parse_account_code,
    parse_amount,
    parse_date,
    parse_month,
)

# 一张凭证最多 200 行，一行贷方，其余为逐票借方。
MAX_LINES = 199


def _today():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()


def _text(value, label, size):
    result = optional_text(value, label, size)
    require(result, f"请填写{label}。")
    return result


def _money(value):
    amount = parse_amount(value, "费用金额")
    require(amount > 0 and amount == amount.quantize(Decimal("0.01")), "费用必须大于零，最多精确到分。")
    return amount


def _items(items):
    require(isinstance(items, list) and 0 < len(items) <= MAX_LINES, "请选择 1 至 199 条记录，超出时请拆单。")
    result = {}
    for item in items:
        require(isinstance(item, dict), "明细格式无效。")
        key = positive(item.get("id"))
        require(key not in result, "明细中存在重复记录。")
        result[key] = positive(item.get("revision"))
    return result


def _allocations(items, total):
    revisions = _items(items)
    amounts = {positive(x["id"]): _money(x.get("amount")) for x in items}
    require(sum(amounts.values()) == total, "逐票分摊金额合计必须等于协商总价。")
    return revisions, amounts


def _day(repo, c, value, label):
    day = parse_date(value, label)
    require(day <= _today(), f"{label}不能晚于今天。")
    start = repo._load_settings(c)["start_month"]
    require(not start or start <= month_of(day), f"{label}早于账套启用月。")
    repo._lock_open_period(c, month_of(day))
    return day


def _driver(c, driver_id):
    c.execute(
        "SELECT id,name FROM finance_delivery_drivers WHERE id=%s AND status='active'"
        " AND service_role IN ('pickup','both') FOR SHARE",
        (positive(driver_id),),
    )
    row = fetchone(c)
    require(row, "请选择已启用且可接货的司机。")
    return row


def _ticket(c, data):
    c.execute("SELECT * FROM finance_driver_pickups WHERE id=%s FOR UPDATE", (positive(data.get("id")),))
    row = fetchone(c)
    require(row and row["revision"] == positive(data.get("revision")), "费用单不存在或已变化，请刷新核实。")
    return row


def _budget(c, ids, *, extra=0):
    marks = ",".join(["%s"] * len(ids))
    c.execute(
        "SELECT COUNT(*) n FROM finance_driver_pickups p LEFT JOIN finance_driver_pickup_allocations a"
        f" ON a.pickup_id=p.id WHERE p.id IN ({marks})",
        tuple(ids),
    )
    require(fetchone(c)["n"] + extra <= MAX_LINES, "同一张结算单最多分摊 199 行，请先拆分结算。")


def _create(repo, c, data, actor):
    driver = _driver(c, data.get("driver_id"))
    day = _day(repo, c, data.get("business_date"), "业务日期")
    name = _text(data.get("fee_name"), "费用名称", 50)
    amount = _money(data.get("amount"))
    ref = _text(data.get("reference"), "趟次或业务编号", 100)
    note = optional_text(data.get("note"), "备注", 255) or ""
    c.execute(
        "SELECT id FROM finance_driver_pickups WHERE driver_id=%s AND active_reference=%s AND fee_name=%s FOR UPDATE",
        (driver["id"], ref, name),
    )
    require(not c.fetchone(), "同一司机此趟次已登记同名费用，请核对原记录。")
    c.execute(
        "INSERT INTO finance_driver_pickups(driver_id,business_date,fee_name,amount,reference,note,created_by)"
        " VALUES(%s,%s,%s,%s,%s,%s,%s)",
        (driver["id"], day, name, amount, ref, note, actor.actor_id),
    )
    return {"id": c.lastrowid, "status": "draft", "revision": 1}


def _allocate(repo, c, row, items, actor):
    require(
        row["status"] in ("confirmed", "settled", "paid") and not row["allocated_at"], "仅可分摊已确认、未分摊的费用。"
    )
    revisions, amounts = _allocations(items, row["amount"])
    if row["settlement_id"]:
        c.execute("SELECT id FROM finance_driver_pickups WHERE settlement_id=%s FOR UPDATE", (row["settlement_id"],))
        _budget(c, [r["id"] for r in fetchall(c)], extra=len(items) - 1)
    marks = ",".join(["%s"] * len(items))
    c.execute(
        "SELECT id,revision,open_date,issue FROM finance_business_orders"
        f" WHERE book_id=%s AND dispatch_status IN ('pending','confirmed') AND id IN ({marks}) ORDER BY id FOR UPDATE",
        (c.book_id, *revisions),
    )
    orders = fetchall(c)
    require({r["id"]: r["revision"] for r in orders} == revisions, "开单不在本账套或已变更，请重新选择。")
    require(not any(r["issue"] for r in orders), "开单还有待处理的问题，请先核对。")
    require(not source_differences(c, list(revisions), lock=True), "原始运单已变更，请先核实。")
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).replace(tzinfo=None)
    repo._lock_open_period(c, month_of(now))
    c.executemany(
        "INSERT INTO finance_driver_pickup_allocations(pickup_id,order_id,amount,created_by) VALUES(%s,%s,%s,%s)",
        [(row["id"], key, amount, actor.actor_id) for key, amount in amounts.items()],
    )
    c.execute("SELECT order_id,amount FROM finance_driver_pickup_allocations WHERE pickup_id=%s", (row["id"],))
    actual = fetchall(c)
    require(len(actual) == len(items) and {r["order_id"]: r["amount"] for r in actual} == amounts, "分摊写入核对失败。")
    c.execute("UPDATE finance_driver_pickups SET allocated_at=%s,revision=revision+1 WHERE id=%s", (now, row["id"]))
    return {"id": row["id"], "count": len(items), "revision": row["revision"] + 1}


def _settle(repo, c, data, actor):
    day = _day(repo, c, data.get("settlement_date"), "结算日期")
    revisions = _items(data.get("items"))
    marks = ",".join(["%s"] * len(revisions))
    c.execute(
        f"SELECT * FROM finance_driver_pickups WHERE id IN ({marks}) AND status='confirmed' ORDER BY id FOR UPDATE",
        tuple(revisions),
    )
    rows = fetchall(c)
    require({r["id"]: r["revision"] for r in rows} == revisions, "费用单已结算、未确认或已变更，请重新核对。")
    require(all(r["business_date"] <= day for r in rows), "结算日期不能早于业务日期。")
    require(len({month_of(r["business_date"]) for r in rows}) == 1, "请按业务月份分别结算。")
    require(len({r["driver_id"] for r in rows}) == 1, "每次只能结算同一位司机的费用。")
    driver = _driver(c, rows[0]["driver_id"])
    _budget(c, revisions)
    total = sum(r["amount"] for r in rows)
    require(total == _money(data.get("amount")), "结算总额与所选明细不符。")
    c.execute(
        "INSERT INTO finance_driver_pickup_settlements(driver_id,driver_name,settlement_date,payable_total,created_by)"
        " VALUES(%s,%s,%s,%s,%s)",
        (driver["id"], driver["name"], day, total, actor.actor_id),
    )
    key = c.lastrowid
    c.execute(
        "UPDATE finance_driver_pickups SET settlement_id=%s,status='settled',revision=revision+1"
        f" WHERE id IN ({marks}) AND status='confirmed'",
        (key, *revisions),
    )
    require(c.rowcount == len(rows), "结算行数核对失败。")
    return {"id": key, "count": len(rows), "revision": 1, "payable_total": format(total, "f")}


def _pay(repo, c, data, actor):
    from shared.finance.driver_finance import reserve_payment

    key = positive(data.get("id"))
    c.execute("SELECT * FROM finance_driver_pickup_settlements WHERE id=%s FOR UPDATE", (key,))
    bill = fetchone(c)
    require(
        bill and bill["status"] == "settled" and bill["revision"] == positive(data.get("revision")),
        "结算单不存在、已付款或已变更。",
    )
    day = _day(repo, c, data.get("payment_date"), "实际付款日")
    require(day >= bill["settlement_date"], "付款日期不能早于结算日期。")
    account = parse_account_code(data.get("account_code"))
    ref = _text(data.get("reference"), "付款流水号", 128)
    attachment = optional_text(data.get("attachment"), "附件引用", 255) or ""
    amount = _money(data.get("amount"))
    c.execute("SELECT amount,status FROM finance_driver_pickups WHERE settlement_id=%s FOR UPDATE", (key,))
    lines = fetchall(c)
    require(
        lines
        and all(x["status"] == "settled" for x in lines)
        and sum(x["amount"] for x in lines) == bill["payable_total"] == amount,
        "请按结算单核对金额并一次付清。",
    )
    reserve_payment(c, account, ref, "pickup", key)
    c.execute(
        "INSERT INTO finance_driver_pickup_payments(settlement_id,payment_date,account_code,amount,reference,attachment,created_by)"
        " VALUES(%s,%s,%s,%s,%s,%s,%s)",
        (key, day, account, amount, ref, attachment, actor.actor_id),
    )
    payment_id = c.lastrowid
    c.execute("UPDATE finance_driver_pickup_settlements SET status='paid',revision=revision+1 WHERE id=%s", (key,))
    c.execute("UPDATE finance_driver_pickups SET status='paid',revision=revision+1 WHERE settlement_id=%s", (key,))
    require(c.rowcount == len(lines), "付款行数核对失败。")
    return {"id": key, "payment_id": payment_id, "revision": bill["revision"] + 1, "status": "paid"}


def driver_pickup_rows(c, driver_id, start, end):
    """司机对账只读投影。使用服务端会话绑定的司机 ID，不返回公司和资金信息。"""
    c.execute(
        "SELECT p.id,p.business_date,p.fee_name,p.amount,p.status,p.settlement_id,m.payment_date,o.own_no"
        " FROM finance_driver_pickups p"
        " LEFT JOIN finance_driver_pickup_payments m ON m.book_id=p.book_id AND m.settlement_id=p.settlement_id"
        " LEFT JOIN finance_driver_pickup_allocations a ON a.book_id=p.book_id AND a.pickup_id=p.id"
        " LEFT JOIN finance_business_orders o ON o.book_id=p.book_id AND o.id=a.order_id"
        " WHERE p.driver_id=%s AND p.status IN ('confirmed','settled','paid') AND p.business_date BETWEEN %s AND %s"
        " ORDER BY p.business_date,p.id,a.id",
        (positive(driver_id), start, end),
    )
    result = {}
    for row in fetchall(c):
        number = row.pop("own_no")
        saved = result.setdefault(row["id"], dict(row, waybill_nos=[]))
        if number:
            saved["waybill_nos"].append(number)
    return list(result.values())


def _read_month(c, month):
    bounds = month_bounds(parse_month(month))
    c.execute(
        "SELECT id,name,driver_type FROM finance_delivery_drivers"
        " WHERE status='active' AND service_role IN ('pickup','both') ORDER BY name"
    )
    drivers = fetchall(c)
    c.execute(
        "SELECT p.id,p.driver_id,p.business_date,p.reference,p.fee_name,p.amount,p.note,p.status,p.revision,"
        " p.allocated_at,p.settlement_id,COALESCE(s.driver_name,d.name) driver_name,"
        " s.settlement_date,s.payable_total,s.revision settlement_revision,m.payment_date,m.account_code,"
        " m.reference payment_reference,m.attachment,a.order_id,a.amount allocated_amount,o.own_no,o.open_date"
        " FROM finance_driver_pickups p JOIN finance_delivery_drivers d ON d.id=p.driver_id"
        " LEFT JOIN finance_driver_pickup_settlements s ON s.id=p.settlement_id"
        " LEFT JOIN finance_driver_pickup_payments m ON m.settlement_id=s.id"
        " LEFT JOIN finance_driver_pickup_allocations a ON a.pickup_id=p.id"
        " LEFT JOIN finance_business_orders o ON o.id=a.order_id AND o.book_id=p.book_id"
        " WHERE p.business_date BETWEEN %s AND %s ORDER BY p.business_date DESC,p.id DESC,a.id",
        bounds,
    )
    rows = {}
    for item in fetchall(c):
        allocation = {k: item.pop(k) for k in ("order_id", "allocated_amount", "own_no", "open_date")}
        row = rows.setdefault(item["id"], dict(item, allocations=[]))
        if allocation["order_id"]:
            row["allocations"].append(allocation)
    for row in rows.values():
        if row["allocated_at"]:
            require(
                sum(a["allocated_amount"] for a in row["allocations"]) == row["amount"], "费用单分摊不平，请联系会计。"
            )
    return json.loads(json_text({"drivers": drivers, "rows": list(rows.values())}))


class DriverPickupsMixin:
    def driver_pickups(self, month):
        return self._read(lambda c: _read_month(c, month))

    def pickup_orders(self, number):
        number = _text(number, "自有或下游单号", 128)

        def read(c):
            c.execute(
                "SELECT id,open_date,own_no,downstream,customer,revision FROM finance_business_orders"
                " WHERE book_id=%s AND dispatch_status IN ('pending','confirmed') AND (own_no=%s OR downstream=%s) ORDER BY open_date DESC,id",
                (c.book_id, number, number),
            )
            return json.loads(json_text(fetchall(c)))

        return self._read(read)

    def change_pickup(self, action, data, *, actor, request_id):
        require(action in ("create", "confirm", "void", "allocate", "settle", "pay"), "未知的发货费用操作。")

        def work(c):
            if action == "create":
                return _create(self, c, data, actor)
            if action == "settle":
                return _settle(self, c, data, actor)
            if action == "pay":
                return _pay(self, c, data, actor)
            row = _ticket(c, data)
            if action == "allocate":
                return _allocate(self, c, row, data.get("items"), actor)
            require(
                row["status"] == "draft"
                or (action == "void" and row["status"] == "confirmed" and not row["allocated_at"]),
                "已分摊或已结算的费用不可直接改动。",
            )
            self._lock_open_period(c, month_of(row["business_date"]))
            if action == "confirm":
                _driver(c, row["driver_id"])
            status = "confirmed" if action == "confirm" else "void"
            c.execute(
                "UPDATE finance_driver_pickups SET status=%s,revision=revision+1 WHERE id=%s", (status, row["id"])
            )
            return {"id": row["id"], "revision": row["revision"] + 1, "status": status}

        return self._write(
            request_id=request_id,
            action="pickup." + action,
            target_type="driver_pickup",
            target_id=data.get("id", ""),
            payload=data,
            actor=actor,
            work=work,
        )
