"""Customer statements, negotiated prices and links to actual cashier records."""

from __future__ import annotations

import json
from decimal import Decimal

from shared.finance.books import denied, positive
from shared.finance.business import audit, confirmed_amount, require
from shared.finance.cash.journal import parse_journal
from shared.finance.db import fetchall, fetchone, json_text, request_sha256
from shared.finance.models import month_bounds, parse_date, parse_month
from shared.finance.order_posting import adjustment
from shared.finance.order_review import items_of, party, reviewed_rows, text

CENT = Decimal("0.01")


def cents(value, title):
    amount = confirmed_amount(value, title)
    require(amount == amount.quantize(CENT), f"{title}请精确到分。")
    return amount.quantize(CENT)


def split_discount(lines, discount):
    """Largest remainder in integer cents. Ties use immutable business IDs."""
    pool = {x["id"]: int(x["agreed"] * 100) for x in lines if x["included"]}
    base = sum(pool.values())
    budget = int(discount * 100)
    require(not budget or base > 0, "请勾选有运费的参与单据。")
    require(0 <= budget <= base, "整批优惠不能超过参与分摊的运费。")
    portions = {oid: divmod(v * budget, base) for oid, v in pool.items()} if base else {}
    extra = budget - sum(q for q, _ in portions.values())
    rounded = set(sorted(portions, key=lambda i: (-portions[i][1], i))[:extra])
    for line in lines:
        oid = line["id"]
        share = (portions.get(oid, (0, 0))[0] + int(oid in rounded)) * CENT
        line.update(discount=share, settled=line["agreed"] - share)
        require(line["settled"] >= 0, "优惠后存在负运费。")
    require(sum(x["discount"] for x in lines) == discount, "分摊后合计有误。")


def _preview(repo, c, data):
    items = items_of(data)
    rows = reviewed_rows(repo, c, items, open_only=False)
    months = {str(r["open_date"])[:7] for r in rows}
    require(len(months) == 1, "请按同一业务月份结算。")
    cid = party(c, data.get("party_id"))
    require(cid, "请选择结算客户。")
    date = parse_date(data.get("settlement_date"), "实际对账日期")
    posting = parse_date(data.get("posting_date") or date, "拟入账日期")
    reason = text(data.get("reason"), "议价或更正依据")
    ids = tuple(r["id"] for r in rows)
    marks = ",".join(["%s"] * len(ids))
    c.execute(f"SELECT * FROM finance_order_prices WHERE active_order IN ({marks}) FOR UPDATE", ids)
    previous = {x["order_id"]: x for x in fetchall(c)}
    c.execute(
        "SELECT s.source_id,l.party_id FROM finance_voucher_sources s JOIN finance_voucher_lines l "
        "ON s.voucher_id=l.voucher_id AND s.line_no=l.line_no "
        f"WHERE s.book_id=%s AND s.kind='revenue' AND s.active_id IN ({marks})",
        (c.book_id, *ids),
    )
    parties = {x["source_id"]: x["party_id"] for x in fetchall(c)}
    prices = []
    for row, item in zip(rows, items):
        key = row["id"]
        require(row["dispatch_status"] == "confirmed", "请先核实发货。")
        require(
            row["customer_party_id"] in (None, cid) and parties.get(key) in (None, cid),
            "所选运单的结算客户或应收往来单位不一致。",
        )
        old = previous.get(key)
        require(
            (old and item.get("statement_id") == old["statement_id"] and data.get("revise") is True and reason)
            or (not old and not item.get("statement_id")),
            "已结算或账单已变，请在原账单核对后填写更正依据。",
        )
        raw_price = row["quoted_price"] if row["quoted_price"] is not None else row["revenue"]
        original = cents(raw_price, "暂定运费或核定运费")
        current = (
            old["settled"]
            if old
            else (row["revenue"] if row["settlement_type"] == "spot" and row["revenue"] is not None else original)
        )
        agreed = cents(item["agreed"] if item.get("agreed") not in (None, "") else current, "单票议定价")
        special = bool(
            (old and old["special"])
            or row["price_agreed"]
            or row["price_basis"] == "negotiation"
            or agreed != original
            or item.get("special") is True
        )
        included = item.get("included", not special)
        require(type(included) is bool, "请明确是否参与优惠。")
        prices.append(
            {
                "id": key,
                "revision": row["revision"],
                "own_no": row["own_no"],
                "original": original,
                "agreed": agreed,
                "special": special,
                "included": included,
            }
        )
    price_total = sum(x["agreed"] for x in prices)
    if data.get("final_total") not in (None, ""):
        require(data.get("discount") in (None, ""), "请只填最终合计或整批优惠中的一项。")
        discount = price_total - cents(data["final_total"], "最终合计")
        require(discount >= 0, "最终合计高于运费，请先调整单票价格。")
    else:
        discount = cents(data.get("discount", "0"), "整批优惠")
    split_discount(prices, discount)
    total = sum(x["settled"] for x in prices)
    require(
        total == price_total - discount and total < Decimal("1e18") and price_total < Decimal("1e18"),
        "请检查本次结算的合计。",
    )
    result = dict(
        party_id=cid,
        month=next(iter(months)),
        settlement_date=date,
        posting_date=posting,
        reason=reason,
        price_total=price_total,
        discount=discount,
        total=total,
        lines=prices,
    )
    result["digest"] = request_sha256("settlement", str(c.book_id), result)
    return result, rows


def _balances(c, ids):
    marks = ",".join(["%s"] * len(ids))
    c.execute(
        "SELECT p.order_id,p.settled,p.statement_id,b.party_id,o.own_no,"
        "COALESCE((SELECT SUM(IF(r.original_receipt IS NULL,r.amount,-r.amount)) "
        "FROM finance_order_receipts r WHERE r.order_id=p.order_id),0) AS net "
        "FROM finance_order_prices p JOIN finance_order_statements b ON b.id=p.statement_id "
        "JOIN finance_business_orders o ON o.id=p.order_id AND o.book_id=p.book_id "
        f"WHERE p.active_order IN ({marks})",
        tuple(ids),
    )
    return {x["order_id"]: x for x in fetchall(c)}


def validate_receipt_accounts(c, accounts):
    """Preserve the agreed receivable even when cash is collected before posting revenue."""
    marks = ",".join(["%s"] * len(accounts))
    c.execute(
        "SELECT r.order_id,JSON_UNQUOTE(JSON_EXTRACT(t.payload,'$.counter')) AS account_code "
        "FROM finance_order_receipts r JOIN finance_cash_registrations t "
        "ON t.id=r.registration_id AND t.book_id=r.book_id "
        f"WHERE r.order_id IN ({marks})",
        tuple(accounts),
    )
    require(
        all(row["account_code"] == accounts[row["order_id"]] for row in fetchall(c)),
        "已有收退款分配，请使用同一应收科目。",
    )


def _register(repo, c, payload, actor, rows, direction, cid):
    from shared.finance.imports import register_cash

    key = payload.get("registration_id")
    if key:
        c.execute("SELECT * FROM finance_cash_registrations WHERE id=%s FOR UPDATE", (positive(key),))
        reg = fetchone(c)
        require(
            reg and not reg["returned"] and reg["revision"] == payload.get("registration_revision"),
            "出纳登记不存在、已退回或已变更。",
        )
        saved = json.loads(reg["payload"])
        counter, entry = saved["counter"], saved["entry"]
        key = reg["id"]
        require(
            not entry.get("waybill_no") or len(rows) == 1 and entry["waybill_no"] == rows[0]["own_no"],
            "原收支登记的运单号与本次分配不符。",
        )
    else:
        if not actor.is_super_admin and repo.capability != "cash":
            denied()
        require(payload.get("actual") is True, "请先核实这笔资金确实已收付。")
        entry = parse_journal(payload.get("entry"))
        entry["party_id"] = cid
        entry["waybill_no"] = rows[0]["own_no"] if len(rows) == 1 else None
        counter = repo._journal_voucher(c, entry)["lines"][1]["account_code"]
        key = register_cash(repo, c, entry, actor)["id"]
    require(
        entry.get("direction") == direction and entry.get("party_id") == cid and not entry.get("transfer_account"),
        "资金方向或结算客户不符。",
    )
    c.execute("SELECT account_type FROM finance_accounts WHERE code=%s AND is_active=1", (counter,))
    require((fetchone(c) or {}).get("account_type") == "receivable", "运费收退款请使用对应应收科目的收支类别。")
    ids = tuple(r["id"] for r in rows)
    validate_receipt_accounts(c, dict.fromkeys(ids, counter))
    marks = ",".join(["%s"] * len(ids))
    c.execute(
        "SELECT l.account_code,l.party_id FROM finance_voucher_sources s JOIN finance_voucher_lines l "
        "ON l.voucher_id=s.voucher_id AND l.line_no=s.line_no WHERE s.kind='revenue' AND s.book_id=%s "
        f"AND s.active_id IN ({marks})",
        (c.book_id, *ids),
    )
    require(
        all(x["account_code"] == counter and x["party_id"] == cid for x in fetchall(c)),
        "收退款科目或往来单位与收入凭证不符。",
    )
    c.execute("SELECT COALESCE(SUM(amount),0) allocated FROM finance_order_receipts WHERE registration_id=%s", (key,))
    return key, cents(entry["amount"], "实际收付金额") - fetchone(c)["allocated"]


def _receive(repo, c, data, actor, rows, *, new_statement=False):
    direction = data.get("direction", "in")
    require(direction in ("in", "out"), "收付方向无效。")
    refund = direction == "out"
    balances = _balances(c, [r["id"] for r in rows])
    require(
        len(balances) == len(rows) and len({b["party_id"] for b in balances.values()}) == 1,
        "请先与同一客户确认结算金额。",
    )
    cid = next(iter(balances.values()))["party_id"]
    key, available = _register(repo, c, data, actor, rows, direction, cid)
    allocations = data.get("allocations")
    parts = {}
    if allocations is not None:
        require(
            isinstance(allocations, list)
            and len(allocations) == len(rows)
            and all(isinstance(x, dict) for x in allocations),
            "请为每票核实分配金额。",
        )
        parts = {positive(x.get("id")): x for x in allocations}
        require(parts.keys() == balances.keys(), "分配运单与所选运单不一致。")
    new = []
    for row in rows:
        oid = row["id"]
        b = balances[oid]
        due = (b["net"] - b["settled"]) if refund else (b["settled"] - b["net"])
        value = cents(parts[oid].get("amount"), "分配金额") if parts else due
        if not due and not parts:
            continue
        if parts and value == 0 and data.get("partial") is True:
            continue
        require(0 < value <= due, "分配超过未收或待退金额，请核对调价和收款记录。")
        require(value == due or data.get("partial") is True, "未付清请明确选择部分收付。")
        ref = None
        if refund:
            ref = positive(parts.get(oid, {}).get("original_receipt") or data.get("original_receipt"))
            c.execute(
                "SELECT p.amount-COALESCE(SUM(r.amount),0) remaining FROM finance_order_receipts p "
                "LEFT JOIN finance_order_receipts r ON r.original_receipt=p.id WHERE p.id=%s AND p.order_id=%s "
                "AND p.original_receipt IS NULL GROUP BY p.id,p.amount",
                (ref, oid),
            )
            require((fetchone(c) or {}).get("remaining", 0) >= value, "请核实原收款及可退款余额。")
        new.append((oid, key, ref, value, actor.actor_id))
    c.execute("SELECT order_id FROM finance_order_receipts WHERE registration_id=%s FOR UPDATE", (key,))
    require(
        not {v[0] for v in new}.intersection(x["order_id"] for x in fetchall(c)),
        "这笔收付款已分配过相同运单，请核对原记录。",
    )
    total = sum(v[3] for v in new)
    require(
        new and (total == available or data.get("partial") is True and total <= available),
        "实收付与分配合计不一致。若双方已议价，请先调整结算价。",
    )
    c.executemany(
        "INSERT INTO finance_order_receipts(order_id,registration_id,original_receipt,amount,actor) "
        "VALUES(%s,%s,%s,%s,%s)",
        new,
    )
    if not new_statement:
        c.execute(
            "UPDATE finance_business_orders SET revision=revision+1 WHERE book_id=%s AND id IN ("
            + ",".join(["%s"] * len(new))
            + ")",
            (c.book_id, *(v[0] for v in new)),
        )
    return {"registration_id": key, "amount": format(total, "f"), "direction": direction}


class SettlementMixin:
    def preview_statement(self, data):
        return self._read(lambda c: json.loads(json_text(_preview(self, c, data)[0])))

    def save_statement(self, data, *, actor, request_id):
        def work(c):
            result, rows = _preview(self, c, data)
            require(result["digest"] == data.get("digest"), "结算信息已变化，请重新预览。")
            cid = result["party_id"]
            day = result["posting_date"]
            reason = result["reason"]
            self._lock_open_period(c, str(day)[:7])
            c.execute(
                "INSERT INTO finance_order_statements(party_id,business_month,settlement_date,price_total,"
                "discount,total,reason,actor) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    cid,
                    result["month"],
                    result["settlement_date"],
                    result["price_total"],
                    result["discount"],
                    result["total"],
                    reason,
                    actor.actor_id,
                ),
            )
            statement = c.lastrowid
            deltas = []
            for row, line in zip(rows, result["lines"]):
                key = row["id"]
                audit(c, {**row, "change_reason": reason}, actor, "statement")
                c.execute("UPDATE finance_order_prices SET active=0 WHERE active_order=%s", (key,))
                c.execute(
                    "INSERT INTO finance_order_prices(order_id,statement_id,original,agreed,special,included,"
                    "discount,settled) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        key,
                        statement,
                        line["original"],
                        line["agreed"],
                        line["special"],
                        line["included"],
                        line["discount"],
                        line["settled"],
                    ),
                )
                delta = adjustment(self, c, row, "revenue", line["settled"], day, reason, actor)
                if delta:
                    deltas.append(delta)
                c.execute(
                    "UPDATE finance_business_orders SET customer_party_id=%s,quoted_price=COALESCE(quoted_price,%s),"
                    "revenue=%s,price_agreed=%s,revenue_date=%s,revision=revision+1 WHERE id=%s",
                    (
                        cid,
                        line["original"],
                        line["settled"],
                        line["special"],
                        row["revenue_date"]
                        if delta or row["revenue"] == line["settled"] and row["revenue_date"]
                        else day,
                        key,
                    ),
                )
            output = {"id": statement, "total": format(result["total"], "f"), "adjustments": deltas}
            if data.get("payment") is not None:
                require(
                    isinstance(data["payment"], dict) and data["payment"].get("direction", "in") == "in",
                    "结算时只能关联实际收款。",
                )
                output.update(_receive(self, c, data["payment"], actor, rows, new_statement=True))
            return output

        return self._write(
            request_id=request_id,
            action="order.settle",
            target_type="statement",
            target_id="customer",
            payload=data,
            actor=actor,
            work=work,
        )

    def settle_payment(self, data, *, actor, request_id):
        def work(c):
            rows = reviewed_rows(self, c, items_of(data), open_only=False, check_sources=False)
            return _receive(self, c, data, actor, rows)

        return self._write(
            request_id=request_id,
            action="order.payment",
            target_type="registration",
            target_id="customer",
            payload=data,
            actor=actor,
            work=work,
        )

    def statements(self, month):
        parse_month(month)

        def read(c):
            c.execute(
                "SELECT s.*,p.name AS customer FROM finance_order_statements s JOIN finance_parties p "
                "ON p.id=s.party_id WHERE s.business_month=%s ORDER BY s.id DESC",
                (month,),
            )
            heads = {r["id"]: dict(r, lines=[]) for r in fetchall(c)}
            if not heads:
                return []
            c.execute(
                "SELECT p.*,o.own_no,o.revision FROM finance_order_prices p JOIN finance_order_statements s "
                "ON s.id=p.statement_id JOIN finance_business_orders o ON o.id=p.order_id AND o.book_id=p.book_id "
                "WHERE s.business_month=%s ORDER BY p.id",
                (month,),
            )
            for line in fetchall(c):
                heads[line["statement_id"]]["lines"].append(line)
            c.execute(
                "SELECT r.*,t.posting_date,t.direction FROM finance_order_receipts r "
                "JOIN finance_cash_registrations t ON t.id=r.registration_id JOIN finance_business_orders o "
                "ON o.id=r.order_id AND o.book_id=r.book_id WHERE o.open_date BETWEEN %s AND %s "
                "ORDER BY r.id",
                month_bounds(month),
            )
            paid = {}
            for payment in fetchall(c):
                paid.setdefault(payment["order_id"], []).append(payment)
            for head in heads.values():
                for line in head["lines"]:
                    if line["active"]:
                        receipts = paid.get(line["order_id"], [])
                        net = sum(
                            (r["amount"] if not r["original_receipt"] else -r["amount"] for r in receipts), Decimal(0)
                        )
                        line.update(
                            receipts=receipts,
                            net_received=net,
                            outstanding=max(line["settled"] - net, Decimal(0)),
                            refund_due=max(net - line["settled"], Decimal(0)),
                        )
            return json.loads(json_text(list(heads.values())))

        return self._read(read)
