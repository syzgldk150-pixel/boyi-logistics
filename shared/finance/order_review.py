"""Dispatch and price review. Never infer an amount from a carrier record."""

from __future__ import annotations

import json
from decimal import Decimal

from shared.finance.books import denied, positive
from shared.finance.business import (
    CHANNELS,
    PLATFORMS,
    audit,
    confirmed_amount,
    fingerprint,
    no_pickup_allocations,
    owned,
    posted,
    require,
    selected,
    source_differences,
)
from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.errors import FinanceError
from shared.finance.models import optional_text, parse_date


def text(value, title, limit=255, *, required=False):
    result = optional_text(value, title, limit) or ""
    require(result or not required, f"请填写{title}。")
    return result


def party(c, value):
    if value in (None, ""):
        return None
    key = positive(value)
    c.execute("SELECT id FROM finance_parties WHERE id=%s AND is_active=1 FOR SHARE", (key,))
    require(fetchone(c), "请选择本账套有效的往来单位。")
    return key


def items_of(data):
    items = data.get("items")
    require(
        isinstance(items, list) and 1 <= len(items) <= 500 and all(isinstance(i, dict) for i in items),
        "请选择 1 至 500 票业务。",
    )
    require(len({positive(i.get("id")) for i in items}) == len(items), "所选运单重复。")
    return items


def reviewed_rows(repo, c, items, *, open_only=True, check_sources=True):
    """Lock a whole selection once. A stale price or binding invalidates the preview."""
    ids = tuple(sorted(positive(i.get("id")) for i in items))
    marks = ",".join(["%s"] * len(ids))
    c.execute(
        f"SELECT * FROM finance_business_orders WHERE book_id=%s AND id IN ({marks}) ORDER BY id FOR UPDATE",
        (c.book_id, *ids),
    )
    rows = {row["id"]: row for row in fetchall(c)}
    if len(rows) != len(ids):
        denied()
    if open_only:
        for month in sorted({str(row["open_date"])[:7] for row in rows.values()}):
            repo._lock_open_period(c, month)
    if check_sources:
        require(not source_differences(c, ids, lock=True), "有原始单据已变化，请先核对原单。")
    result = []
    for item in items:
        row = rows[positive(item["id"])]
        if row["revision"] != positive(item.get("revision")):
            raise FinanceError("STALE_ORDER", "所选运单已变化，请刷新后核对。")
        require(row["dispatch_status"] in ("pending", "confirmed"), "单据已排除或已合并。")
        require(not check_sources or not row["source_alert"], "原站寄件清单发生变化，请先核实。")
        result.append(row)
    return result


def pricing(row, item):
    mode = item.get("settlement_type", row.get("settlement_type") or "spot")
    require(mode in ("spot", "monthly"), "请明确现结或月结。")
    basis = item.get("price_basis", row.get("price_basis")) or None
    require(basis in (None, "contract", "estimate", "negotiation"), "定价依据无效。")
    quoted = row.get("quoted_price")
    if item.get("clear_quote") is True:
        require(item.get("quoted_price") in (None, ""), "清除暂定价时请勿填写新价格。")
        quoted = None
    if item.get("quoted_price") not in (None, ""):
        quoted = confirmed_amount(item["quoted_price"], "暂定运费")
    return mode, basis, quoted


def price_locked(c, oid):
    c.execute("SELECT id FROM finance_order_prices WHERE active_order=%s FOR UPDATE", (oid,))
    return bool(fetchone(c))


def has_workflow(c, row):
    return price_locked(c, row["id"]) or row["dispatch_status"] in ("excluded", "merged")


def confirm_dispatch(repo, c, data, actor, *, clerk=False):
    items = items_of(data)
    rows = reviewed_rows(repo, c, items)
    updates, snapshots = [], []
    missing = monthly = 0
    for row, item in zip(rows, items):
        mode, basis, quote = pricing(row, item)
        value = row["revenue"]
        require(row["dispatch_status"] == "pending", "所选记录已核对，请刷新后单独补充。")
        if item.get("revenue") not in (None, ""):
            if clerk:
                denied()
            require(mode == "spot", "月结开单请填暂定价，核定收入需另行复核。")
            value = confirmed_amount(item["revenue"], "客户运费")
            quote = quote if quote is not None else value
        service = parse_date(item["service_day"], "服务完成日") if item.get("service_day") else row["service_day"]
        missing += int(value is None and (mode != "monthly" or quote is None))
        monthly += int(mode == "monthly" and quote is not None)
        snapshots.append((row["id"], actor.actor_id, "dispatch", json_text(row)))
        updates.append((mode, basis, quote, value, service, row["id"]))
    c.executemany("INSERT INTO finance_order_changes(order_id,actor,action,snapshot) VALUES(%s,%s,%s,%s)", snapshots)
    c.executemany(
        "UPDATE finance_business_orders SET dispatch_status='confirmed',confirmed_at=CURRENT_TIMESTAMP(6),"
        "settlement_type=%s,price_basis=%s,quoted_price=%s,revenue=%s,service_day=%s,"
        "revision=revision+1 WHERE id=%s",
        updates,
    )
    return {"count": len(rows), "missing": missing, "monthly": monthly}


def check_unused(c, row):
    require(not posted(c, row["id"]), "已有入账凭证，请按单票差额更正。")
    require(not has_workflow(c, row), "单据已结算、排除或合并，无法直接调整归属。")
    no_pickup_allocations(c, row["id"])


def clear_cost(c, oid):
    c.execute(
        "UPDATE finance_order_charges SET selected_order=NULL WHERE selected_order=%s AND book_id=%s", (oid, c.book_id)
    )
    c.execute(
        "UPDATE finance_business_orders SET cost=NULL,charge_digest=NULL,cost_basis=NULL,cost_mode=NULL,"
        "cost_date=NULL,cost_party_id=NULL WHERE id=%s",
        (oid,),
    )


def match(c, data, actor):
    """Bind only an operator-selected platform row. Persist its identity for unlink/void."""
    own = owned(c, data.get("id"), c.book_id, positive(data.get("revision")))
    other = owned(c, data.get("other_id"), c.book_id, positive(data.get("other_revision")))
    require(own["origin"] not in PLATFORMS and other["origin"] in PLATFORMS, "请分别选择自有单和平台单。")
    require(other["dispatch_status"] in ("pending", "confirmed") and not other["issue"], "该平台单不可绑定。")
    require(own["dispatch_status"] in ("pending", "confirmed") and not own["issue"], "该自有单不可绑定。")
    require(own["open_date"] == other["open_date"] or data.get("confirm_date") is True, "两单日期不同，请先确认。")
    require(other["provider_account"] and other["downstream"], "平台账号或运单号缺失。")
    if other["channel"] == "yunda":
        from shared.finance.yunda_routes import require_ordinary
        require_ordinary(c, [f"yunda:{other['provider_account']}:{other['downstream']}"])
    require(not source_differences(c, [own["id"], other["id"]], lock=True), "原单已变化。")
    require("cost" not in posted(c, own["id"]), "已入账成本需先核实和更正。")
    check_unused(c, other)
    require(other["revenue"] is None and other["cost"] is None, "平台单已确认金额，请先退回相关项目。")
    c.execute(
        "SELECT id FROM finance_business_orders WHERE book_id=%s AND merged_into=%s FOR UPDATE", (c.book_id, own["id"])
    )
    require(not fetchone(c), "已有对应单据，请先解除原绑定。")
    c.execute("SELECT source_key FROM finance_business_links WHERE order_id=%s FOR UPDATE", (own["id"],))
    require(
        not any(x["source_key"].split(":")[0] in PLATFORMS for x in fetchall(c)),
        "该单已有手填渠道关联，请先核实并解除。",
    )
    for row in (own, other):
        audit(c, row, actor, "bind")
        clear_cost(c, row["id"])
    c.execute(
        "UPDATE finance_business_orders SET merged_into=%s,dispatch_status='merged',revision=revision+1 WHERE id=%s",
        (own["id"], other["id"]),
    )
    c.execute(
        "UPDATE finance_business_orders SET channel=%s,provider_account=%s,downstream=%s,"
        "carrier='',revision=revision+1 WHERE id=%s",
        (other["channel"], other["provider_account"], other["downstream"], own["id"]),
    )
    return {"id": own["id"], "platform_id": other["id"]}


def unbind(c, row, actor, *, required=True):
    c.execute(
        "SELECT * FROM finance_business_orders WHERE book_id=%s AND merged_into=%s "
        "AND dispatch_status='merged' FOR UPDATE",
        (c.book_id, row["id"]),
    )
    bound = fetchall(c)
    require(len(bound) <= 1, "存在多票平台单关联，请核查。")
    if bound:
        other = bound[0]
        audit(c, other, actor, "unbind")
        c.execute(
            "UPDATE finance_business_orders SET merged_into=NULL,dispatch_status='pending',confirmed_at=NULL,"
            "revision=revision+1 WHERE id=%s",
            (other["id"],),
        )
        return other["id"]
    if required:
        require(row["origin"] not in PLATFORMS and row["channel"] in PLATFORMS, "没有可解除的平台关联。")
        c.execute(
            "DELETE FROM finance_business_links WHERE order_id=%s AND source_key=%s",
            (row["id"], f"{row['channel']}:{row['provider_account']}:{row['downstream']}"),
        )
    return None


def confirm_charge_set(c, row, data):
    require(row["downstream"] and row["provider_account"], "缺少平台单号或平台账号。")
    charges = selected(c, row, lock=True)
    digest = fingerprint(charges)
    require(data.get("charge_digest") == digest, "费用已变化，请刷新后核对。")
    chosen_ids = data.get("selected", [])
    require(isinstance(chosen_ids, list), "请选择扣款流水。")
    ids = {positive(v) for v in chosen_ids}
    chosen = [v for v in charges if v["id"] in ids]
    require(
        len(chosen_ids) == len(ids) == len(chosen) and all(v["selected_order"] in (None, row["id"]) for v in chosen),
        "费用重复、已被使用或无法匹配。",
    )
    require(not any(v["xinxiang_posting_id"] for v in chosen), "新湘已使用的流水不能再记普通运输成本。")
    if chosen and row["channel"] == "ronghui" and row["provider_account"] == "ronghui_daxiang_s":
        refs = tuple(v["line_key"] for v in chosen)
        marks = ",".join(["%s"] * len(refs))
        c.execute(
            "SELECT id FROM finance_delivery_income WHERE included=1 AND balance_order IN (" + marks + ")"
            " AND book_id IS NOT NULL FOR UPDATE",
            refs,
        )
        require(not fetchone(c), "已归集为派件收入的流水不能再计入发货成本。")
    net = -sum((v["amount"] for v in chosen), Decimal(0))
    require(
        not (data.get("zero") and chosen) and net >= 0 and (chosen or data.get("zero") is True),
        "请勾选实际扣款或明确确认零成本。",
    )
    c.execute(
        "SELECT f.id FROM finance_order_charges f JOIN finance_voucher_sources s ON "
        "s.kind='platform' AND s.active_id=f.id AND s.book_id=f.book_id "
        "WHERE f.selected_order=%s AND f.book_id=%s FOR UPDATE",
        (row["id"], c.book_id),
    )
    require(all(v["id"] in ids for v in fetchall(c)), "不能移除已结算的流水，请先更正结算凭证。")
    c.execute(
        "UPDATE finance_order_charges SET selected_order=NULL WHERE book_id=%s AND selected_order=%s",
        (c.book_id, row["id"]),
    )
    if ids:
        c.execute(
            "UPDATE finance_order_charges SET selected_order=%s WHERE book_id=%s AND id IN ("
            + ",".join(["%s"] * len(ids))
            + ")",
            (row["id"], c.book_id, *ids),
        )
    return net, digest


def review_amounts(repo, c, row, data, actor):
    from shared.finance.order_posting import adjustment

    done = posted(c, row["id"])
    rev, cost, basis, digest = row["revenue"], row["cost"], row["cost_basis"], row["charge_digest"]
    mode = row["cost_mode"]
    reason = text(data.get("reason"), "更正依据")
    changes = []
    touch_income = data.get("revenue") not in (None, "")
    touch_cost = any(k in data for k in ("cost", "selected", "zero")) or data.get("accrual") is True
    require(touch_income or touch_cost, "请至少确认一项金额。")
    closed = repo._period_is_closed(c, str(row["open_date"])[:7])
    if closed:
        require(
            row["dispatch_status"] == "confirmed" and reason and data.get("posting_date"),
            "原月份已封账，请提供更正依据和开放期入账日期。",
        )
    if not closed:
        repo._lock_open_period(c, str(row["open_date"])[:7])
    revenue_date, cost_date = row["revenue_date"], row["cost_date"]
    if touch_income:
        require(not price_locked(c, row["id"]), "已结算的价格请从客户结算单更正。")
        rev = confirmed_amount(data["revenue"], "运费总金额")
        if row["settlement_type"] == "monthly":
            require(reason, "请填写服务完成及运价核定依据。")
        if "revenue" in done:
            require(reason, "收入已入账，请填写更正依据。")
            changes.append(adjustment(repo, c, row, "revenue", rev, data.get("posting_date"), reason, actor))
        elif data.get("posting_date"):
            revenue_date = parse_date(data["posting_date"], "收入入账日")
            repo._lock_open_period(c, str(revenue_date)[:7])
    if touch_cost:
        basis = text(data.get("basis"), "成本依据")
        require(row["channel"] != "pending", "请先确认走货渠道。")
        if row["channel"] in PLATFORMS:
            if data.get("accrual") is True:
                require("cost" not in done and not row["charge_digest"], "已入账或已核实扣款的成本不能重新预提。")
                require(
                    basis and row["provider_account"] and row["downstream"],
                    "核定前请核实账号、平台单号并填写成本依据。",
                )
                require(not data.get("selected") and not data.get("zero"), "核定成本和实际扣款请分开核对。")
                cost = confirmed_amount(data.get("cost"), "核定成本")
                digest, mode = None, "accrual"
            else:
                cost, digest = confirm_charge_set(c, row, data)
                mode = "actual"
        else:
            cost = confirmed_amount(data.get("cost"), "中转费")
            mode = "actual"
        require(cost != 0 or basis, "零成本必须注明依据。")
        if "cost" in done:
            changes.append(adjustment(repo, c, row, "cost", cost, data.get("posting_date"), reason or basis, actor))
        elif data.get("posting_date"):
            cost_date = parse_date(data["posting_date"], "成本入账日")
            repo._lock_open_period(c, str(cost_date)[:7])
    audit(c, {**row, "change_reason": reason}, actor, "confirm")
    c.execute(
        "UPDATE finance_business_orders SET revenue=%s,cost=%s,cost_basis=%s,charge_digest=%s,"
        "cost_mode=%s,revenue_date=%s,cost_date=%s,issue=%s,dispatch_status='confirmed',"
        "confirmed_at=COALESCE(confirmed_at,CURRENT_TIMESTAMP(6)),revision=revision+1 WHERE id=%s",
        (
            rev,
            cost,
            basis,
            digest,
            mode,
            revenue_date,
            cost_date,
            "" if touch_cost and row["issue"] == "费用明细发生变化" else row["issue"],
            row["id"],
        ),
    )
    return {"id": row["id"], "adjustments": [x for x in changes if x]}


def edit_row(c, row, data, actor, *, clerk=False):
    oid = row["id"]
    note = text(data.get("order_note", row["order_note"]), "备注", 500)
    audit(c, row, actor, "edit")
    if set(data) <= {"id", "revision", "order_note"}:
        c.execute("UPDATE finance_business_orders SET order_note=%s,revision=revision+1 WHERE id=%s", (note, oid))
        return {"id": oid}
    if clerk and row["dispatch_status"] != "pending":
        denied()
    if clerk:
        require(
            not set(data).intersection({"cost_party_id", "customer_party_id", "remember", "party_revision"}),
            "请由会计维护往来单位和定价偏好。",
        )
    mode, basis, quote = pricing(row, data)
    customer = text(data.get("customer", row["customer"]), "客户", 160)
    carrier = text(data.get("carrier", row["carrier"]), "专线承运商", 160)
    channel = data.get("channel", row["channel"])
    require(channel in CHANNELS, "请选择有效的走货渠道。")
    cid = party(c, data.get("customer_party_id", row["customer_party_id"]))
    pid = party(c, data.get("cost_party_id", row["cost_party_id"]))
    service = parse_date(data["service_day"], "服务完成日") if data.get("service_day") else row["service_day"]
    done = posted(c, oid)
    if (mode, basis, quote, customer, cid) != (
        row["settlement_type"],
        row["price_basis"],
        row["quoted_price"],
        row["customer"],
        row["customer_party_id"],
    ):
        require(not price_locked(c, oid) and "revenue" not in done, "已结算或入账的单据须在结算单核对差额。")
        require(row["revenue"] is None or mode == row["settlement_type"], "请先退回已核定的收入再改结算方式。")
    if data.get("remember") is True:
        require(cid, "请先选择结算客户。")
        c.execute(
            "UPDATE finance_parties SET order_terms=%s,order_price_basis=%s,revision=revision+1 "
            "WHERE id=%s AND revision=%s AND is_active=1",
            (mode, basis, cid, positive(data.get("party_revision"))),
        )
        require(c.rowcount == 1, "客户资料有变化，请刷新后再设置。")
    if (channel, carrier, pid) != (row["channel"], row["carrier"], row["cost_party_id"]):
        require("cost" not in done, "已有成本凭证，不能直接改承运方。")
        if channel != row["channel"]:
            require(
                channel in ("pending", "line") and row["channel"] not in PLATFORMS, "平台渠道请使用匹配或解除绑定。"
            )
            clear_cost(c, oid)
        elif row["carrier"] != carrier and channel == "line":
            clear_cost(c, oid)
    c.execute(
        "UPDATE finance_business_orders SET customer=%s,customer_party_id=%s,settlement_type=%s,"
        "quoted_price=%s,price_basis=%s,cost_party_id=%s,carrier=%s,order_note=%s,channel=%s,"
        "service_day=%s,revision=revision+1 WHERE id=%s",
        (customer, cid, mode, quote, basis, pid, carrier, note, channel, service, oid),
    )
    return {"id": oid}


def dispatch(repo, c, action, data, actor, *, allow_source_void=False):
    is_clerk = False
    if not actor.is_super_admin:
        c.execute(
            "SELECT role_code FROM finance_book_members WHERE book_id=%s AND user_id=%s FOR SHARE",
            (c.book_id, actor.actor_id),
        )
        role = (fetchone(c) or {}).get("role_code")
        is_clerk = role == "clerk"
        if role != "accountant" and not (is_clerk and action in ("dispatch", "edit", "bind", "remove")):
            denied()
    if action == "dispatch":
        return confirm_dispatch(repo, c, data, actor, clerk=is_clerk)
    if action == "accrue":
        items = items_of(data)
        rows = reviewed_rows(repo, c, items)
        for row, item in zip(rows, items):
            require(
                row["dispatch_status"] == "confirmed" and row["channel"] in PLATFORMS, "请选择已确认发货的平台运单。"
            )
            review_amounts(
                repo,
                c,
                row,
                {"accrual": True, "cost": item.get("cost"), "basis": item.get("basis") or data.get("basis")},
                actor,
            )
        return {"count": len(rows)}
    if action == "carrier":
        items = items_of(data)
        rows = reviewed_rows(repo, c, items)
        pid = party(c, data.get("party_id"))
        require(pid, "请选择成本往来单位。")
        keys = set()
        for row in rows:
            key = row["provider_account"] if row["channel"] in PLATFORMS else row["carrier"]
            require(
                key and row["channel"] != "pending" and "cost" not in posted(c, row["id"]),
                "请先核实未入账运单的账号或专线承运商。",
            )
            keys.add((row["channel"], key))
            audit(c, row, actor, "carrier")
            c.execute(
                "UPDATE finance_business_orders SET cost_party_id=%s, revision=revision+1 WHERE id=%s", (pid, row["id"])
            )
        if data.get("remember") is True:
            c.executemany(
                "INSERT INTO finance_carrier_parties(channel,carrier_key,party_id,actor) VALUES(%s,%s,%s,%s) "
                "ON DUPLICATE KEY UPDATE party_id=VALUES(party_id),actor=VALUES(actor)",
                [(channel, key, pid, actor.actor_id) for channel, key in keys],
            )
        return {"count": len(rows)}
    if action == "bind":
        reviewed_rows(repo, c, [data, {"id": data.get("other_id"), "revision": data.get("other_revision")}])
        return match(c, data, actor)
    row = reviewed_rows(
        repo,
        c,
        [data],
        open_only=action != "confirm",
        check_sources=action not in ("exclude", "remove", "acknowledge", "unbind"),
    )[0]
    oid = row["id"]
    if action == "confirm":
        return review_amounts(repo, c, row, data, actor)
    if action == "edit":
        return edit_row(c, row, data, actor, clerk=is_clerk)
    reason = text(data.get("reason"), "操作原因", required=True)
    if action == "acknowledge":
        from shared.finance.shipments import acknowledge

        return acknowledge(c, row, actor, reason)
    audit(c, {**row, "change_reason": reason}, actor, action)
    if action == "return":
        field = data.get("field")
        require(field in ("revenue", "cost", "dispatch"), "请选择退回项目。")
        done = posted(c, oid)
        if field in ("dispatch", "revenue"):
            require("revenue" not in done and not price_locked(c, oid), "收入已结算或入账，请按差额处理。")
            c.execute("UPDATE finance_business_orders SET revenue=NULL,revenue_date=NULL WHERE id=%s", (oid,))
        if field in ("dispatch", "cost"):
            require("cost" not in done, "成本已入账，请按差额处理。")
            clear_cost(c, oid)
        if field == "dispatch":
            c.execute(
                "UPDATE finance_business_orders SET dispatch_status='pending',confirmed_at=NULL WHERE id=%s", (oid,)
            )
        c.execute("UPDATE finance_business_orders SET revision=revision+1 WHERE id=%s", (oid,))
        return {"id": oid}
    if action == "unbind":
        require("cost" not in posted(c, oid), "已有成本凭证，请先更正。")
        other = unbind(c, row, actor)
        clear_cost(c, oid)
        c.execute(
            "UPDATE finance_business_orders SET channel='pending',downstream='',provider_account='',source_alert='',"
            "revision=revision+1 WHERE id=%s",
            (oid,),
        )
        return {"id": oid, "platform_id": other}
    require(action in ("remove", "exclude"), "未知操作。")
    check_unused(c, row)
    if action == "remove":
        require(row["dispatch_status"] == "pending" and row["origin"] == "paper", "仅能删除未确认的手写误录行。")
    other = unbind(c, row, actor, required=False)
    if data.get("void_original") is True:
        if not allow_source_void:
            denied()
        require(row["origin"] == "boyi", "只有关联后台博益原单才可同步作废。")
        original = json.loads(row["raw_json"])
        require(original.get("id") and not source_differences(c, [oid], lock=True), "后台原单已变化，请核对。")
        c.execute(
            "UPDATE boyi_waybills SET status='cancelled',updated_at=CURRENT_TIMESTAMP "
            "WHERE source='manual' AND id=%s AND waybill_no=%s AND status<>'cancelled'",
            (positive(original["id"]), row["own_no"]),
        )
        require(c.rowcount == 1, "原单状态已变化，未执行财务排除。")
    clear_cost(c, oid)
    c.execute(
        "UPDATE finance_business_orders SET dispatch_status='excluded',exclude_reason=%s,revision=revision+1 "
        "WHERE id=%s",
        (reason, oid),
    )
    return {"id": oid, "platform_id": other, "voided": data.get("void_original") is True}


def enrich(c, rows, *, clerk):
    """Attach live balances and source relations in bounded queries, never per row."""
    for start in range(0, len(rows), 500):
        lookup = {row["id"]: row for row in rows[start : start + 500]}
        keys = tuple(lookup)
        marks = ",".join(["%s"] * len(keys))
        c.execute(
            "SELECT id,merged_into,own_no,provider_account,channel,open_date,revision,raw_json FROM finance_business_orders "
            f"WHERE book_id=%s AND merged_into IN ({marks}) AND dispatch_status='merged'",
            (c.book_id, *keys),
        )
        for link in fetchall(c):
            raw = json.loads(link.pop("raw_json"))
            link["details"] = {
                k: raw[k]
                for k in (
                    "receiver_name",
                    "receiver_phone",
                    "destination_site",
                    "quantity_lines",
                    "parcels",
                    "_new_snapshot",
                )
                if k in raw
            }
            lookup[link["merged_into"]]["bound"] = link
        c.execute(
            "SELECT COALESCE(o.merged_into,o.id) oid,COUNT(*) total FROM finance_scan_pages p "
            "JOIN finance_business_orders o ON o.id=p.order_id WHERE o.book_id=%s "
            f"AND (o.id IN ({marks}) OR o.merged_into IN ({marks})) GROUP BY COALESCE(o.merged_into,o.id)",
            (c.book_id, *keys, *keys),
        )
        counts = {item["oid"]: item["total"] for item in fetchall(c)}
        for row in lookup.values():
            row["scan_count"] = counts.get(row["id"], 0)
            if clerk:
                row.update(cost_party_id=None, cost_mode=None, cost_date=None)
            else:
                row.update(
                    receipts=[],
                    paid=Decimal(0),
                    refunded=Decimal(0),
                    deltas=[],
                    entries=[],
                    settled=None,
                    statement_id=None,
                )
        if clerk:
            continue
        c.execute(
            "SELECT p.*,s.settlement_date,s.total AS statement_total,s.reason AS statement_reason "
            "FROM finance_order_prices p JOIN finance_order_statements s ON s.id=p.statement_id "
            f"WHERE p.active_order IN ({marks})",
            keys,
        )
        for line in fetchall(c):
            lookup[line["order_id"]].update(settled=line["settled"], statement_id=line["statement_id"], price=line)
        c.execute(
            "SELECT r.*,t.posting_date,t.direction FROM finance_order_receipts r JOIN finance_cash_registrations t "
            f"ON t.id=r.registration_id WHERE r.order_id IN ({marks}) ORDER BY r.id",
            keys,
        )
        for rec in fetchall(c):
            row = lookup[rec["order_id"]]
            row["receipts"].append(rec)
            row["refunded" if rec["original_receipt"] else "paid"] += rec["amount"]
        c.execute(
            "SELECT d.*,s.voucher_id,v.voucher_no FROM finance_order_adjustments d LEFT JOIN finance_voucher_sources s "
            "ON s.kind=CAST(CONCAT(d.kind,'_delta') AS BINARY) AND s.active_id=d.id AND s.book_id=d.book_id "
            f"LEFT JOIN finance_vouchers v ON v.id=s.voucher_id WHERE d.order_id IN ({marks}) AND d.superseded=0 "
            "ORDER BY d.id",
            keys,
        )
        for delta in fetchall(c):
            lookup[delta["order_id"]]["deltas"].append(delta)
        c.execute(
            "SELECT s.source_id,s.kind,s.amount,s.voucher_id,v.voucher_no,v.reviewed_at,l.party_id,l.account_code "
            "FROM finance_voucher_sources s JOIN finance_vouchers v ON v.id=s.voucher_id "
            "JOIN finance_voucher_lines l ON l.voucher_id=s.voucher_id AND l.line_no=s.line_no+(s.kind='cost') "
            f"WHERE s.book_id=%s AND s.kind IN ('revenue','cost') AND s.active_id IN ({marks})",
            (c.book_id, *keys),
        )
        for entry in fetchall(c):
            lookup[entry["source_id"]]["entries"].append(entry)
        c.execute(
            "SELECT o.id,m.party_id FROM finance_business_orders o JOIN finance_carrier_parties m ON "
            "o.channel=m.channel AND m.carrier_key=IF(o.channel='line',o.carrier,o.provider_account) "
            f"WHERE o.book_id=%s AND o.id IN ({marks})",
            (c.book_id, *keys),
        )
        for m in fetchall(c):
            lookup[m["id"]]["mapped_party_id"] = m["party_id"]
        for row in lookup.values():
            net = row["paid"] - row["refunded"]
            total = row["settled"]
            if total is None and row["settlement_type"] == "spot":
                total = row["revenue"]
            row.update(
                net_received=net,
                outstanding=max(total - net, Decimal(0)) if total is not None else None,
                refund_due=max(net - total, Decimal(0)) if total is not None else None,
            )
            if row["charges"]:
                row["platform_net"] = -sum(f["amount"] for f in row["charges"])
                if row["cost"] is not None:
                    row["cost_difference"] = row["platform_net"] - row["cost"]
                row["needs_charge_review"] = row["cost_mode"] == "accrual" or row["charge_digest"] != fingerprint(
                    row["charges"]
                )
