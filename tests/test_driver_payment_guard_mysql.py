"""银行对账单、司机付款两个入口共用账套锁，互斥登记同笔支出。"""

import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from shared.finance import FinanceError, FinanceRepository
from shared.finance.driver_finance import payment_queue, register_driver_payment
from tests.test_driver_pickups_mysql import _draft, _driver, _request
from tests.test_finance_books_mysql import ADMIN, first, new, save
from tests.test_finance_cashier_mysql import CSV
from tests.test_finance_delivery_bills_mysql import _saved_deliveries, _settle
from tests.test_finance_gl_mysql import database, require_loopback, rid, voucher  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")


def _statement(r, account="101201"):
    args = dict(file_name="模拟流水.csv", data=CSV)
    preview = r.preview_statement_file(account, **args)
    r.import_statement_file(account, **args, mapping=preview["mapping"], request_id=rid(), actor=ADMIN)
    return {ref: first(r, "finance_source_lines", f"reference='{ref}'") for ref in ("T001", "T002", "T003", "T004")}


def _charge(r, did, ref, amount="300", account="101201"):
    item = save(r.change_pickup, "confirm", _draft(r, did, rid(), amount))
    bill = save(r.change_pickup, "settle", dict(items=[item], amount=amount, settlement_date="2026-01-31"))
    return dict(_request(bill, ref), account_code=account, payment_date="2026-10-05")


def _journal(r, line, incoming=False):
    name = "收运费" if incoming else "付派送费"
    body = dict(line_id=line, category_id=first(r, "finance_cash_categories", f"name='{name}'"))
    if incoming:
        body["party_id"] = first(r, "finance_parties", "name='寄付散客'")
    return save(r.generate_journals, "101201", dict(items=[body]))["created"][0]["registration_id"]


def test_statement_and_driver_payment_are_mutually_exclusive(database):  # noqa: F811
    r, other = new(database), new(database)
    did = _driver(database)
    lines = _statement(r)
    # 同一资金账户的同号、同额、同方向支出，不因为银行跨日入账重复记账。
    save(r.change_pickup, "pay", _charge(r, did, " T003 "))
    with pytest.raises(FinanceError, match="已登记司机付款"):
        _journal(r, lines["T003"])
    registration = _journal(r, lines["T004"])
    payment = _charge(r, did, "T004")
    with pytest.raises(FinanceError, match="已登记为出纳流水"):
        save(r.change_pickup, "pay", payment)
    # 跨账套、不同的资金账户、不同金额和收款不作重复支出。
    save(other.change_pickup, "pay", _charge(other, did, "T004"))
    save(r.change_pickup, "pay", _charge(r, did, "T004", account="1001"))
    _journal(r, lines["T002"])
    save(r.change_pickup, "pay", _charge(r, did, "T002"))
    save(r.change_pickup, "pay", _charge(r, did, "T001", "500"))
    _journal(r, lines["T001"], incoming=True)
    # 退回的银行登记已不可入账，原付款可继续提交。
    save(r.save_registration, dict(id=registration, revision=1, reason="重复支出"))
    assert save(r.change_pickup, "pay", payment)["status"] == "paid"


def test_concurrent_driver_and_bank_payment(database):  # noqa: F811
    r = new(database)
    line = _statement(r)["T003"]
    body = _charge(r, _driver(database), "T003")

    def submit(bank):
        try:
            _journal(r, line) if bank else save(r.change_pickup, "pay", body)
        except FinanceError as exc:
            assert "该银行支出已登记" in str(exc)
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(submit, [True, False])) == 1


def test_legacy_paid_voucher_requires_original_fund_account(database):  # noqa: F811
    r = new(database)
    d = FinanceRepository(database._connection, capability="delivery")
    driver, items = _saved_deliveries(d, 1)
    key = _settle(d, driver, items)["id"]
    row = payment_queue(r, "delivery", key)["rows"][0]
    amount = row["amount"]
    # 老流程可以直接贷记资金账户，升级前没有 payment_date 和付款流水。
    data = voucher(("540102", amount, ""), ("1001", "", amount), date="2026-12-01")
    posted = save(r.create_draft, dict(data, post=True))
    with database._connection() as con, con.cursor() as c:
        c.execute(
            "UPDATE finance_delivery_driver_settlements SET status='paid',paid_at=NOW(6),paid_by='测试' WHERE id=%s",
            (key,),
        )
        c.execute(
            "INSERT INTO finance_voucher_sources(book_id,voucher_id,line_no,kind,source_id,amount,source_revision)"
            " VALUES(%s,%s,1,'delivery',%s,%s,%s)",
            (r.book_id, posted["id"], key, amount, row["revision"]),
        )
        con.commit()
    body = dict(
        id=key,
        kind="delivery",
        revision=row["revision"],
        payment_date="2026-12-02",
        account_code="101201",
        amount=amount,
        reference="测试付款",
    )
    with pytest.raises(FinanceError, match="原派件凭证已贷记其他资金账户"):
        save(register_driver_payment, r, body)
    assert save(register_driver_payment, r, dict(body, account_code="1001"))["status"] == "paid"
    assert not payment_queue(r, "delivery", key)["rows"]
