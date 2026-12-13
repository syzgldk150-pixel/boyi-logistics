"""Books, allocation, review and posting in a real migrated loopback database."""

import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from uuid import uuid4

import pytest

from shared.finance import FinanceActor, FinanceError, FinanceRepository
from tests.test_finance_gl_mysql import database, require_loopback, voucher  # noqa: F401
from tests.test_finance_waybill_posting_mysql import waybills, edit  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")
ADMIN = FinanceActor("7", "测试", True)
USER = FinanceActor("8", "测试出纳")


def save(method, *args):
    return method(*args, actor=ADMIN, request_id=str(uuid4()))


def new(database, start="2026-01"):  # noqa: F811
    repo = FinanceRepository(database._connection)
    book = save(repo.manage_book, {"company": uuid4().hex, "start_month": start})
    return repo.for_book(book["id"], ADMIN)


def first(r, table, test):
    return r._read(lambda c: (c.execute(f"SELECT id FROM {table} WHERE {test}"), c.fetchone()["id"])[1])


def place(r, kind, rows, merge=False):
    party = first(r, "finance_parties", "name='寄付散客'")
    debit, credit = {"revenue": ("112203", "500101"), "cost": ("540101", "220202"), "cash": (None, None)}[kind]
    data = {
        "kind": kind,
        "merge": merge,
        "items": [
            {"id": row["id"], "revision": row["revision"], "party_id": party, "debit": debit, "credit": credit}
            for row in rows
        ],
    }
    return r.preview_import(data)


def test_books_and_scope(database):  # noqa: F811
    a, b = new(database, None), new(database)
    assert a.get_settings()["start_month"] is None
    assert not a.get_settings()["start_month_locked"]
    save(a.update_settings, {"expected_revision": 1, "start_month": "2026-01"})
    for ledger, amount in ((a, "15"), (b, "18")):
        posted = save(ledger.create_draft, dict(voucher(("1001", amount, ""), ("500101", "", amount)), post=True))
        assert posted["voucher_no"] == "记-2026-10-0001"
    with pytest.raises(FinanceError):
        a.get_voucher(posted["id"])
    with pytest.raises(FinanceError):
        a.for_book(a.book_id, USER).trial_balance("2026-10")
    assert a.get_settings()["start_month_locked"]
    with pytest.raises(FinanceError):
        save(a.update_settings, {"expected_revision": 2, "start_month": "2025-12"})
    save(a.manage_book, {"action": "archive", "id": a.book_id, "revision": 1})
    assert a.trial_balance("2026-10")["rows"]
    with pytest.raises(FinanceError):
        save(a.create_draft, voucher(("1001", "10", ""), ("500101", "", "10")))


def test_daily_employee_and_bank(database):  # noqa: F811
    r = new(database)
    order = {"own_no": "000123", "channel": "line", "open_date": "2026-01-02", "cost": "80", "revenue": "150"}
    saved = save(r.save_business, "orders", order)
    assert save(r.save_business, "orders", order)["duplicates"] == 1
    oid = saved["rows"][0]["id"]
    assert not r.daily_orders("2026-01")[0]["margin"]
    save(r.save_business, "confirm", {"id": oid, "revision": 1, "revenue": "150", "cost": "80"})
    rows = r.daily_orders("2026-01")
    assert Decimal(rows[0]["margin"]) == 70
    for k in ("revenue", "cost"):
        part = place(r, k, rows)[0]

        def submit():
            try:
                return save(r.commit_import, part)["id"]
            except FinanceError as exc:
                assert exc.code == "SOURCE_POSTED"
                return None

        with ThreadPoolExecutor(2) as pool:
            assert sum(bool(v) for v in pool.map(lambda _: submit(), range(2))) == 1
    category = first(r, "finance_cash_categories", "name='收运费'")
    party = first(r, "finance_parties", "name='寄付散客'")
    save(
        r.save_registration,
        {
            "posting_date": "2026-01-02",
            "account_code": "1001",
            "amount": "150",
            "direction": "in",
            "category_id": category,
            "party_id": party,
            "summary": "收运费",
            "waybill_no": "000123",
        },
    )
    assert len(r.import_history("2026-01")) == 2
    save(r.commit_import, place(r, "cash", r.cash_registrations("2026-01"))[0])
    assert len(r.import_history("2026-01")) == 3

    def check(c):
        c.execute("SELECT account_code,SUM(credit-debit) net FROM finance_gl_entries GROUP BY account_code")
        return {x["account_code"]: x["net"] for x in c.fetchall()}

    actual = r._read(check)
    assert (actual["112203"], actual["500101"], actual["540101"], actual["1001"]) == (0, 150, -80, -150)
    with pytest.raises(FinanceError):
        save(r.save_business, "assignments", {"items": [{"id": oid, "revision": 2}], "target": None})


def test_platform_charge_digest_and_merge(database):  # noqa: F811
    r = new(database)
    order = {
        "own_no": "000124",
        "channel": "best",
        "open_date": "2026-01-03",
        "provider_account": "test",
        "downstream": "X1",
    }
    save(r.save_business, "orders", order)
    sample = {"provider": "best", "account": "test", "waybill": "X1", "business_date": "2026-02-01", "label": "费用"}
    save(
        r.save_business,
        "charges",
        {"rows": [dict(sample, line_key=str(i), amount=v) for i, v in enumerate(["-60", "-10", "-12", "2"])]},
    )
    row = r.daily_orders("2026-01")[0]
    save(
        r.save_business,
        "confirm",
        {
            "id": row["id"],
            "revision": 1,
            "selected": [x["id"] for x in row["charges"]],
            "charge_digest": row["current_digest"],
        },
    )
    row = r.daily_orders("2026-01")[0]
    assert Decimal(row["cost"]) == 80 and row["margin"] is None
    part = place(r, "cost", [row])[0]
    save(r.save_business, "charges", dict(sample, line_key="additional", amount="-1"))
    with pytest.raises(FinanceError):
        save(r.commit_import, part)
    assert r.daily_orders("2026-01")[0]["cost"] is None
    save(
        r.save_business,
        "orders",
        {"rows": [{"own_no": f"B{i}", "open_date": "2026-01-04", "channel": "line"} for i in range(101)]},
    )
    for item in r.daily_orders("2026-01")[1:]:
        save(r.save_business, "confirm", {"id": item["id"], "revision": 1, "revenue": "1.1234"})
    parts = place(r, "revenue", r.daily_orders("2026-01")[1:], True)
    assert [len(x["voucher"]["lines"]) for x in parts] == [200, 2]
    for p in parts:
        save(r.commit_import, dict(p, merge=True))
    assert sum(Decimal(r["amount"]) for r in r.import_history("2026-01")) == Decimal("113.4634")


def test_console_book_http(database):  # noqa: F811
    import json
    import threading
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen
    from console.app import ConsoleHTTPServer, LocalDocFlowApp
    from console.routes import finance
    from shared.finance.xlsx import read_xlsx_rows

    a, b = new(database), new(database)
    app = LocalDocFlowApp.__new__(LocalDocFlowApp)
    app._finance_ledger_repository = FinanceRepository(database._connection)
    app.routes = finance
    with a._transaction(global_access=True) as c:
        c.execute(
            "INSERT INTO finance_book_members(book_id,user_id,role_code) VALUES(%s,8,'clerk'),(%s,9,'accountant'),(%s,10,'cashier'),(%s,11,'reader')",
            (a.book_id,) * 4,
        )
    app._authenticated_user_from_request = lambda h: {
        "id": int(h.headers["X-Test-Id"]),
        "access_permissions": ["finance:view", "finance:operate"],
    }
    session = app._authenticated_user_from_request

    def authenticate(handler):
        user = session(handler)
        app._set_current_admin_user(handler, user)
        return user

    app._authenticated_user_from_request = authenticate
    with ConsoleHTTPServer(("127.0.0.1", 0), app._build_handler()) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"

        def request(path, uid=9, book=a.book_id, body=None):
            headers = {"X-Test-Id": str(uid), "Origin": base}
            if book:
                headers["X-Finance-Book"] = str(book)
            payload = None
            if body is not None:
                rid = str(uuid4())
                headers.update({"Content-Type": "application/json", "X-Browser-Request-UUID": rid})
                payload = json.dumps(dict(body, request_id=rid)).encode()
            with urlopen(Request(base + "/finance/" + path, headers=headers, data=payload), timeout=10) as response:
                if "spreadsheetml" in response.headers["Content-Type"]:
                    return read_xlsx_rows(response.read())
                return json.load(response)["data"]

        try:
            assert [r["id"] for r in request("books", book=None)] == [a.book_id]
            for book, status, path in [
                (None, 400, "accounts"),
                (b.book_id, 403, "accounts"),
                (a.book_id, 400, f"accounts?book_id={b.book_id}"),
            ]:
                with pytest.raises(HTTPError) as refused:
                    request(path, book=book)
                assert refused.value.code == status
            order = {"open_date": "2026-01-12", "own_no": "000770", "channel": "line", "customer": "测试客户"}
            for path in (
                "exports/assets.xlsx?month=2026-01",
                "exports/asset-report.xlsx?month=2026-01",
                "exports/asset-template.xlsx",
            ):
                with pytest.raises(HTTPError) as refused:
                    request(path, uid=11)
                assert refused.value.code == 403
            with pytest.raises(HTTPError) as refused:
                request("cash-registrations", body={"reason": "不能以退回权限新增流水"})
            assert refused.value.code == 403
            workbook = {"file_hash": "b" * 64, "rows": [order]}
            result = request("business/orders", uid=8, body=workbook)
            with pytest.raises(HTTPError) as repeated:
                request("business/orders", uid=8, body=workbook)
            assert repeated.value.code == 400
            assert len(a.daily_orders("2026-01")) == 1
            assert (
                len(request("business/export?month=2026-01&kind=daily&search=077&channel=line&status=revenue", uid=11))
                == 2
            )
            assert len(request("business/export?month=2026-01&kind=daily&channel=best", uid=11)) == 1
            item = {"id": result["rows"][0]["id"], "revision": 1, "revenue": "150.1234"}
            for uid in [8, 10, 11]:
                with pytest.raises(HTTPError) as refused:
                    request("business/batch", uid=uid, body={"items": [item]})
                assert refused.value.code == 403
            assert request("business/batch", body={"items": [item]})["count"] == 1
            assert len(request("business/export?month=2026-01&kind=daily&status=revenue", uid=11)) == 1
            data = request("business/export?month=2026-01&kind=daily", uid=11)
            assert data[1][1] == "000770" and data[1][4] == "测试客户" and data[1][6] == "150.1234"
            assert not b.daily_orders("2026-01")
        finally:
            server.shutdown()
            thread.join(timeout=5)


def test_multiday_payment_and_refund(database):  # noqa: F811
    r = new(database)
    order = {
        "own_no": "T006",
        "channel": "yunda",
        "open_date": "2026-01-31",
        "provider_account": "site",
        "downstream": "Y1",
    }
    save(r.save_business, "orders", order)
    fee = {"provider": "yunda", "account": "site", "waybill": "Y1", "label": "运费"}
    save(
        r.save_business,
        "charges",
        {
            "rows": [
                dict(fee, line_key="Y01", amount="-81", business_date="2026-02-01"),
                dict(fee, line_key="Y02", amount="1", business_date="2026-02-02"),
            ]
        },
    )
    row = r.daily_orders("2026-01")[0]
    save(
        r.save_business,
        "confirm",
        {
            "id": row["id"],
            "revision": 1,
            "selected": [x["id"] for x in row["charges"]],
            "charge_digest": row["current_digest"],
        },
    )
    save(r.commit_import, place(r, "cost", r.daily_orders("2026-01"))[0])
    assert not r.platform_payments("2026-01")
    pending = r.platform_payments("2026-02")
    assert [x["refund"] for x in pending] == [False, True]
    payments = r.preview_import(
        {
            "kind": "platform",
            "merge": True,
            "items": [
                dict(id=x["id"], revision=x["revision"], debit=x["payable"], credit="1001", party_id=x["party_id"])
                for x in pending
            ],
        }
    )
    assert len(payments) == 2
    for part in payments:
        save(r.commit_import, part)
    assert not r.platform_payments("2026-02")
    with pytest.raises(FinanceError):
        save(r.commit_import, payments[1])

    def check(c):
        c.execute("SELECT account_code,SUM(credit-debit) net FROM finance_gl_entries GROUP BY account_code")
        return {x["account_code"]: x["net"] for x in c.fetchall()}

    actual = r._read(check)
    assert (actual["220202"], actual["540101"], actual["1001"]) == (0, -80, 80)


def test_collect_rechecks_source_and_prevents_missing_income(database, waybills):  # noqa: F811
    r = new(database)
    boyi = waybills("BY123456", freight_fee="150", transfer_fee="80")
    result = save(r.save_business, "collect", {"date": "2026-10-05"})
    assert result["created"] == 1 and not result["conflicts"]
    row = r.daily_orders("2026-10", unassigned=True)[0]
    assert (row["raw"]["revenue"], row["raw"]["cost"]) == ("150", "80")
    assert row["revenue"] is None and row["cost"] is None
    status = r.period_status("2026-10")
    note = next(x for x in status["checks"] if x["key"] == "unassigned_orders")
    assert not note["blocking"]
    save(
        r.save_business, "assignments", {"items": [{"id": row["id"], "revision": row["revision"]}], "target": r.book_id}
    )
    row = r.daily_orders("2026-10")[0]
    with pytest.raises(FinanceError):
        save(r.save_business, "batch", {"items": [{"id": row["id"], "revision": row["revision"], "revenue": ""}]})
    save(r.save_business, "confirm", {"id": row["id"], "revision": row["revision"], "revenue": "150"})
    row = r.daily_orders("2026-10")[0]
    part = place(r, "revenue", [row])[0]
    edit(database, boyi, freight_fee="180")
    with pytest.raises(FinanceError):
        save(r.commit_import, part)
    assert r.daily_orders("2026-10")[0]["can_refresh"]
    save(r.save_business, "refresh", {"id": row["id"], "revision": row["revision"]})
    after = r.daily_orders("2026-10")[0]
    assert not after["issue"] and after["revenue"] is None and after["raw"]["revenue"] == "180"
    assert r.order_changes(row["id"])[0]["action"] == "refresh"
