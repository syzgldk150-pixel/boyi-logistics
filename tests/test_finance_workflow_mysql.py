"""Black-box lifecycle checks using the migrated, loopback-only finance databases."""

import os
from decimal import Decimal
from uuid import uuid4

import pytest

from shared.finance import FinanceError
from tests.test_finance_waybill_posting_mysql import waybills  # noqa: F401
from tests.test_finance_books_mysql import ADMIN, new, first, place, save, database, require_loopback  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")
DAY = "2026-02-13"
MONTH = DAY[:7]


def paper(r, **kwargs):
    data = {"own_no": uuid4().hex, "channel": "line", "open_date": DAY, **kwargs}
    return save(r.save_business, "orders", data)["rows"][0]["id"]


def items(rows):
    return [{"id": r["id"], "revision": r["revision"]} for r in rows]


def dispatch(r, **kwargs):
    batch = [dict(i, **kwargs) for i in items(r.daily_orders(MONTH)) if i]
    return save(r.save_business, "dispatch", {"items": batch})


def customer(r):
    return first(r, "finance_parties", "name='寄付散客'")


def payment(r, amount):
    return {
        "actual": True,
        "entry": {
            "category_id": first(r, "finance_cash_categories", "name='收运费'"),
            "direction": "in",
            "summary": "测试运费",
            "amount": amount,
            "account_code": "1001",
            "posting_date": DAY,
        },
    }


def settle(r, rows, **options):
    data = {"items": items(rows), "party_id": customer(r), "settlement_date": DAY, "reason": "测试双方确认", **options}
    result = r.preview_statement(data)
    return save(r.save_statement, {**data, "digest": result["digest"]})


def test_dispatch_binding_and_exclusion(database):
    r = new(database)
    platform = {
        "origin": "ronghui",
        "provider_account": "test-A",
        "own_no": uuid4().hex,
        "channel": "ronghui",
        "open_date": DAY,
    }
    paper(r, channel="pending")
    pid = paper(r, **platform)
    own, other = items(r.daily_orders(MONTH))
    save(r.save_business, "bind", {**own, "other_id": pid, "other_revision": other["revision"]})
    assert save(r.save_business, "orders", platform)["duplicates"] == 1
    (row,) = r.daily_orders(MONTH)
    assert row["downstream"] == platform["own_no"] and row["bound"]["id"] == pid
    assert dispatch(r)["missing"] == 1
    (r1,) = items(r.daily_orders(MONTH))
    save(r.save_business, "exclude", {**r1, "reason": "测试改走平台"})
    (remaining,) = r.daily_orders(MONTH)
    assert remaining["id"] == pid and remaining["revenue"] is None
    (old,) = r.daily_orders(MONTH, excluded=True)
    assert old["id"] == own["id"] and old["exclude_reason"] == "测试改走平台"
    with pytest.raises(FinanceError):
        save(r.save_business, "confirm", dict(items([old])[0], revenue="5"))


def test_statement_payment_and_adjustment(database):
    r = new(database)
    for _ in range(10):
        paper(r)
    dispatch(r, revenue="100")
    rows = r.daily_orders(MONTH)
    (part,) = place(r, "revenue", rows, True)
    first_id = save(r.commit_import, part)["id"]
    selection = items(rows)
    selection[0].update(agreed="95")
    result = settle(r, rows, items=selection, payment=payment(r, "995"))
    assert Decimal(result["total"]) == 995
    (change,) = r.pending_adjustments(MONTH)
    assert Decimal(change["amount"]) == -5 and change["original_voucher"] == first_id
    assert sum(Decimal(i["outstanding"]) for i in r.daily_orders(MONTH)) == 0
    pending = r.preview_import({"kind": "revenue_delta", "group_by": "party", "items": items([change])})
    rid = str(uuid4())
    sent = r.commit_imports({"parts": pending}, actor=ADMIN, request_id=rid)
    assert sent["results"][0]["ok"]
    assert r.commit_imports({"parts": pending}, actor=ADMIN, request_id=rid) == sent
    assert pending[0]["digest"] in r.import_results(rid, [pending[0]["digest"]])
    assert r.pending_adjustments(MONTH) == []
    assert len(r.cash_registrations(MONTH)) == 1
    save(r.commit_import, place(r, "cash", r.cash_registrations(MONTH))[0])

    def net(c):
        c.execute("SELECT account_code,SUM(credit-debit) net FROM finance_gl_entries GROUP BY account_code")
        return {row["account_code"]: row["net"] for row in c.fetchall()}

    actual = r._read(net)
    assert (actual["500101"], actual["112203"], actual["1001"]) == (995, 0, -995)
    with pytest.raises(FinanceError):
        settle(r, r.daily_orders(MONTH))


def test_accrued_net_cost(database):
    r = new(database)
    number = uuid4().hex
    paper(r, origin="yunda", channel="yunda", provider_account="test-B", own_no=number)
    dispatch(r, revenue="95")
    save(
        r.save_business,
        "accrue",
        {"items": [dict(items(r.daily_orders(MONTH))[0], cost="65")], "basis": "测试承运明细"},
    )
    save(r.commit_import, place(r, "cost", r.daily_orders(MONTH))[0])
    fees = [
        dict(
            provider="yunda",
            account="test-B",
            waybill=number,
            line_key=uuid4().hex,
            label="运费",
            business_date=DAY,
            amount=value,
        )
        for value in ("-68", "1")
    ]
    save(r.save_business, "charges", {"rows": fees})
    (row,) = r.daily_orders(MONTH)
    assert Decimal(row["cost_difference"]) == 2 and row["needs_charge_review"]
    save(
        r.save_business,
        "confirm",
        dict(
            items([row])[0],
            basis="测试已核齐",
            posting_date=DAY,
            selected=[i["id"] for i in row["charges"]],
            charge_digest=row["current_digest"],
        ),
    )
    (delta,) = r.pending_adjustments(MONTH)
    assert Decimal(delta["amount"]) == 2
    (part,) = r.preview_import({"kind": "cost_delta", "items": items([delta])})
    save(r.commit_import, part)
    assert save(r.save_business, "charges", {"rows": fees})["duplicates"] == 2
    assert Decimal(r.daily_orders(MONTH)[0]["margin"]) == 28
    assert not r.pending_adjustments(MONTH)
    assert len(r.platform_payments(MONTH)) == 2


def test_monthly_discounts_and_stale_preview(database):
    r = new(database)
    for v in ("400", "300", "200"):
        paper(r, settlement_type="monthly", quoted_price=v)
    assert dispatch(r)["monthly"] == 3
    rows = r.daily_orders(MONTH)
    assert all(row["revenue"] is None for row in rows)
    chosen = items(rows)
    chosen[0]["agreed"] = "300"
    data = {"items": chosen, "party_id": customer(r), "settlement_date": DAY, "discount": "80", "reason": "测试优惠"}
    first_preview = r.preview_statement(data)
    assert [Decimal(x["settled"]) for x in first_preview["lines"]] == [300, 252, 168]
    chosen[0]["included"] = True
    other = r.preview_statement(data)
    assert [Decimal(x["settled"]) for x in other["lines"]] == [270, 270, 180]
    with pytest.raises(FinanceError):
        save(r.save_statement, dict(data, digest=first_preview["digest"]))
    save(r.save_statement, dict(data, digest=other["digest"]))
    assert Decimal(r.statements(MONTH)[0]["total"]) == 720
    with pytest.raises(FinanceError):
        save(r.settle_payment, {"items": items(r.daily_orders(MONTH)), **payment(r, "700")})
    assert not r.cash_registrations(MONTH)
    save(r.settle_payment, {"items": items(r.daily_orders(MONTH)), **payment(r, "720")})
    assert all(Decimal(l["outstanding"]) == 0 for l in r.statements(MONTH)[0]["lines"])


def test_shipping_range_snapshots_and_manual_review(database):
    r = new(database)
    source = {"source": "yunda", "account": "test", "day": DAY}
    rows = [
        {"waybill_no": uuid4().hex, "finance_route": "ordinary", "sender_name": "寄件客户", "revenue": "388", "recorded_cost": "352"}
        for _ in range(101)
    ]

    def capture(entries):
        return dict(source, rows=entries, complete=True, count=len(entries), captured_at="2026-02-14T00:00:00+00:00")

    rid = str(uuid4())
    first = r.collect_shipping(source, capture(rows), actor=ADMIN, request_id=rid)
    assert first["created"] == 101 and r.check_shipping(source, actor=ADMIN, request_id=rid) == first
    actual = r.daily_orders(MONTH)
    assert len(actual) == 101 and {x["own_no"] for x in actual} == {x["waybill_no"] for x in rows}
    assert all(x["cost"] is x["revenue"] is None and "revenue" not in x["raw"] for x in actual)
    review = [dict(item, revenue="100") if i < 90 else item for i, item in enumerate(items(actual))]
    assert save(r.save_business, "dispatch", {"items": review})["missing"] == 11
    repeated = save(r.collect_shipping, source, capture(rows))
    assert repeated["duplicates"] == 101 and not repeated["created"]
    with pytest.raises(FinanceError):
        save(r.collect_shipping, source, dict(capture([]), count=1))
    assert not r.daily_orders(MONTH)[-1]["issue"]
    changed = save(r.collect_shipping, source, capture(rows[1:]))
    assert not changed["complete"] and len(changed["alerts"]) == 1
    (flagged,) = [x for x in r.daily_orders(MONTH) if x["source_alert"]]
    assert Decimal(flagged["revenue"]) == 100
    with pytest.raises(FinanceError):
        place(r, "revenue", [flagged])
    save(r.save_business, "acknowledge", dict(items([flagged])[0], reason="核对后保留原单"))
    assert save(r.collect_shipping, source, capture(rows[1:]))["complete"]
    other = new(database)
    assert save(other.collect_shipping, source, capture(rows))["conflicts"] == [x["waybill_no"] for x in rows]
    assert not other.daily_orders(MONTH)
    scope = dict(source, account="another")
    assert save(r.collect_shipping, scope, dict(capture(rows[:1]), account="another"))["created"] == 1
    assert len(r.daily_orders(MONTH)) == 102


def stage(r, *, area="voucher", batch=None, actor=ADMIN, position=1, digest=None):
    import hashlib

    digest = digest or hashlib.sha256(uuid4().bytes).hexdigest()
    data = {
        "batch": batch or str(uuid4()),
        "position_no": position,
        "group_name": "暂存",
        "area": area,
        "content_sha256": digest,
        "file_name": "收据.png",
        "pages": 1,
        "file_size": 99,
        "mime_type": "image/png",
        "nas_path": f"book-{r.book_id}/scans/{digest}.png",
    }
    return r.stage_scan(data, actor=actor, request_id=str(uuid4()))


def test_scan_inbox_atomic_filing_and_source_documents(database):
    from tests.test_finance_gl_mysql import voucher

    r = new(database)
    group = str(uuid4())
    a = stage(r, batch=group, position=2)
    b = stage(r, batch=group)
    assert not r.list_vouchers(month="2026-10")
    assert [p["id"] for p in r.scan_inbox("voucher")["items"]] == [b["id"], a["id"]]
    entry = voucher(("1001", "5", ""), ("500101", "", "5"))
    chosen = items([a, b])
    with pytest.raises(FinanceError):
        save(r.create_draft, dict(entry, post=True, scan_items=[chosen[0], dict(chosen[1], line_no=5)]))
    assert len(r.scan_inbox("voucher")["items"]) == 2 and not r.list_vouchers(month="2026-10")
    saved = save(r.create_draft, dict(entry, post=True, scan_items=chosen))
    assert not r.scan_inbox("voucher")["items"]
    docs = r.voucher_documents(saved["id"])
    assert len(docs["scans"]) == 2 and docs["paper_count"] == 0
    assert r.voucher_document_file(saved["id"], "scan-" + str(docs["scans"][0]["id"]))["from_inbox"] == a["id"]
    with pytest.raises(FinanceError):
        save(r.create_draft, dict(entry, scan_items=chosen))
    with pytest.raises(FinanceError):
        r.scan_file("voucher", a["id"])
    p = stage(r, area="order")
    oid = paper(r, scan_items=items([p]))
    dispatch(r, revenue="10")
    (order,) = r.daily_orders(MONTH)
    extra = stage(r, area="order")
    save(
        r.manage_scans,
        "file",
        {"area": "order", "items": items([extra]), "target": oid, "target_revision": order["revision"]},
    )
    assert len(r.daily_orders(MONTH)) == 1 and r.daily_orders(MONTH)[0]["scan_count"] == 2
    vid = save(r.commit_import, place(r, "revenue", [order])[0])["id"]
    originals = r.voucher_documents(vid)["sources"]
    assert len(originals) == 2 and originals[0]["lines"] == [1, 2]
    assert (
        r.voucher_document_file(vid, originals[1]["key"])["nas_path"]
        == r.scan_file("order", extra["id"], target=oid)["nas_path"]
    )
    assert "nas_path" not in str(originals)


def test_scan_handoff_and_role_boundaries(database):
    from shared.finance import FinanceActor

    r = new(database)
    with r._transaction(global_access=True) as c:
        person = str(uuid4())
        uid = 1000000 + int(uuid4().hex[:8], 16)
        c.execute("INSERT INTO persons(person_id,name) VALUES(%s,'接手测试')", (person,))
        c.execute(
            "INSERT INTO admin_users(id,username,password_hash,created_at,updated_at,person_id) "
            "VALUES(%s,%s,'!',NOW(),NOW(),%s)",
            (uid, uuid4().hex, person),
        )
        c.execute(
            "INSERT INTO finance_book_members(book_id,user_id,role_code) VALUES(%s,%s,'accountant'),(%s,921,'clerk')",
            (r.book_id, uid, r.book_id),
        )
    other = FinanceActor(str(uid), "接手人")
    receiver = r.for_book(r.book_id, other, "inbox")
    clerk = r.for_book(r.book_id, FinanceActor("921", "开单员"), "inbox")
    batch = str(uuid4())
    pages = [stage(r, batch=batch, position=n + 1) for n in range(10)]
    subset = items(pages[3:6])
    assert receiver.scan_inbox("voucher")["items"] == []
    with pytest.raises(FinanceError):
        receiver.scan_file("voucher", subset[0]["id"])
    with pytest.raises(FinanceError):
        clerk.scan_inbox("payroll")
    move = dict(area="voucher", batch=str(uuid4()), items=subset)
    with pytest.raises(FinanceError):
        save(r.manage_scans, "transfer", dict(move, user_id=921))
    save(r.manage_scans, "transfer", dict(move, user_id=uid))
    assert len(r.scan_inbox("voucher")["items"]) == 7
    assert len(receiver.scan_inbox("voucher")["handoffs"]) == 3
    with pytest.raises(FinanceError):
        save(r.manage_scans, "discard", move)
    with pytest.raises(FinanceError):
        receiver.manage_scans("discard", move, actor=other, request_id=str(uuid4()))
    received = receiver.scan_inbox("voucher")["items"]
    assert len(received) == 3 and all(x["revision"] == 2 for x in received)
    edited = items(received[::-1])
    edited[0]["transform"] = {"crop": [0, 0.1, 1, 0.9], "turns": 1}
    receiver.manage_scans("arrange", dict(move, items=edited, group_name="乙"), actor=other, request_id=str(uuid4()))
    assert receiver.scan_inbox("voucher")["items"][0]["transform"]["turns"] == 1
    with pytest.raises(FinanceError):
        new(database).scan_file("voucher", pages[0]["id"])


def test_single_reduction_paid_refund_and_real_partial(database):
    r = new(database)
    paper(r)
    dispatch(r, revenue="100")
    (order,) = r.daily_orders(MONTH)
    statement = settle(r, [order], payment=payment(r, "100"))
    (order,) = r.daily_orders(MONTH)
    (original,) = order["receipts"]
    fixed = settle(r, [order], items=[dict(items([order])[0], statement_id=statement["id"], agreed="95")], revise=True)
    assert Decimal(fixed["total"]) == 95
    (order,) = r.daily_orders(MONTH)
    assert Decimal(order["refund_due"]) == 5 and not Decimal(order["outstanding"])
    refund = next(
        c
        for c in r.list_cash_categories()
        if c["direction"] == "out" and c["counter_account"] == "112203" and c["name"] == "退客户运费"
    )
    payload = {
        "direction": "out",
        "original_receipt": original["id"],
        "actual": True,
        "items": items([order]),
        "entry": {
            "category_id": refund["id"],
            "direction": "out",
            "summary": "测试实际退款",
            "amount": "5",
            "account_code": "1001",
            "posting_date": DAY,
        },
    }
    rid = str(uuid4())
    result = r.settle_payment(payload, actor=ADMIN, request_id=rid)
    assert result == r.settle_payment(payload, actor=ADMIN, request_id=rid)
    (order,) = r.daily_orders(MONTH)
    assert [Decimal(order[k]) for k in ("net_received", "refund_due", "revenue")] == [95, 0, 95]
    assert len(r.cash_registrations(MONTH)) == 2
    with pytest.raises(FinanceError):
        save(r.settle_payment, dict(payload, items=items([order])))
    assert len(r.cash_registrations(MONTH)) == 2
    save(r.commit_import, place(r, "revenue", [order])[0])
    for p in place(r, "cash", r.cash_registrations(MONTH)):
        save(r.commit_import, p)
    assert all(Decimal(entry["available_amount"]) == 0 for entry in r.cash_registrations(MONTH))

    ledger = new(database)
    paper(ledger, quoted_price="10000", settlement_type="monthly")
    dispatch(ledger)
    settle(ledger, ledger.daily_orders(MONTH))
    data = payment(ledger, "9700")
    save(
        ledger.settle_payment,
        dict(
            data,
            partial=True,
            items=items(ledger.daily_orders(MONTH)),
            allocations=[{"id": ledger.daily_orders(MONTH)[0]["id"], "amount": "9700"}],
        ),
    )
    (row,) = ledger.daily_orders(MONTH)
    assert Decimal(row["outstanding"]) == 300 and Decimal(row["revenue"]) == 10000


def test_statement_rounding_permanent_order_and_late_payment(database):
    r = new(database)
    for _ in range(3):
        paper(r, settlement_type="monthly", quoted_price="1")
    dispatch(r)
    rows = r.daily_orders(MONTH)
    chosen = items(rows)
    data = {"party_id": customer(r), "settlement_date": DAY, "items": chosen, "discount": "0.01"}
    preview = r.preview_statement(data)
    assert [Decimal(x["settled"]) for x in preview["lines"]] == [Decimal("0.99"), 1, 1]
    backwards = r.preview_statement(dict(data, items=chosen[::-1]))
    assert list(reversed(backwards["lines"])) == preview["lines"]
    with pytest.raises(FinanceError):
        r.preview_statement(
            dict(
                data,
                discount="1.01",
                items=[chosen[0], dict(chosen[1], included=False), dict(chosen[2], included=False)],
            )
        )
    with pytest.raises(FinanceError):
        r.preview_statement(dict(data, discount="-2"))
    save(r.save_statement, dict(data, digest=preview["digest"]))
    actual = payment(r, "2.99")
    entry = dict(actual["entry"], party_id=customer(r))
    reg = save(r.save_registration, {"entry": entry})
    (record,) = r.cash_registrations(MONTH)
    linked = {
        "registration_id": reg["id"],
        "registration_revision": record["revision"],
        "items": items(r.daily_orders(MONTH)),
    }
    save(r.settle_payment, linked)
    with pytest.raises(FinanceError):
        save(r.settle_payment, dict(linked, items=items(r.daily_orders(MONTH))))
    assert len(r.cash_registrations(MONTH)) == 1 and all(Decimal(o["outstanding"]) == 0 for o in r.daily_orders(MONTH))


def test_grouping_voucher_limit_partial_commit_and_resumption(database):
    r = new(database)
    orders = [dict(own_no=uuid4().hex, channel="line", open_date=DAY, carrier="测试专线") for _ in range(101)]
    assert not save(r.save_business, "orders", {"rows": orders})["duplicates"]
    dispatch(r, revenue="20")
    records = r.daily_orders(MONTH)
    left = customer(r)
    right = save(r.create_party, {"party_type": "customer", "name": "另一客户"})["id"]
    options = [dict(row, debit="112203", credit="500101", party_id=left) for row in items(records)]
    config = dict(kind="revenue", group_by="party", items=options)
    parts = r.preview_import(config)
    assert [len(p["voucher"]["lines"]) for p in parts] == [200, 2]
    sample = [dict(value, party_id=right if i % 2 and i < 8 else left) for i, value in enumerate(options[:10])]
    assert [len(p["items"]) for p in r.preview_import(dict(config, items=sample))] == [6, 4]
    assert len(r.preview_import(dict(config, items=sample, group_by="individual"))) == 10
    assert len(r.preview_import(dict(config, items=sample, group_by="day"))) == 1
    save(r.save_business, "confirm", dict(items(records)[-1], revenue="15"))
    rid = str(uuid4())
    result = r.commit_imports({"parts": parts}, actor=ADMIN, request_id=rid)
    assert [p["ok"] for p in result["results"]] == [True, False]
    response = r.import_results(rid, [p["digest"] for p in parts])
    assert list(response) == [parts[0]["digest"]]
    assert len(r.list_vouchers(month=MONTH)) == 1
    (last,) = place(r, "revenue", r.daily_orders(MONTH)[-1:])
    done = r.commit_imports({"parts": [parts[0], last]}, actor=ADMIN, request_id=rid)
    assert all(p["ok"] for p in done["results"])
    assert len(r.list_vouchers(month=MONTH, status="unreviewed")) == 2
    history = r.import_history(MONTH)
    assert len(history) == 101 and sum(Decimal(p["amount"]) for p in history) == 2015


def test_cross_period_adjustment_does_not_rewrite_closed_period(database):
    from tests.test_finance_transfers_mysql import generate

    r = new(database, MONTH)
    oid = paper(r, settlement_type="monthly", quoted_price="10000")
    save(r.save_business, "confirm", {"id": oid, "revision": 1, "revenue": "9800", "reason": "测试服务完成及确认价"})
    (record,) = r.daily_orders(MONTH)
    save(r.commit_import, place(r, "revenue", [record])[0])
    problems = [x for x in r.period_status(MONTH)["checks"] if not x["ok"] and x["blocking"]]
    assert any("成本未确认" in x["detail"] for x in problems)
    assert any(x["key"] == "all_reviewed" for x in problems)
    save(r.save_business, "confirm", dict(items([record])[0], cost="0", basis="测试确认为零"))
    generate(r, "profit_loss", MONTH, actor=ADMIN)
    save(r.review_vouchers, {"ids": [v["id"] for v in r.list_vouchers(month=MONTH)], "action": "review"})
    status = r.period_status(MONTH)
    assert status["can_close"], [x for x in status["checks"] if x["blocking"] and not x["ok"]]
    save(r.close_period, MONTH, {})
    before = r.trial_balance(MONTH)
    rows = r.daily_orders(MONTH)
    with pytest.raises(FinanceError):
        settle(r, rows, final_total="9700")
    settled = settle(r, rows, final_total="9700", settlement_date="2026-03-08", posting_date="2026-03-10")
    assert Decimal(settled["adjustments"][0]["amount"]) == -100
    (delta,) = r.pending_adjustments("2026-03")
    assert delta["posting_date"] == "2026-03-10"
    (part,) = r.preview_import({"kind": "revenue_delta", "group_by": "party", "items": items([delta])})
    save(r.commit_import, part)
    assert r.trial_balance(MONTH) == before
    status = r.period_status(MONTH)
    assert status["status"] == "closed" and status["snapshot_matches"]


def test_platform_grouping_uses_verified_account_and_line_carrier(database):
    r = new(database)
    for account in ("account_a", "account_b"):
        for _ in range(2):
            oid = paper(r, origin="best", channel="best", provider_account=account)
            save(
                r.save_business, "confirm", dict(id=oid, revision=1, cost="10", accrual=True, basis="测试承运结算明细")
            )
    for _ in range(2):
        oid = paper(r, carrier="测试专线")
        save(r.save_business, "confirm", dict(id=oid, revision=1, cost="10"))
    payload = dict(
        kind="cost",
        group_by="party",
        items=[dict(x, party_id=customer(r), debit="540101", credit="220202") for x in items(r.daily_orders(MONTH))],
    )
    parts = r.preview_import(payload)
    assert [len(p["items"]) for p in parts] == [2, 2, 2]
    assert len(r.preview_import(dict(payload, group_by="individual"))) == 6
    assert len(r.preview_import(dict(payload, group_by="day"))) == 1
    with pytest.raises(FinanceError):
        r.preview_import(dict(payload, items=[dict(payload["items"][0], credit="1001")]))


def test_repeated_net_changes_cancel_outstanding_and_keep_posted_deltas(database):
    r = new(database)
    number = uuid4().hex
    oid = paper(r, own_no=number, channel="yunda", origin="yunda", provider_account="test")
    save(r.save_business, "confirm", dict(id=oid, revision=1, accrual=True, cost="65", basis="测试承运成本"))
    save(r.commit_import, place(r, "cost", r.daily_orders(MONTH))[0])

    def reconcile(value):
        save(
            r.save_business,
            "charges",
            dict(
                waybill=number,
                provider="yunda",
                account="test",
                business_date=DAY,
                amount=value,
                label="运费",
                line_key=uuid4().hex,
            ),
        )
        (row,) = r.daily_orders(MONTH)
        return save(
            r.save_business,
            "confirm",
            dict(
                items([row])[0],
                basis="核对全部流水",
                posting_date=DAY,
                selected=[x["id"] for x in row["charges"]],
                charge_digest=row["current_digest"],
            ),
        )

    assert Decimal(reconcile("-68")["adjustments"][0]["amount"]) == 3
    (part,) = r.preview_import(dict(kind="cost_delta", items=items(r.pending_adjustments(MONTH))))
    assert Decimal(reconcile("1")["adjustments"][0]["amount"]) == 2
    with pytest.raises(FinanceError):
        save(r.commit_import, part)
    (updated,) = r.preview_import(dict(kind="cost_delta", items=items(r.pending_adjustments(MONTH))))
    save(r.commit_import, updated)
    assert Decimal(reconcile("1")["adjustments"][0]["amount"]) == -1
    (changed,) = r.preview_import(dict(kind="cost_delta", items=items(r.pending_adjustments(MONTH))))
    save(r.commit_import, changed)
    assert not r.pending_adjustments(MONTH)
    assert sum(Decimal(x["amount"]) for x in r.import_history(MONTH)) == 66


def test_cash_before_receivable_reserves_the_same_account(database):
    r = new(database)
    paper(r)
    dispatch(r, revenue="100")
    settle(r, r.daily_orders(MONTH), payment=payment(r, "100"))
    (row,) = r.daily_orders(MONTH)
    plan = dict(items([row])[0], debit="112201", credit="500101", party_id=customer(r))
    with pytest.raises(FinanceError, match="同一应收科目"):
        r.preview_import({"kind": "revenue", "items": [plan]})
    assert not r.list_vouchers(month=MONTH)
    (part,) = place(r, "revenue", [row])
    saved = save(r.commit_import, part)
    assert saved["voucher_no"] == "记-2026-02-0001"
    assert len(r.cash_registrations(MONTH)) == 1


def attach_to(r, area, target):
    page = stage(r, area=area)
    revision = r.scan_documents(area, target)["revision"]
    save(r.manage_scans, "file", {"area": area, "target": target, "target_revision": revision, "items": items([page])})
    return page


def test_statement_scan_is_shared_by_merged_lines_without_double_counting(database):
    r = new(database)
    paper(r)
    paper(r)
    dispatch(r, revenue="55")
    result = settle(r, r.daily_orders(MONTH))
    page = attach_to(r, "statement", result["id"])
    rows = r.daily_orders(MONTH)
    (part,) = place(r, "revenue", rows, merge=True)
    vid = save(r.commit_import, part)["id"]
    (source,) = r.voucher_documents(vid)["sources"]
    assert source["lines"] == [1, 2, 3, 4] and "当前结算单" in source["label"]
    found = r.voucher_document_file(vid, source["key"])
    assert found["nas_path"] == r.scan_file("statement", page["id"], target=result["id"])["nas_path"]


def test_restricted_and_pickup_sources_require_exact_links(database):
    from tests.test_finance_assets_mysql import new_card, purchase
    from tests.test_finance_payroll_mysql import hire, fill, items as salary_items
    from tests.test_finance_transfers_mysql import generate
    from tests.test_driver_pickups_mysql import _driver, _draft, _request
    from shared.finance import FinanceActor

    r = new(database)
    card = new_card(r)
    bought = purchase(r, card)
    attach_to(r, "asset", card["id"])
    (source,) = r.voucher_documents(bought["id"])["sources"]
    assert "资产卡片" in source["label"] and r.voucher_document_file(bought["id"], source["key"])["from_inbox"]
    hire(r, "测试薪资", social_enabled=False)
    save(r.create_payroll, {"month": "2026-10"})
    sheet = fill(r, "2026-10", {"测试薪资": {salary_items(r)["基本工资"]: "1000"}})
    generate(r, "payroll_accrual", actor=ADMIN)
    sheet = r.get_payroll("2026-10")
    paid = save(
        r.pay_payroll,
        "2026-10",
        {"fund_account": "1001", "posting_date": "2026-10-31", "expected_revision": sheet["revision"]},
    )
    attach_to(r, "payroll", first(r, "finance_payrolls", "period_month='2026-10'"))
    (pay_source,) = r.voucher_documents(paid["id"])["sources"]
    assert "工资表" in pay_source["label"] and r.voucher_document_file(paid["id"], pay_source["key"])["from_inbox"]
    with r._transaction(global_access=True) as c:
        c.execute(
            "INSERT INTO finance_book_members(book_id,user_id,role_code,can_payroll) VALUES(%s,920,'reader',0)",
            (r.book_id,),
        )
    reader = r.for_book(r.book_id, FinanceActor("920", "只读"))
    for vid, file in [(bought["id"], source), (paid["id"], pay_source)]:
        with pytest.raises(FinanceError):
            reader.voucher_document_file(vid, file["key"])
    confirmed = save(r.change_pickup, "confirm", _draft(r, _driver(database)))
    bill = save(r.change_pickup, "settle", dict(items=[confirmed], amount="22.01", settlement_date="2026-01-31"))
    saved = save(r.change_pickup, "pay", _request(bill, "付款凭单"))
    attach_to(r, "pickup", confirmed["id"])
    request = dict(id=saved["payment_id"], revision=1, debit="224199", credit="1001")
    (plan,) = r.preview_import(dict(kind="pickup", items=[request]))
    vid = save(r.commit_import, plan)["id"]
    pages = r.voucher_documents(vid)["sources"]
    assert len([x for x in pages if "接货费用原件" in x["label"]]) == 1
    with pytest.raises(FinanceError):
        r.voucher_document_file(vid, pay_source["key"])


def test_distinguish_finance_exclusion_from_voiding_boyi_with_permission(database, waybills):
    r = new(database)
    originals = ["BY" + uuid4().hex[:10] for _ in range(2)]
    ids = [waybills(number, open_date=DAY) for number in originals]
    collect = {"date": DAY, "current": True}
    result = save(r.save_business, "collect", collect)
    assert result["created"] == 2 and not result["conflicts"]
    for index, number in enumerate(originals):
        rows = [x for x in r.daily_orders(MONTH) if x["own_no"] == number]
        request = dict(items(rows)[0], reason="临时开单失效", void_original=bool(index))
        if index:
            with pytest.raises(FinanceError):
                save(r.save_business, "exclude", request)
        response = r.save_business(
            "exclude", request, actor=ADMIN, request_id=str(uuid4()), allow_source_void=bool(index)
        )
        assert response["voided"] is bool(index)
    with database._connection() as connection, connection.cursor() as c:
        c.execute("SELECT id,status FROM boyi_waybills WHERE id IN (%s,%s)", tuple(ids))
        states = {x["id"]: x["status"] for x in c.fetchall()}
    assert states == {ids[0]: "pending", ids[1]: "cancelled"}
    result = save(r.save_business, "collect", collect)
    assert result["created"] == 0 and not r.daily_orders(MONTH)
    assert len(r.daily_orders(MONTH, excluded=True)) == 2


def test_dispatch_hundred_keeps_ten_prices_open_and_resumes_without_duplicates(database):
    r = new(database)
    orders = [dict(own_no=uuid4().hex, channel="line", open_date=DAY) for _ in range(100)]
    save(r.save_business, "orders", {"rows": orders})
    planned = [dict(ref, revenue="20") if n < 90 else ref for n, ref in enumerate(items(r.daily_orders(MONTH)))]
    output = save(r.save_business, "dispatch", {"items": planned})
    assert (output["count"], output["missing"]) == (100, 10)
    rows = r.daily_orders(MONTH)
    assert len(rows) == 100 and all(x["dispatch_status"] == "confirmed" for x in rows)
    unset = [v for v in rows if v["revenue"] is None]
    assert len(unset) == 10
    with pytest.raises(FinanceError):
        place(r, "revenue", unset)
    confirmed = [r for r in rows if r["revenue"] is not None]
    (part,) = place(r, "revenue", confirmed, merge=True)
    save(r.commit_import, part)
    save(r.save_business, "batch", {"items": [dict(item, revenue="20") for item in items(unset)]})
    updated = r.daily_orders(MONTH)
    assert len(updated) == 100 and all(Decimal(v["revenue"]) == 20 for v in updated)
    assert sum("revenue" in v["posted"] for v in updated) == 90


@pytest.mark.parametrize("together", [False, True])
def test_monthly_final_price_collects_once(database, together):
    r = new(database)
    for amount in ("3000", "7000"):
        paper(r, quoted_price=amount, settlement_type="monthly")
    dispatch(r)
    receipt = payment(r, "9700")
    result = settle(r, r.daily_orders(MONTH), final_total="9700", **({"payment": receipt} if together else {}))
    assert Decimal(result["total"]) == 9700
    rows = r.daily_orders(MONTH)
    assert sum(Decimal(x["outstanding"]) for x in rows) == (0 if together else 9700)
    if not together:
        assert not r.cash_registrations(MONTH)
        save(r.settle_payment, dict(receipt, items=items(rows)))
    rows = r.daily_orders(MONTH)
    assert [Decimal(x["outstanding"]) for x in rows] == [0, 0]
    assert sum(Decimal(x["net_received"]) for x in rows) == 9700
    assert len(r.cash_registrations(MONTH)) == 1


def test_shipping_separates_xinxiang_without_losing_history(database):
    r = new(database)
    source = {"source": "yunda", "account": "test-xx", "day": DAY}
    numbers = [uuid4().hex for _ in range(4)]

    def pull(*routes):
        rows = [dict(waybill_no=k, finance_route=v) for k, v in zip(numbers, routes)]
        captured = dict(source, rows=rows, complete=True, count=len(rows), captured_at=DAY + "T02:00:00+00:00")
        return save(r.collect_shipping, source, captured)

    first_pull = pull("ordinary", "xinxiang", "pending", "xinxiang")
    assert (first_pull["created"], first_pull["xinxiang"], first_pull["total"]) == (1, 2, 4)
    assert [p["number"] for p in first_pull["pending"]] == [numbers[2]]
    assert not first_pull["complete"]
    for number in numbers[1:]:
        with pytest.raises(FinanceError, match="新湘|取件员"):
            paper(r, origin="yunda", channel="yunda", provider_account="test-xx", own_no=number)
    again = pull("xinxiang", "xinxiang", "ordinary", "xinxiang")
    assert again["created"] == 1 and again["xinxiang"] == 2 and not again["alerts"]
    assert again["pending"][0]["number"] == numbers[0] and "普通开单" in again["pending"][0]["reason"]
    assert {a["own_no"] for a in r.daily_orders(MONTH) if not a["source_alert"]} == {numbers[0], numbers[2]}
    assert pull("xinxiang", "xinxiang", "ordinary", "xinxiang")["duplicates"] == 1
    paper(r, origin="yunda", channel="yunda", provider_account="test-xx-two", own_no=numbers[1])
    with pytest.raises(FinanceError, match="取件员"):
        pull(None)
