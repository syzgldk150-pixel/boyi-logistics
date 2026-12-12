"""财务第⑦期，隔离 MySQL 回归。"""

import os

import pytest

from tests.test_finance_gl_mysql import database, repo, require_loopback, post, start, rid, voucher, ACTOR  # noqa: F401
from tests.test_finance_voucher_review_mysql import clean, opening_rows  # noqa: F401
from tests.test_finance_cashier_mysql import bank, journal, CSV
from tests.test_finance_party_mysql import party

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")


def flow(repo, month):
    f = repo.cash_flow(month)
    return {
        **{i["category"]: [i["inflow"], i["outflow"]] for i in f["rows"]},
        "net": f["net_change"],
        "balanced": f["balanced"],
    }


def test_carry_in(clean):
    r = clean
    start(r, "2026-07")
    s = r.save_opening_balances({"rows": opening_rows()}, request_id=rid(), actor=ACTOR)
    assert s["trial"]["balanced"]
    tb = next(i for i in r.trial_balance("2026-07")["rows"] if i["code"] == "1001")
    total = r.cash_summary(date_from="2026-07-01", date_to="2026-07-31")["total"]
    jr = r.list_journal(account_code="1001", month="2026-07")
    assert [tb["opening_debit"], tb["period_debit"], tb["closing_debit"]] == ["5000.0000", "0.0000", "5000.0000"]
    assert total["opening"] == jr["opening_balance"] == "5000.0000"
    assert total["income"] == jr["income"] == flow(r, "2026-07")["net"] == flow(r, "2026-08")["net"] == "0.0000"
    post(r, voucher(("1001", "1000", ""), ("500101", "", "1000"), date="2026-07-01"))
    post(r, voucher(("560201", "600", ""), ("1001", "", "600"), date="2026-07-01"))
    assert flow(r, "2026-07")["net"] == "400.0000"
    assert r.list_journal(account_code="1001", month="2026-08")["opening_balance"] == "5400.0000"


def test_party_opening(clean):
    r = clean
    start(r, "2026-07")
    pid = party(r)["id"]
    s = r.save_opening_balances(
        {
            "rows": [
                {"account_code": "112201", "party_id": pid, "balance": "500"},
                {"account_code": "3001", "balance": "500"},
            ]
        },
        request_id=rid(),
        actor=ACTOR,
    )
    assert s["trial"]["balanced"]
    for month in ("2026-07", "2026-08"):
        b = r.aux_balance("party", start_month=month)["rows"][0]
        assert [b["opening_debit"], b["period_debit"], b["closing_debit"]] == ["500.0000", "0.0000", "500.0000"]
