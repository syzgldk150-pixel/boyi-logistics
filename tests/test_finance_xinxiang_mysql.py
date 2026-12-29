"""Synthetic Yunda charge, statement and voucher lifecycles on the isolated loopback MySQL."""

import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from uuid import uuid4

import pytest

from shared.finance import FinanceActor, FinanceError
from shared.xinxiang_reconciliation import PICKERS, build_statement
from tests.test_finance_books_mysql import ADMIN, new, first, place, save, database, require_loopback  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")
DAY = "2026-02-13"
MONTH = DAY[:7]
ACCOUNT = "fixture-yd"


def document(*numbers, start=DAY, end=DAY, weight="20", account=ACCOUNT):
    rows = [{"运单编号": n, "取件员": PICKERS[0], "发件日期": DAY, "录单运费": "100",
             "件数": "3", "结算重量": weight} for n in numbers]
    return dict(build_statement(rows, start=start, end=end), account_id=account)


def fee(r, number, amount, **changes):
    charge = dict(account=ACCOUNT, provider="yunda", waybill=number, amount=amount, business_date=DAY,
                  label="测试运费", line_key=uuid4().hex)
    charge.update(changes)
    save(r.save_business, "charges", charge)
    return charge


def options(r, bill, mode="new"):
    return dict(id=bill["id"], revision=bill["revision"], debit="112201", freight="112301",
                labels="112301", commission="500101", party_id=first(r, "finance_parties", "name='寄付散客'"),
                platform_party_id=first(r, "finance_parties", "name='韵达'"), posting_date=DAY,
                confirmed=True, amount=bill["totals"][mode]["total"], mode=mode)


def preview(r, bill, mode="new", **changes):
    data = dict(kind="xinxiang", items=[dict(options(r, bill, mode), **changes)])
    return r.preview_import(data)[0]


def cancel(r, vid):
    return save(r.cancel_voucher, vid, {"reason": "测试更正", "expected_revision": r.get_voucher(vid)["revision"]})


def test_settlement_no_implicit_posting_previews_and_idempotence(database):
    r = new(database)
    number = uuid4().hex
    doc = document(number)
    assert doc["summary"]["total"] == "103.60"
    sid = save(r.stage_xinxiang, doc)["id"]
    assert r.stage_xinxiang(doc, origin="excel", actor=ADMIN, request_id=str(uuid4())) == {
        "id": sid, "duplicate": True, "end": DAY,
    }
    assert r.xinxiang_list(MONTH)["items"][0]["id"] == sid
    pending = r.xinxiang_statement(sid)
    assert pending["counts"]["pending"] == 1 and pending["rows"][0]["actual"] is None and not pending["totals"]
    with pytest.raises(FinanceError):
        r.preview_import({"kind": "xinxiang", "items": [{"id": sid, "mode": "new", "amount": "103.60"}]})
    base = fee(r, number, "-100")
    fee(r, number, "-6")
    fee(r, number, "1")
    bill = r.xinxiang_statement(sid)
    assert bill["totals"]["new"]["total"] == "108.60" and Decimal(bill["rows"][0]["difference"]) == 5
    for tamper in (dict(amount="103.60"), dict(confirmed=False), dict(debit="500101"), dict(posting_date="2025-12-31")):
        with pytest.raises(FinanceError):
            preview(r, bill, **tamper)
    part = preview(r, bill)
    assert not r.list_vouchers(month=MONTH)
    with pytest.raises(FinanceError):
        save(r.commit_import, dict(part, digest="a" * 64))
    request = str(uuid4())
    result = r.commit_import(part, actor=ADMIN, request_id=request)
    assert result == r.commit_import(part, actor=ADMIN, request_id=request)
    assert not result["reviewed"]
    voucher = r.get_voucher(result["id"])
    assert Decimal(voucher["total_debit"]) == Decimal(voucher["total_credit"]) == Decimal("108.60")
    lines = voucher["lines"]
    assert [Decimal(x["credit"]) for x in lines] == list(map(Decimal, ["0", "105", "1.20", "1.80", "0.60"]))
    assert lines[0]["party_id"] != lines[1]["party_id"] == lines[2]["party_id"]
    (evidence,) = r.voucher_documents(result["id"])["sources"]
    assert evidence["label"] == f"新湘结账单 #{sid}" and "应收 108.60 元" in evidence["reference"]
    assert evidence["lines"] == [1, 2, 3, 4, 5] and number not in evidence["reference"]
    posted = r.xinxiang_statement(sid)
    assert posted["rows"][0]["vouchers"][0]["id"] == result["id"] and posted["counts"]["posted"] == 1
    assert not posted["totals"] and not r.platform_payments(MONTH)
    with pytest.raises(FinanceError):
        save(r.commit_import, part)
    with pytest.raises(FinanceError, match="新湘"):
        save(r.save_business, "charges", dict(base, amount="-101", revision=1))
    with pytest.raises(FinanceError, match="新湘"):
        save(r.save_business, "orders", dict(open_date=DAY, origin="yunda", own_no=number, provider_account=ACCOUNT))


def test_overlap_adjust_refund_cancel_and_recompute(database):
    r = new(database)
    a, b = uuid4().hex, uuid4().hex
    sid = save(r.stage_xinxiang, document(a))["id"]
    fee(r, a, "-100")
    stale = preview(r, r.xinxiang_statement(sid))
    fee(r, a, "-5")
    with pytest.raises(FinanceError):
        save(r.commit_import, stale)
    first_post = save(r.commit_import, preview(r, r.xinxiang_statement(sid)))
    other = save(r.stage_xinxiang, document(a, b, start="2026-02-01"))["id"]
    fee(r, b, "-10")
    fee(r, a, "3")
    bill = r.xinxiang_statement(other)
    assert bill["counts"] == dict(new=1, delta=1, posted=0, pending=0)
    assert bill["totals"]["new"]["total"] == "13.60" and bill["totals"]["delta"]["total"] == "-3.00"
    refund = save(r.commit_import, preview(r, bill, "delta"))
    (evidence,) = r.voucher_documents(refund["id"])["sources"]
    assert "应收调整 -3.00 元" in evidence["reference"] and evidence["lines"] == [1, 2]
    lines = r.get_voucher(refund["id"])["lines"]
    assert len(lines) == 2 and Decimal(lines[0]["credit"]) == Decimal(lines[1]["debit"]) == 3
    with pytest.raises(FinanceError, match="后续"):
        cancel(r, first_post["id"])
    save(r.commit_import, preview(r, r.xinxiang_statement(other)))
    fee(r, a, "-1.50")
    extra = save(r.commit_import, preview(r, r.xinxiang_statement(sid), "delta"))
    assert Decimal(r.get_voucher(extra["id"])["total_credit"]) == Decimal("1.5")
    assert r.xinxiang_statement(other)["counts"]["posted"] == 2
    cancel(r, extra["id"])
    cancel(r, refund["id"])
    cancel(r, first_post["id"])
    assert r.xinxiang_statement(sid)["totals"]["new"]["total"] == "107.10"
    assert r.xinxiang_statement(other)["counts"]["posted"] == 1


def test_books_history_matching_and_ordinary_conflicts(database):
    r, second = new(database), new(database)
    a, b, missing = [uuid4().hex for _ in range(3)]
    save(r.save_business, "orders", dict(open_date=DAY, origin="yunda", own_no=a, provider_account=ACCOUNT))
    order = r.daily_orders(MONTH)[0]
    save(r.save_business, "dispatch", dict(items=[dict(id=order["id"], revision=order["revision"], revenue="120")]))
    posted = save(r.commit_import, place(r, "revenue", r.daily_orders(MONTH))[0])
    fee(r, a, "-100")
    fee(r, b, "-105")
    fee(r, missing, "-200", account="wrong")
    sid = save(r.stage_xinxiang, document(a, b, missing))["id"]
    bill = r.xinxiang_statement(sid)
    assert bill["counts"]["pending"] == 2 and bill["totals"]["new"]["total"] == "108.60"
    old = next(row for row in bill["rows"] if row["number"] == a)
    assert old["order_id"] == order["id"] and old["vouchers"][0]["id"] == posted["id"]
    with pytest.raises(FinanceError):
        second.xinxiang_statement(sid)
    with pytest.raises(FinanceError):
        r.for_book(r.book_id, FinanceActor("444", "无权限")).xinxiang_statement(sid)
    foreign = second.xinxiang_statement(save(second.stage_xinxiang, document(a, b))["id"])
    assert foreign["counts"]["pending"] == 2 and all(not d["vouchers"] and not d["charges"] for d in foreign["rows"])
    assert not second.list_vouchers(month=MONTH)
    assert r.get_voucher(posted["id"])["status"] == "submitted"


def test_overlapping_concurrent_commit_and_round_once(database):
    r = new(database)
    a, b = uuid4().hex, uuid4().hex
    for number in (a, b):
        fee(r, number, "-10")
    sid = save(r.stage_xinxiang, document(a, b, weight="0.2"))["id"]
    another = save(r.stage_xinxiang, document(b, a, start="2026-02-02", weight="0.2"))["id"]
    parts = [preview(r, r.xinxiang_statement(key)) for key in (sid, another)]
    assert parts[0]["items"][0]["amount"] == "26.01"

    def post(part):
        try:
            return save(r.commit_import, part)["id"]
        except FinanceError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(v is not None for v in pool.map(post, parts)) == 1
    assert len(r.list_vouchers(month=MONTH)) == 1
    assert r.xinxiang_statement(sid)["counts"]["posted"] == 2


def pull(r, *pairs):
    source = {"source": "yunda", "account": ACCOUNT, "day": DAY}
    rows = [dict(waybill_no=number, finance_route=route) for number, route in pairs]
    captured = dict(source, rows=rows, complete=True, count=len(rows), captured_at=DAY + "T02:00:00+00:00")
    return save(r.collect_shipping, source, captured)


def test_all_excluded_then_contradictory_pull_invalidates_preview(database):
    r = new(database)
    a, b = uuid4().hex, uuid4().hex
    sid = save(r.stage_xinxiang, document(a, b))["id"]
    fee(r, a, "-105")
    bill = r.xinxiang_statement(sid)
    stale = preview(r, bill)
    result = pull(r, (a, "xinxiang"), (b, "xinxiang"))
    assert result["total"] == result["xinxiang"] == 2 and result["complete"] and result["created"] == 0
    assert not r.daily_orders(MONTH)
    conflict = pull(r, (a, "ordinary"), (b, "xinxiang"))
    assert not conflict["complete"] and conflict["pending"][0]["number"] == a
    assert r.xinxiang_statement(sid)["counts"]["pending"] == 2
    with pytest.raises(FinanceError):
        save(r.commit_import, stale)
    assert not r.list_vouchers(month=MONTH)
    pull(r, (a, "xinxiang"), (b, "xinxiang"))
    posted = save(r.commit_import, preview(r, r.xinxiang_statement(sid)))
    assert pull(r, (a, "xinxiang"), (b, "xinxiang"))["xinxiang"] == 2
    assert not r.daily_orders(MONTH)
    (link,) = r.import_history(MONTH)
    assert link["xinxiang_id"] == sid and link["id"] == posted["id"] and link["xinxiang_end"] == DAY
    assert r.xinxiang_statement(sid)["postings"][0]["total"]["total"] == "108.60"


def test_excel_requires_matching_flows_and_cannot_override_captured_owner(database):
    r = new(database)
    a, b = uuid4().hex, uuid4().hex
    doc = document(a, b)
    sid = r.stage_xinxiang(doc, origin="excel", actor=ADMIN, request_id=str(uuid4()))["id"]
    assert not r.xinxiang_statement(sid)["totals"]
    result = pull(r, (a, "ordinary"))
    assert result["created"] == 1
    for no in (a, b):
        fee(r, no, "-10")
    bill = r.xinxiang_statement(sid)
    assert bill["counts"]["pending"] == bill["counts"]["new"] == 1
    save(r.commit_import, preview(r, bill))
    with pytest.raises(FinanceError, match="新湘"):
        save(r.save_business, "orders", dict(open_date=DAY, origin="yunda", own_no=b, provider_account=ACCOUNT))
    assert r.xinxiang_statement(sid)["counts"]["posted"] == 1


def test_system_recheck_reserves_excel_first_without_second_statement(database):
    r = new(database)
    a, b = uuid4().hex, uuid4().hex
    doc = document(a, b)
    sid = r.stage_xinxiang(doc, origin="excel", actor=ADMIN, request_id=str(uuid4()))["id"]
    order = dict(open_date=DAY, origin="yunda", provider_account=ACCOUNT)
    save(r.save_business, "orders", dict(order, own_no=a))
    assert save(r.stage_xinxiang, doc) == {"id": sid, "duplicate": True, "end": DAY}
    assert len(r.xinxiang_list(MONTH)["items"]) == 1
    with pytest.raises(FinanceError, match="新湘"):
        save(r.save_business, "orders", dict(order, own_no=b))
    fee(r, a, "-105")
    fee(r, b, "-105")
    bill = r.xinxiang_statement(sid)
    assert bill["counts"]["pending"] == bill["counts"]["new"] == 1
    assert next(row for row in bill["rows"] if row["number"] == a)["order_id"]
    assert bill["totals"]["new"]["total"] == "108.60"


def test_late_matching_rounds_whole_statement_once_and_adjusts_by_original(database):
    r = new(database)
    a, b = uuid4().hex, uuid4().hex
    sid = save(r.stage_xinxiang, document(a, b, weight="0.2"))["id"]
    fee(r, a, "-10")
    base = save(r.commit_import, preview(r, r.xinxiang_statement(sid)))
    fee(r, b, "-10")
    bill = r.xinxiang_statement(sid)
    assert bill["totals"]["new"]["total"] == "13.00"
    later = save(r.commit_import, preview(r, bill))
    assert sum(Decimal(p["amount"]) for p in r.import_history(MONTH)) == Decimal("26.01")
    with pytest.raises(FinanceError, match="分批"):
        cancel(r, base["id"])
    fee(r, a, "3")
    fee(r, b, "-1")
    bill = r.xinxiang_statement(sid)
    groups = bill["totals"]
    assert set(groups) == {f"delta-{base['id']}", f"delta-{later['id']}"}
    part = preview(r, bill, f"delta-{base['id']}")
    assert part["items"][0]["amount"] == "-3.00"
    save(r.commit_import, part)
    updated = r.xinxiang_statement(sid)
    assert updated["totals"]["delta"]["total"] == "1.00"
    assert updated["counts"]["posted"] == updated["counts"]["delta"] == 1


def test_fractional_supplements_and_refunds_round_against_original_period(database):
    r = new(database)
    a, b = uuid4().hex, uuid4().hex
    sid = save(r.stage_xinxiang, document(a, b, weight="0.2"))["id"]
    other = save(r.stage_xinxiang, document(a, start="2026-02-01", weight="0.2"))["id"]
    fee(r, a, "-10")
    base = save(r.commit_import, preview(r, r.xinxiang_statement(sid)))
    # 13.006 -> 13.01. Another half-cent gives 13.011, still 13.01, even on a later overlapping sheet.
    fee(r, a, "-0.005")
    assert r.xinxiang_statement(other)["totals"]["delta"]["total"] == "0.00"
    with pytest.raises(FinanceError, match="金额为零"):
        preview(r, r.xinxiang_statement(sid), "delta")
    fee(r, a, "-0.010")
    adjustment = save(r.commit_import, preview(r, r.xinxiang_statement(other), "delta"))
    assert Decimal(r.get_voucher(adjustment["id"])["lines"][0]["debit"]) == Decimal("0.01")
    # Half cent ties apply to the cumulative receivable (13.015), not a negative isolated adjustment.
    fee(r, a, "0.006")
    assert r.xinxiang_statement(sid)["totals"]["delta"]["total"] == "0.00"
    fee(r, a, "0.005")
    refund = save(r.commit_import, preview(r, r.xinxiang_statement(sid), "delta"))
    assert Decimal(r.get_voucher(refund["id"])["lines"][0]["credit"]) == Decimal("0.01")
    fee(r, b, "-10")
    # 13.010 + 13.006 = 26.016. A later match carries the preceding net adjustment only once.
    bill = r.xinxiang_statement(sid)
    assert bill["totals"]["new"]["total"] == "13.01"
    last = save(r.commit_import, preview(r, bill))
    assert sum(Decimal(row["amount"]) for row in r.import_history(MONTH)) == Decimal("26.02")
    with pytest.raises(FinanceError, match="后续"):
        cancel(r, refund["id"])
    for result in (last, refund, adjustment, base):
        cancel(r, result["id"])
    assert r.xinxiang_statement(sid)["totals"]["new"]["total"] == "26.02"


def test_closed_period_changed_flow_and_refund_only(database):
    r = new(database)
    a = uuid4().hex
    sid = save(r.stage_xinxiang, document(a))["id"]
    fee(r, a, "2")
    assert "退款大于" in r.xinxiang_statement(sid)["rows"][0]["reason"]
    fee(r, a, "-102")
    stale = preview(r, r.xinxiang_statement(sid))
    fee(r, a, "1")
    fee(r, a, "-1")
    with pytest.raises(FinanceError, match="变化"):
        save(r.commit_import, stale)
    bill = r.xinxiang_statement(sid)
    good = preview(r, bill)
    with database._connection() as conn, conn.cursor() as cursor:
        cursor.execute("INSERT INTO finance_periods(book_id,period_month,status) VALUES(%s,%s,'closed')",
                       (r.book_id, MONTH))
        assert cursor.rowcount == 1
        conn.commit()
    with pytest.raises(FinanceError, match="结账"):
        save(r.commit_import, good)
    assert not r.list_vouchers(month=MONTH)
    save(r.commit_import, preview(r, bill, posting_date="2026-03-01"))
    assert len(r.list_vouchers(month="2026-03")) == 1


def test_matched_zero_is_distinct_from_missing_and_no_commission_account_required(database):
    r = new(database)
    a, b = uuid4().hex, uuid4().hex
    sid = save(r.stage_xinxiang, document(a, b, weight="0"))["id"]
    fee(r, a, "0")
    bill = r.xinxiang_statement(sid)
    amounts = {row["number"]: row["actual"] for row in bill["rows"]}
    assert Decimal(amounts[a]) == 0 and amounts[b] is None
    assert bill["totals"]["new"]["total"] == "3.00"
    with pytest.raises(FinanceError, match="平台往来"):
        preview(r, bill, commission="", platform_party_id=None)
    result = save(r.commit_import, preview(r, bill, commission=""))
    assert len(r.get_voucher(result["id"])["lines"]) == 3


def test_cross_book_excel_commit_serializes_with_ordinary_registration(database):
    from threading import Barrier

    ledger, other = new(database), new(database)
    number = uuid4().hex
    fee(ledger, number, "-105")
    sid = ledger.stage_xinxiang(document(number), origin="excel", actor=ADMIN, request_id=str(uuid4()))["id"]
    part = preview(ledger, ledger.xinxiang_statement(sid))
    ready = Barrier(2, timeout=15)

    def compete(action):
        ready.wait()
        try:
            if action == "ordinary":
                save(other.save_business, "orders",
                     dict(open_date=DAY, origin="yunda", own_no=number, provider_account=ACCOUNT))
            else:
                save(ledger.commit_import, part)
        except FinanceError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(compete, ("ordinary", "xinxiang")))
    assert sum(outcomes) == 1
    orders = other.daily_orders(MONTH)
    vouchers = ledger.list_vouchers(month=MONTH)
    assert [bool(orders), bool(vouchers)] == outcomes
    (item,) = ledger.xinxiang_statement(sid)["rows"]
    assert item["status"] == ("pending" if orders else "posted")
    assert "order_id" not in item
    assert not other.list_vouchers(month=MONTH)


def test_assignment_and_accounting_permissions_are_distinct(database):
    r = new(database)
    number = uuid4().hex
    with r._transaction(write=True) as c:
        c.execute("INSERT INTO finance_book_members(book_id,user_id,role_code,can_assign) "
                  "VALUES(%s,41,'accountant',0),(%s,42,'reader',0)", (r.book_id, r.book_id))
    accountant = FinanceActor("41", "测试会计")
    reader = FinanceActor("42", "测试只读")
    for actor in (accountant, reader):
        restricted = r.for_book(r.book_id, actor, capability="assign")
        with pytest.raises(FinanceError):
            restricted.stage_xinxiang(document(number), actor=actor, request_id=str(uuid4()))
        with pytest.raises(FinanceError):
            restricted.xinxiang_accounts()
    assert not r.xinxiang_list(MONTH)["items"]
    sid = save(r.stage_xinxiang, document(number))["id"]
    fee(r, number, "-105")
    bill = r.for_book(r.book_id, reader).xinxiang_statement(sid)
    part = preview(r.for_book(r.book_id, accountant), bill)
    with pytest.raises(FinanceError):
        r.for_book(r.book_id, reader).commit_import(part, actor=reader, request_id=str(uuid4()))
    assert not r.list_vouchers(month=MONTH)
    r.for_book(r.book_id, accountant).commit_import(part, actor=accountant, request_id=str(uuid4()))
    assert r.xinxiang_statement(sid)["counts"]["posted"] == 1


def trade(number, serial, cost, *, day=DAY, **changes):
    return {"shipment_id": number, "serial_no": serial, "trade_time": day + " 14:08:23",
            "trade_type_name": "退款" if Decimal(cost) < 0 else "扣款", "setlm_exp": cost,
            "project_parent_name": "测试运费", "project_sub_name": "", **changes}


def sync_start(r, sid):
    job = str(uuid4())
    assert r.refresh_xinxiang(sid, job=job, actor=ADMIN, request_id=str(uuid4()))["sync"]["job"] == job
    return job


def sync_finish(r, sid, job, rows):
    r.finish_xinxiang(sid, job=job, actor=ADMIN, rows=rows, fetched_at=DAY + " 14:09:00")
    return r.xinxiang_statement(sid)


def test_automatic_match_split_transaction_replay_failure_and_late_refund(database):
    r = new(database)
    a, b, missing = "0001A", "0002B", "0003C"
    doc = document(a, b, missing)
    job, req = str(uuid4()), str(uuid4())
    start = r.stage_xinxiang(doc, job=job, actor=ADMIN, request_id=req)
    sid = start["id"]
    assert r.xinxiang_sync_status(sid) == {"id": sid, "sync": {"status": "running"}}
    assert r.stage_xinxiang(doc, job=str(uuid4()), actor=ADMIN, request_id=req) == start
    assert r.refresh_xinxiang(sid, job=str(uuid4()), actor=ADMIN, request_id=str(uuid4()))["sync"]["job"] == job
    assert r.xinxiang_pull_scope(sid, job) == (ACCOUNT, [a, b, missing])
    assert not r.xinxiang_statement(sid)["totals"]
    series = uuid4().hex
    rows = [trade(a, series, "100", trade_amount="130"), trade(b, series, "30", trade_amount="130"),
            trade(a, uuid4().hex, "6.00"), trade(a, uuid4().hex, "-1.00", day="2026-02-14")]
    bill = sync_finish(r, sid, job, rows)
    assert bill["counts"] == {"new": 2, "delta": 0, "posted": 0, "pending": 1}
    assert [Decimal(line["actual"]) if line["actual"] else None for line in bill["rows"]] == [105, 30, None]
    assert bill["sync"]["matched"] == 2 and bill["sync"]["added"] == bill["sync"]["transactions"] == 4
    assert "checks" not in bill["sync"] and "job" not in bill["sync"]
    assert bill["totals"]["new"]["total"] == "142.20"
    assert not r.list_vouchers(month=MONTH)
    with pytest.raises(FinanceError, match="重复归集"):
        fee(r, a, "-130", line_key=series)
    old = preview(r, bill)
    again = sync_start(r, sid)
    with pytest.raises(FinanceError):
        save(r.commit_import, old)
    r.finish_xinxiang(sid, job=again, actor=ADMIN, error="韵达查询失败")
    failed = r.xinxiang_statement(sid)
    assert not failed["totals"] and all(row["actual"] is None for row in failed["rows"])
    assert failed["sync"]["status"] == "failed" and not r.list_vouchers(month=MONTH)
    bill = sync_finish(r, sid, sync_start(r, sid), rows)
    assert bill["sync"]["added"] == 0
    save(r.commit_import, preview(r, bill))
    refund = trade(a, uuid4().hex, "-2", day="2026-03-01")
    after = sync_finish(r, sid, sync_start(r, sid), rows + [refund])
    assert after["counts"] == {"new": 0, "delta": 1, "posted": 1, "pending": 1}
    assert after["totals"]["delta"]["total"] == "-2.00" and after["sync"]["added"] == 1
    assert len(r.list_vouchers(month=MONTH)) == 1


def test_auto_match_manual_cross_book_conflict_and_late_change(database):
    r, other = new(database), new(database)
    a, b, c, d = [uuid4().hex for _ in range(4)]
    ids = [uuid4().hex for _ in range(4)]
    fee(r, a, "-10", line_key=ids[0], label="曾手工录入")
    fee(r, b, "-20", line_key=ids[1])
    fee(other, c, "-30", line_key=ids[2])
    sid = save(r.stage_xinxiang, document(a, b, c, d))["id"]
    job = sync_start(r, sid)
    assert r.xinxiang_pull_scope(sid, job) == (ACCOUNT, sorted([a, b, d]))
    with pytest.raises(FinanceError):
        other.xinxiang_pull_scope(sid, job)
    rows = [trade(a, ids[0], 10), trade(b, ids[1], 21), trade(d, ids[3], 0)]
    bill = sync_finish(r, sid, job, rows)
    indexed = {line["number"]: line for line in bill["rows"]}
    assert bill["sync"]["added"] == 1 and bill["sync"]["matched"] == 2
    assert len(indexed[a]["charges"]) == 1 and indexed[a]["charges"][0]["line_key"] == ids[0]
    assert "不一致" in indexed[b]["reason"] and indexed[b]["actual"] is None
    assert "账套" in indexed[c]["reason"] and indexed[c]["charges"] == []
    assert Decimal(indexed[d]["actual"]) == 0
    fee(r, a, "-8")
    assert "变化" in next(line for line in r.xinxiang_statement(sid)["rows"] if line["number"] == a)["reason"]


def test_auto_match_bad_read_does_not_commit_partial_or_stale_rows(database):
    r = new(database)
    number = uuid4().hex
    sid = save(r.stage_xinxiang, document(number))["id"]
    job = sync_start(r, sid)
    entry = trade(number, uuid4().hex, 12)
    for invalid in (entry, dict(entry, shipment_id="UNRELATED"), dict(entry, serial_no="")):
        with pytest.raises((FinanceError, ValueError)):
            sync_finish(r, sid, job, [entry, invalid])
        assert not r.xinxiang_statement(sid)["rows"][0]["charges"]
    r.finish_xinxiang(sid, actor=ADMIN, job=job, error="读取失败")
    new_job = sync_start(r, sid)
    # Replaying an earlier response cannot finish a new job or add a row.
    assert r.finish_xinxiang(sid, actor=ADMIN, job=job, rows=[entry])["sync"]["status"] == "failed"
    assert r.xinxiang_sync_status(sid)["sync"] == {"status": "running"}
    assert not sync_finish(r, sid, new_job, [])["totals"]


def test_auto_bad_amount_blocks_whole_ticket_only(database):
    r = new(database)
    codes = [uuid4().hex for _ in range(5)]
    sid = save(r.stage_xinxiang, document(*codes))["id"]
    malformed = [{"setlm_exp": "3.55555"}, {"trade_type_name": "退款"}, {"trade_time": ""},
                 {"setlm_exp": None, "trade_amount": "310"}]
    rows = [trade(n, uuid4().hex, "105") for n in codes]
    rows += [trade(n, uuid4().hex, "3", **bad) for n, bad in zip(codes, malformed)]
    bill = sync_finish(r, sid, sync_start(r, sid), rows)
    assert bill["counts"]["pending"] == 4 and bill["sync"]["matched"] == bill["sync"]["added"] == 1
    assert bill["totals"]["new"]["total"] == "108.60"
    assert all(not row["charges"] for row in bill["rows"] if row["number"] != codes[-1])


def test_auto_match_two_books_cannot_claim_the_same_charge(database):
    left, right = new(database), new(database)
    number = uuid4().hex
    trades = [trade(number, uuid4().hex, "105")]
    plans = []
    for repo in (left, right):
        sid = save(repo.stage_xinxiang, document(number))["id"]
        job = sync_start(repo, sid)
        assert repo.xinxiang_pull_scope(sid, job) == (ACCOUNT, [number])
        plans.append((repo, sid, job, trades))
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(sync_finish, *plan) for plan in plans]
        bills = [future.result(timeout=15) for future in futures]
    assert sorted(b["sync"]["added"] for b in bills) == [0, 1]
    assert sorted(b["counts"]["new"] for b in bills) == [0, 1]
    rejected = next(b for b in bills if not b["totals"])
    assert rejected["rows"][0]["charges"] == [] and "账套" in rejected["rows"][0]["reason"]


def test_auto_match_large_statement_keeps_zeroes_and_rolls_up_exactly_once(database):
    r = new(database)
    numbers = ["00" + str(n).zfill(7) for n in range(501)]
    sid = save(r.stage_xinxiang, document(*numbers))["id"]
    debits = [trade(n, "DEBIT-" + n, "100.0001") for n in numbers]
    refunds = [trade(n, "REFUND-" + n, "-0.0001", day="2026-03-01") for n in numbers]
    bill = sync_finish(r, sid, sync_start(r, sid), debits + refunds)
    assert bill["counts"]["new"] == 501 and bill["sync"]["added"] == 1002
    assert all(Decimal(d["actual"]) == 100 and len(d["charges"]) == 2 for d in bill["rows"])
    assert Decimal(bill["totals"]["new"]["total"]) == Decimal("103.60") * 501
    refreshed = sync_finish(r, sid, sync_start(r, sid), refunds + debits)
    assert refreshed["sync"]["added"] == 0 and refreshed["totals"] == bill["totals"]
    assert not r.list_vouchers(month=MONTH)
