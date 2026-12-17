"""接货费用在隔离 MySQL 的业务、财务和司机对账回归。"""

import os
from decimal import Decimal
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor

import pytest

from shared.finance import FinanceError
from shared.finance.driver_pickups import driver_pickup_rows
from shared.finance.driver_finance import driver_sources
from tests.test_finance_books_mysql import ADMIN, USER, new, save
from tests.test_finance_gl_mysql import database, require_loopback  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")


def _driver(database, role="both"):
    with database._connection() as con, con.cursor() as c:
        c.execute(
            "INSERT INTO finance_delivery_drivers (name,service_role,created_by) VALUES(%s,%s,'test')",
            (uuid4().hex, role),
        )
        key = c.lastrowid
        con.commit()
    return key


def _draft(r, did, ref="示例趟次", amount="22.01"):
    return save(
        r.change_pickup,
        "create",
        dict(driver_id=did, business_date="2026-01-03", fee_name="接货费", reference=ref, amount=amount),
    )


def _order(r):
    order = {"own_no": uuid4().hex, "channel": "line", "open_date": "2026-01-03", "cost": "18", "revenue": "80"}
    key = save(r.save_business, "orders", order)["rows"][0]["id"]
    save(r.save_business, "confirm", dict(id=key, revision=1, cost="18", revenue="80"))
    return r.pickup_orders(order["own_no"])[0]


def _request(bill, ref):
    return dict(
        id=bill["id"],
        revision=bill["revision"],
        amount=bill["payable_total"],
        payment_date="2026-02-04",
        account_code="1001",
        reference=ref,
        attachment="附件编号示例一",
    )


def test_driver_costs_and_book_ownership(database):  # noqa: F811
    r, b = new(database), new(database)
    did = _driver(database)
    draft = _draft(r, did)
    with pytest.raises(FinanceError):
        _draft(r, did)
    with pytest.raises(FinanceError):
        _draft(r, _driver(database, "delivery"))
    with pytest.raises(FinanceError):
        save(b.change_pickup, "confirm", draft)
    with pytest.raises(FinanceError):
        r.for_book(r.book_id, USER).driver_pickups("2026-01")
    first = save(r.change_pickup, "confirm", draft)
    second = save(r.change_pickup, "confirm", _draft(r, did, "示例二", "2.03"))
    other = save(r.change_pickup, "confirm", _draft(r, _driver(database)))
    with pytest.raises(FinanceError):
        save(r.change_pickup, "settle", dict(items=[first, other], amount="44.02", settlement_date="2026-01-06"))
    a, bad = _order(r), _order(b)
    with pytest.raises(FinanceError):
        save(r.change_pickup, "allocate", {**first, "items": [dict(bad, amount="22.01")]})
    with pytest.raises(FinanceError):
        save(r.change_pickup, "allocate", {**first, "items": [dict(a, amount="22.02")]})
    allocated = save(r.change_pickup, "allocate", {**first, "items": [dict(a, amount="22.01")]})
    detail = r.daily_orders("2026-01")[0]
    assert [Decimal(detail[k]) for k in ("cost", "pickup_cost", "total_cost", "margin")] == [
        18,
        Decimal("22.01"),
        Decimal("40.01"),
        Decimal("39.99"),
    ]
    with pytest.raises(FinanceError):
        save(r.change_pickup, "void", allocated)
    with pytest.raises(FinanceError):
        save(r.save_business, "assignments", dict(items=[a], target=b.book_id))
    with pytest.raises(FinanceError):
        save(r.save_business, "link", dict(**a, other_id=_order(r)["id"], other_revision=2))
    data = dict(items=[allocated, second], amount="24.04", settlement_date="2026-01-06")

    def settle():
        try:
            return save(r.change_pickup, "settle", data)
        except FinanceError:
            return None

    with ThreadPoolExecutor(2) as pool:
        attempts = list(pool.map(lambda _: settle(), range(2)))
    assert sum(bool(v) for v in attempts) == 1
    assert r.driver_pickups("2026-01")["rows"][-1]["status"] == "settled"


def test_prepayment_and_driver_statement(database):  # noqa: F811
    r = new(database)
    did = _driver(database)
    first = save(r.change_pickup, "confirm", _draft(r, did))
    bill = save(r.change_pickup, "settle", dict(items=[first], amount="22.01", settlement_date="2026-01-31"))
    payload = _request(bill, "示例回单")
    for bad in (dict(payload, amount="22"), dict(payload, payment_date="2026-01-30"), dict(payload, reference="")):
        with pytest.raises(FinanceError):
            save(r.change_pickup, "pay", bad)
    request_id = str(uuid4())
    result = r.change_pickup("pay", payload, actor=ADMIN, request_id=request_id)
    assert r.change_pickup("pay", payload, actor=ADMIN, request_id=request_id) == result
    with pytest.raises(FinanceError):
        save(r.change_pickup, "pay", payload)
    row = r.driver_pickups("2026-01")["rows"][0]
    assert row["status"] == "paid" and not row["allocated_at"]
    sources = r._read(lambda c: driver_sources(c, "pickup", month="2026-02"))
    assert len(sources) == 1 and sources[0]["waiting"] == 1 and sources[0]["amount"] == Decimal("22.01")
    assert sources[0]["reference"] == "示例回单" and sources[0]["account_code"] == "1001"
    assert not r._read(lambda c: driver_sources(c, "pickup", month="2026-01"))
    orders = [_order(r), _order(r)]
    data = {**row, "items": [dict(o, amount=v) for o, v in zip(orders, ["2.01", "20.00"])]}
    save(r.change_pickup, "allocate", data)
    with pytest.raises(FinanceError):
        save(r.change_pickup, "allocate", data)
    sources = r._read(lambda c: driver_sources(c, "pickup", key=result["payment_id"]))
    assert len(sources) == 1 and sources[0]["waiting"] == 0 and sources[0]["amount"] == Decimal("22.01")
    assert sum(Decimal(x["pickup_cost"]) for x in r.daily_orders("2026-01")) == Decimal("22.01")
    with database._connection() as con, con.cursor() as c:
        rows = driver_pickup_rows(c, did, "2026-01-01", "2026-01-31")
    assert len(rows) == 1 and rows[0]["amount"] == Decimal("22.01")
    assert {o["own_no"] for o in orders} == set(rows[0]["waybill_nos"])
    assert str(rows[0]["payment_date"]) == "2026-02-04"
    second = save(r.change_pickup, "confirm", _draft(r, did, "示例二"))
    repeat = save(r.change_pickup, "settle", dict(items=[second], amount="22.01", settlement_date="2026-02-01"))
    with pytest.raises(FinanceError):
        save(r.change_pickup, "pay", _request(repeat, "示例回单"))


def test_payment_then_post_and_reclassify_to_two_orders(database):  # noqa: F811
    r = new(database)
    did = _driver(database)
    draft = _draft(r, did)
    confirmed = save(r.change_pickup, "confirm", draft)
    bill = save(r.change_pickup, "settle", dict(items=[confirmed], amount="22.01", settlement_date="2026-01-31"))
    saved = save(r.change_pickup, "pay", _request(bill, "付款凭单"))
    source = dict(id=saved["payment_id"], revision=1, debit="224199", credit="1001")
    pending = dict(kind="pickup", items=[source])
    with pytest.raises(FinanceError):
        r.preview_import(dict(kind="pickup", items=[dict(source, debit="540101")]))
    prepayment = r.preview_import(pending)[0]
    save(r.commit_import, prepayment)
    with pytest.raises(FinanceError):
        save(r.commit_import, prepayment)
    ticket = r.driver_pickups("2026-01")["rows"][0]
    targets = [_order(r), _order(r)]
    save(
        r.change_pickup,
        "allocate",
        {**ticket, "items": [dict(o, amount=v) for o, v in zip(targets, ["2.01", "20.00"])]},
    )
    day = r.driver_pickups("2026-01")["rows"][0]["allocated_at"][:10]
    sources = r._read(lambda c: driver_sources(c, "pickup_cost", month=day[:7]))
    assert [s["id"] for s in sources] == [saved["payment_id"]]
    cost = r.preview_import(dict(kind="pickup_cost", items=[dict(source, debit="540101", credit="224199")]))[0]
    lines = cost["voucher"]["lines"]
    assert len(lines) == 3 and {line["waybill_no"] for line in lines[:2]} == {o["own_no"] for o in targets}
    assert sum(Decimal(line["debit"]) for line in lines) == Decimal("22.01")
    save(r.commit_import, cost)
    with pytest.raises(FinanceError):
        save(r.commit_import, cost)
    assert r._read(lambda c: driver_sources(c, "pickup_cost", month=day[:7])) == []
    report = r.waybill_margin(start_date=day, end_date=day)
    assert {x["waybill_no"]: Decimal(x["cost"]) for x in report["rows"]} == {
        targets[0]["own_no"]: Decimal("2.01"),
        targets[1]["own_no"]: Decimal("20"),
    }
