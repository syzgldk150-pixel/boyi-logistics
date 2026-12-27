"""司机结算、融辉收入、后续付款通过真实账套和凭证链测试。全部为虚构单。"""

import os
from decimal import Decimal
from uuid import uuid4

import pytest

from shared.finance import FinanceError, FinanceRepository
from shared.finance.delivery_income import profit_report, save_income
from shared.finance.driver_finance import driver_sources, payment_queue, register_driver_payment
from tests.test_finance_books_mysql import ADMIN, first, new, save
from tests.test_finance_delivery_bills_mysql import _saved_deliveries, _settle
from tests.test_finance_gl_mysql import database, require_loopback  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")


def post(repo, kind, row, debit, credit):
    party = first(repo, "finance_parties", "name='寄付散客'")
    payload = dict(
        kind=kind, items=[dict(id=row["id"], revision=row["revision"], debit=debit, credit=credit, party_id=party)]
    )
    preview = repo.preview_import(payload)[0]
    return save(repo.commit_import, dict(payload, digest=preview["digest"]))


def test_driver_cost_income_and_clearing(database):  # noqa: F811
    d = FinanceRepository(database._connection, capability="delivery")
    r = new(database)
    driver, items = _saved_deliveries(d, 2)
    ids = [_settle(d, driver, [item])["id"] for item in items]

    def pull(kind, month="2026-12"):
        return r._read(lambda c: driver_sources(c, kind, month=month))

    def sync(rows):
        return save_income(d, ["R001"], rows, actor=ADMIN, request_id=str(uuid4()))

    def fact(ref, money, kind="付派送费", day="2026-11-30"):
        return dict(
            BILL_CODE="R001",
            BALANCE_TYPE=kind,
            BALANCE_CUR_MONEY=money,
            BALANCE_DATE=day + " 20:00:00",
            BALANCE_ORDER=ref,
        )

    base = [fact("f1", "90"), fact("f2", "-2", "付派送费折让"), fact("f3", "-10", "派到付款")]
    assert sync([])["issues"]
    assert sync(base)["added"] == 3
    assert sync(base)["added"] == 0
    assert sync(base + [fact("f4", "3", "付卸货费", "2026-12-01")])["added"] == 1
    report = profit_report(r, "2026-11")
    assert Decimal(report["totals"]["income"]) == 91
    assert Decimal(report["totals"]["profit"]) == 91 - Decimal(report["rows"][0]["cost"])
    assert len(pull("delivery_income", "2026-11")) == 2
    posted = post(r, "delivery_income", pull("delivery_income")[0], "112203", "500101")
    assert posted["id"] and not pull("delivery_income")
    other = new(database)
    assert not profit_report(other, "2026-11")["rows"]
    assert not payment_queue(other, "delivery", ids[0])["rows"]
    assert not other._read(lambda c: driver_sources(c, "delivery_income", month="2026-11"))
    assert len(r._read(lambda c: driver_sources(c, "delivery_income", month="2026-11", assigned_only=True))) == 2
    assert profit_report(r, "2026-11", day="2026-11-29")["rows"] == []
    assert len(profit_report(r, "2026-11", day="2026-11-30")["rows"]) == 1
    pending = pull("delivery", "2026-11")[0]
    with pytest.raises(FinanceError):
        post(r, "delivery", pending, "540101", "1001")
    original = post(r, "delivery", pending, "540101", "220202")
    proof = "data:image/png;base64,YWJj"
    with pytest.raises(FinanceError, match="凭证"):
        save(d.change_driver_settlement, ids[0], "void", {"expected_revision": 1})
    for key in ids:
        row = payment_queue(r, "delivery", key)["rows"][0]
        body = dict(
            id=key,
            kind="delivery",
            revision=row["revision"],
            payment_date="2026-12-02",
            account_code="1001",
            amount=row["amount"],
            reference="fake-" + str(key),
            attachment=proof,
        )
        if key == ids[1]:
            with pytest.raises(FinanceError, match="流水"):
                save(register_driver_payment, r, dict(body, reference="fake-" + str(ids[0])))
        save(register_driver_payment, r, body)
        with pytest.raises(FinanceError):
            save(register_driver_payment, r, body)
        with pytest.raises(FinanceError, match="已付款"):
            save(d.change_driver_settlement, key, "void", {"expected_revision": 2})
    cleared = post(r, "delivery_clear", pull("delivery_clear")[0], "220202", "1001")
    paid = post(r, "delivery", pull("delivery")[0], "540101", "1001")
    for vid in (cleared["id"], paid["id"]):
        sources = r.voucher_documents(vid)["sources"]
        assert len(sources) == 1 and "content" not in sources[0] and sources[0]["available"]
        assert r.voucher_document_file(vid, sources[0]["key"])["content"] == proof
        with pytest.raises(FinanceError):
            other.voucher_document_file(vid, sources[0]["key"])
    earlier = r.voucher_documents(original["id"])["sources"][0]
    assert earlier["issue"] and not earlier.get("available")
    assert not pull("delivery_clear") and not pull("delivery")
    from shared.finance.driver_finance import unresolved_income

    # 同一票跨月补结派费、增值费和折让，断网时待制证会隐藏收入，仍须按实际结算月拦截所属账套结账。
    later = base + [
        fact("f4", "3", "付卸货费", "2026-12-01"),
        fact("f5", "4", "付上楼费收入", "2026-12-31"),
        fact("f6", "-1", "付派送费折让", "2026-12-31"),
        fact("f7", "-10", "派到付款", "2026-12-31"),
        fact("f8", "1.25", "付派送费", "2026-12-31"),
    ]
    assert sync(later)["added"] == 4
    assert sync(later)["added"] == 0
    assert Decimal(profit_report(r, "2026-11")["totals"]["income"]) == Decimal("95.25")
    assert save_income(d, ["R001"], [], actor=ADMIN, request_id=str(uuid4()), failed=True)["issues"]
    assert not pull("delivery_income")
    assert r._read(lambda c: unresolved_income(c, "2026-12")) == 1
    assert other._read(lambda c: unresolved_income(c, "2026-12")) == 0
    assert not sync(later)["issues"]
    assert r._read(lambda c: unresolved_income(c, "2026-12")) == 0
    pending = pull("delivery_income")
    assert len(pending) == 3
    for row in pending:
        post(r, "delivery_income", row, "112203", "500101")
    assert sync([fact("f1", "80")])["issues"]
    # 补结已制证，另有不计入收入的到付，保留原计费月检查即可。
    assert r._read(lambda c: unresolved_income(c, "2026-12")) == 0
    assert r._read(lambda c: unresolved_income(c, "2026-11")) == 1
    assert other._read(lambda c: unresolved_income(c, "2026-11")) == 0
    assert profit_report(r, "2026-11")["rows"][0]["profit"] is None


def test_income_locks_whole_mixed_settlement(database):  # noqa: F811
    d = FinanceRepository(database._connection, capability="delivery")
    a, b = new(database), new(database)
    driver = save(d.create_delivery_driver, {"name": "多票司机"})["id"]
    items = []
    raw = []
    for code in ("M010", "M011"):
        save(
            d.add_manual_delivery,
            dict(
                driver_id=driver,
                tracking_number=code,
                confirmed=True,
                arrival_date="2026-02-02",
                settlement_weight="10",
                delivery_fee="15.005",
                value_added_total="0",
                extra_fee="0",
                extra_fee_reason="",
                to_pay_amount="0",
            ),
        )
        items.append(dict(tracking_number=code, revision=d.delivery_items([code])[code]["revision"]))
        raw.append(
            dict(
                BILL_CODE=code,
                BALANCE_TYPE="付派送费",
                BALANCE_CUR_MONEY="19",
                BALANCE_DATE="2026-02-02",
                BALANCE_ORDER="F" + code,
            )
        )
    sid = _settle(d, driver, items)["id"]
    result = save_income(d, ["M010", "M011"], raw, request_id=str(uuid4()), actor=ADMIN)
    assert result["added"] == 2
    lines = a._read(lambda c: driver_sources(c, "delivery_income", month="2026-02"))
    post(a, "delivery_income", lines[0], "112203", "500101")
    assert not b._read(lambda c: driver_sources(c, "delivery_income", month="2026-02"))
    assert not payment_queue(b, "delivery", sid)["rows"]
    with pytest.raises(FinanceError, match="其他账套"):
        post(b, "delivery_income", lines[1], "112203", "500101")
    assert payment_queue(a, "delivery", sid)["rows"][0]["amount"] == "30.0100"


def test_zero_settlement_does_not_request_payment_or_voucher(database):  # noqa: F811
    d = FinanceRepository(database._connection, capability="delivery")
    r = new(database)
    driver = save(d.create_delivery_driver, {"name": "零元司机"})["id"]
    save(
        d.add_manual_delivery,
        dict(
            driver_id=driver,
            tracking_number="M020",
            confirmed=True,
            arrival_date="2026-03-05",
            settlement_weight="1",
            delivery_fee="0",
            value_added_total="0",
            extra_fee="0",
            extra_fee_reason="",
            to_pay_amount="0",
        ),
    )
    revision = d.delivery_items(["M020"])["M020"]["revision"]
    sid = _settle(d, driver, [dict(tracking_number="M020", revision=revision)])["id"]
    assert not payment_queue(r, "delivery", sid)["rows"]
    assert not r._read(lambda c: driver_sources(c, "delivery", month="2026-03"))


def test_inactive_charge_still_blocks_delivery_income_until_unlinked(database):  # noqa: F811
    d = FinanceRepository(database._connection, capability="delivery")
    r = new(database)
    driver = save(d.create_delivery_driver, {"name": "流水去重司机"})["id"]
    day, code, account = "2026-04-03", "M030", "ronghui_daxiang_s"
    save(d.add_manual_delivery, dict(driver_id=driver, tracking_number=code, confirmed=True,
        arrival_date=day, settlement_weight="1", delivery_fee="4", value_added_total="0",
        extra_fee="0", extra_fee_reason="", to_pay_amount="0"))
    raw = [dict(BILL_CODE=code, BALANCE_TYPE="付派送费", BALANCE_CUR_MONEY="5",
                BALANCE_DATE=day, BALANCE_ORDER="M030-FEE")]
    assert save_income(d, [code], raw, request_id=str(uuid4()), actor=ADMIN)["added"] == 1
    income, = r._read(lambda c: driver_sources(c, "delivery_income", month="2026-04"))
    save(r.save_business, "orders", dict(own_no="M030-OUT", channel="ronghui", open_date=day,
                                         provider_account=account, downstream=code))
    charge = dict(provider="ronghui", account=account, waybill=code, business_date=day)
    offset = dict(charge, line_key="M030-FEE", label="付派送费", amount="5")
    save(r.save_business, "charges", {"rows": [dict(charge, line_key="M030-COST", label="运费", amount="-100"), offset]})

    def confirm():
        row, = r.daily_orders("2026-04")
        save(r.save_business, "confirm", dict(id=row["id"], revision=row["revision"],
            selected=[x["id"] for x in row["charges"]], charge_digest=row["current_digest"]))

    confirm()
    order, = r.daily_orders("2026-04")
    assert Decimal(order["cost"]) == 95
    voucher = post(r, "cost", order, "540101", "220202")
    with pytest.raises(FinanceError, match="已计入发货"):
        post(r, "delivery_income", income, "112203", "500101")
    save(r.save_business, "charges", dict(offset, revision=1, inactive=True))
    with pytest.raises(FinanceError, match="已计入发货"):
        post(r, "delivery_income", income, "112203", "500101")
    saved = r.get_voucher(voucher["id"])
    save(r.cancel_voucher, saved["id"], {"expected_revision": saved["revision"], "reason": "核实原发货成本"})
    confirm()
    assert Decimal(r.daily_orders("2026-04")[0]["cost"]) == 100
    post(r, "delivery_income", income, "112203", "500101")
    save(r.save_business, "charges", dict(offset, revision=2, inactive=False))
    with pytest.raises(FinanceError, match="已归集为派件收入"):
        confirm()
