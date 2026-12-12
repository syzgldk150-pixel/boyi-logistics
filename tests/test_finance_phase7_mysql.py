"""财务第⑦期，隔离 MySQL 回归。"""

import os

import pytest
from tests.test_finance_waybill_posting_mysql import waybills, edit  # noqa: F401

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


@pytest.mark.parametrize("together", [False, True])
def test_mixed(clean, together):
    r = clean
    start(r)
    received = [("1001", "1000", ""), ("3001", "", "1000")]
    paid = [("1601", "600", ""), ("1001", "", "600")]
    for rows in [received + paid] if together else [received, paid]:
        post(r, voucher(*rows))
    f = flow(r, "2026-10")
    assert f["financing"] == ["1000.0000", "0.0000"] and f["investing"] == ["0.0000", "600.0000"]
    assert f["net"] == "400.0000" and f["balanced"]


def test_pending_and_approval(clean):
    from shared.finance import FinanceError
    from shared.finance.exports import build_export
    from tests.test_finance_voucher_review_mysql import SUPER

    r = clean
    start(r)
    post(r, voucher(("1001", "50", ""), ("101201", "50", ""), ("500101", "", "40"), ("3001", "", "60")))
    month = "2026-10"
    data = r.cash_flow(month)
    assert data["pending_count"] == 2 and not data["complete"]
    with pytest.raises(FinanceError):
        build_export(r, "cash-flow", {"month": month})
    a, b = data["entries"]
    body = {
        "voucher_id": a["voucher_id"],
        "month": month,
        "version": 0,
        "fingerprint": a["fingerprint"],
        "reason": "对方科目核实",
    }
    parts = [
        {"entry_id": a["entry_id"], "category": "operating", "amount": "40"},
        {"entry_id": a["entry_id"], "category": "financing", "amount": "10"},
        {"entry_id": b["entry_id"], "category": "financing", "amount": "50"},
    ]
    with pytest.raises(FinanceError):
        r.allocate_flow({**body, "parts": parts[:2]}, actor=ACTOR, request_id=rid())
    result = r.allocate_flow({**body, "parts": parts}, actor=ACTOR, request_id=rid())
    assert not r.cash_flow(month)["complete"]
    body.update(action="approve", version=result["id"])
    with pytest.raises(FinanceError):
        r.allocate_flow(body, actor=ACTOR, review_id=result["id"], request_id=rid())
    saved = r.allocate_flow(body, actor=SUPER, review_id=result["id"], request_id=rid())
    assert flow(r, month)["financing"][0] == "60.0000" and r.cash_flow(month)["complete"]
    with pytest.raises(FinanceError):
        r.allocate_flow(body, actor=SUPER, review_id=result["id"], request_id=rid())
    body.update(action="revoke", version=saved["id"])
    r.allocate_flow(body, actor=SUPER, review_id=saved["id"], request_id=rid())
    assert not r.cash_flow(month)["complete"]


def test_zero_net_and_transfer(clean):
    r = clean
    start(r)
    post(r, voucher(("1001", "500", ""), ("500101", "", "500"), ("560201", "500", ""), ("1001", "", "500")))
    post(r, voucher(("1001", "200", ""), ("101201", "", "200")))
    assert flow(r, "2026-10")["operating"] == ["500.0000", "500.0000"]


@pytest.mark.parametrize("order", ["AB", "BA"])
def test_tie(clean, database, order):
    r = clean
    start(r)
    code = bank(r, database)["account_code"]
    sample = b"\n".join(CSV.splitlines()[:3]) + b"\n"
    info = r.preview_statement_file(code, file_name="示例.csv", data=sample)
    imported = r.import_statement_file(
        code, file_name="示例.csv", data=sample, mapping=info["mapping"], request_id=rid(), actor=ACTOR
    )
    assert imported["imported"] == 1
    for mark in order:
        journal(
            r,
            account_code=code,
            posting_date="2026-10-03",
            amount="500",
            summary="货款" + mark,
            counterparty_name="示例客户甲",
        )
    period = {"date_from": "2026-10-01", "date_to": "2026-10-31"}
    result = r.auto_reconcile(code, period, request_id=rid(), actor=ACTOR)
    view = r.reconcile_view(account_code=code, **period)
    assert result["matched"] == 0 and len(result["conflicts"]) == 1
    assert view["counts"] == {"statements_open": 1, "entries_open": 2}


@pytest.mark.parametrize("channel", ["offline", "platform"])
def test_cod_parts(clean, database, waybills, channel):  # noqa: F811
    from tests.test_finance_cashier_mysql import category
    from shared.finance import FinanceError

    r = clean
    start(r)
    no = "DEMO-COD-" + channel
    edit(database, waybills(no), cod_amount="1000")
    pid = party(r)["id"]
    common = dict(party_id=pid, waybill_no=no, cod_channel=channel)
    journal(r, **common, amount="1000", category_id=category(r, "收代收货款")["id"], trade_ref="demo-1")
    with pytest.raises(FinanceError):
        journal(r, **common, amount="1000", category_id=category(r, "收代收货款")["id"], trade_ref="demo-1")
    out = dict(**common, direction="out", category_id=category(r, "返代收货款")["id"])
    journal(r, **out, amount="600", trade_ref="demo-2")
    row = next(x for x in r.cod_report("2026-10-31")["rows"] if x["waybill_no"] == no)
    assert row["due"] == "400.0000" and row["status"] == "部分返还"
    with pytest.raises(FinanceError):
        journal(r, **out, amount="401", trade_ref="demo-3")
    journal(r, **out, amount="400", trade_ref="demo-4")
    r.auto_allocate_by_waybill(
        {"party_id": pid, "account_code": "224101", "allocation_date": "2026-10-31"}, request_id=rid(), actor=ACTOR
    )
    assert not r.party_balance_check()
    assert r.profit_loss("2026-10")["net_profit"] == "0.0000"


def test_operating_month_to_year_end(clean, waybills):  # noqa: F811
    from tests.test_finance_assets_mysql import new_card, purchase
    from tests.test_finance_close_mysql import close
    from tests.test_finance_waybill_posting_mysql import confirm
    from tests.test_finance_payroll_mysql import fill, hire, items
    from tests.test_finance_transfers_mysql import generate
    from shared.finance.exports import build_export
    from shared.finance.xlsx import read_xlsx_rows

    r = clean
    start(r)
    r.save_opening_balances(
        {"rows": [{"account_code": "1001", "balance": "50000"}, {"account_code": "3001", "balance": "50000"}]},
        request_id=rid(),
        actor=ACTOR,
    )
    confirm(r, waybills("DEMO-MONTH", freight_fee="1000"))
    customer = next(p for p in r.list_parties(party_type="customer") if p["name"] == "寄付散客")
    post(
        r,
        voucher(("1001", "1000", ""), ("112203", "", "1000", {"party_id": customer["id"], "waybill_no": "DEMO-MONTH"})),
    )
    r.auto_allocate_by_waybill(
        {"party_id": customer["id"], "account_code": "112203", "allocation_date": "2026-10-31"},
        request_id=rid(),
        actor=ACTOR,
    )
    assert not r.party_balance_check()
    post(r, voucher(("560201", "100", "", {"site_code": "网点甲", "business_line": "快运"}), ("1001", "", "100")))
    purchase(r, new_card(r))
    hire(r, "模拟员工", social_enabled=False)
    r.create_payroll({"month": "2026-10"}, request_id=rid(), actor=ACTOR)
    fill(r, "2026-10", {"模拟员工": {items(r)["基本工资"]: "500"}})
    generate(r, "payroll_accrual")
    october = "2026-10"
    assert r.profit_loss(october)["net_profit"] == "400.0000"
    assert flow(r, october)["net"] == "-35100.0000"
    assert r.balance_sheet(october)["balanced"]
    assert close(r, october)["net_profit"] == "400.0000"
    assert r.period_status(october)["snapshot_matches"]
    assert r.profit_loss(october)["net_profit"] == "400.0000"
    before = r.trial_balance(october)
    r.reopen_period(october, {"reason": "模拟反结账核对"}, request_id=rid(), actor=ACTOR)
    assert close(r, october)["version"] == 2
    assert r.trial_balance(october) == before
    for kind in ("trial-balance", "profit-loss", "cash-flow", "balance-sheet"):
        _, data = build_export(r, kind, {"month": october})
        assert len(read_xlsx_rows(data, max_cols=256)) > 1
    r.pay_payroll(
        october,
        {"fund_account": "1001", "posting_date": "2026-11-05", "expected_revision": r.get_payroll(october)["revision"]},
        request_id=rid(),
        actor=ACTOR,
    )
    for month in ("2026-11", "2026-12"):
        assert generate(r, "depreciation", month)
        close(r, month)
        assert r.period_status(month)["snapshot_matches"]
        assert r.cash_flow(month)["balanced"] and r.balance_sheet(month)["balanced"]


def test_daily_reports_and_safe_notification(clean):
    import datetime as dt
    from shared.finance.daily import ZONE
    from tests.test_finance_voucher_review_mysql import SUPER
    from shared.finance import FinanceError

    r = clean
    when = dt.datetime(2026, 10, 17, 9, 0, tzinfo=ZONE)
    assert not r.run_daily(when, None)
    start(r)
    date = "2026-10-16"
    with pytest.raises(FinanceError):
        r.change_daily({"date": date, "notify": True}, request_id=rid(), actor=ACTOR)
    r.change_daily({"date": date, "notify": True}, request_id=rid(), actor=SUPER)
    sends = []
    result = r.run_daily(when, lambda msg: sends.append(msg) or True)
    assert result["issues"] and result["day"] == date
    assert not r.run_daily(when, lambda msg: sends.append(msg))
    r.run_daily(when + dt.timedelta(days=1), lambda msg: sends.append(msg))
    assert len(sends) == 1 and "account" not in str(sends)
    r.change_daily({"date": date, "id": result["id"], "note": "待补充账单"}, request_id=rid(), actor=ACTOR)
    r.change_daily({"date": date}, request_id=rid(), actor=ACTOR)
    history = r.daily_history(date)
    assert len(history["runs"]) == 2 and len(history["notes"]) == 1
    assert history["runs"][-1]["delivery"] == "sent"
    assert any(i["state"] == "尚未导入" for i in history["runs"][0]["items"])


def test_margin_coverage(clean):
    r = clean
    start(r)
    post(r, voucher(("1001", "300", ""), ("500101", "", "300", {"waybill_no": "DEMO-1"})))
    post(r, voucher(("540101", "120", ""), ("1001", "", "120")))
    m = r.waybill_margin(start_date="2026-10-01", end_date="2026-10-31")
    assert m["totals"]["margin"] == "300.0000"
    assert m["unassigned"]["cost"] == "120.0000" and m["coverage"]["cost"] == "120.0000"

    detail = r.waybill_margin(start_date="2026-10-01", end_date="2026-10-31", filters={"detail": "1"})
    assert [x["debit"] for x in detail["entries"]] == ["120.0000"]
    assert m["rates"]["DEMO-1"] == "100.0000"


def test_combination_and_private_presets(clean):
    from itertools import permutations
    from shared.finance.auxiliary.reports import query_aux_report
    from shared.finance.errors import FinanceError
    from shared.finance.exports import build_export
    from shared.finance.models import FinanceActor
    from shared.finance.xlsx import read_xlsx_rows
    from tests.test_finance_aux_mysql import project

    r = clean
    start(r)
    p = project(r, "线路一")
    customer = r.create_party({"party_type": "customer", "name": "客户一"}, request_id=rid(), actor=ACTOR)
    keys = {"party": str(customer["id"]), "project": str(p["id"]), "site": "示例网点", "business_line": "快运"}
    dims = {"site_code": "示例网点", "business_line": "快运", "project_id": p["id"], "party_id": customer["id"]}
    post(
        r,
        voucher(
            ("560202", "100", "", dims),
            ("560202", "40", "", {"site_code": "示例网点"}),
            ("560202", "9", ""),
            ("1001", "", "149"),
        ),
    )
    opts = {"start": "2026-10", "end": "2026-10", "account": "560202"}
    for a, b in permutations(keys, 2):
        q = {**opts, "category": a, "second": b, "key": keys[a], "second_key": keys[b]}
        data = query_aux_report(r, "aux-ledger", q)
        assert [x["debit"] for x in data["rows"] if x["kind"] == "entry"] == ["100.0000"]
        assert " × " in data["label"]
    q = {**opts, "category": "site", "second": "business_line", "key": "示例网点", "second_unassigned": "1"}
    rows = query_aux_report(r, "aux-ledger", q)["rows"]
    assert [x["debit"] for x in rows if x["kind"] == "entry"] == ["40.0000"]
    name, book = build_export(r, "aux-ledger", q)
    assert "未指定" in name and "40" in str(read_xlsx_rows(book))
    del q["key"]
    assert [
        x["debit"] for x in query_aux_report(r, "aux-ledger", {**q, "unassigned": "1"})["rows"] if x["kind"] == "entry"
    ] == ["9.0000"]
    with pytest.raises(FinanceError):
        query_aux_report(r, "aux-ledger", {**q, "unassigned": "1", "second_key": "快运"})
    filters = {**opts, "view": "multi", "category": "site", "second": "business_line"}

    def change(body, who=ACTOR):
        return r.change_preset(body, request_id=rid(), actor=who)

    identity = change({"action": "create", "name": "我的网点", "filters": filters})
    change({"action": "default", **identity})
    change({"action": "rename", **identity, "name": "线路"})
    assert r.query_presets(ACTOR.actor_id)[0]["is_default"]
    assert r.query_presets("99") == []
    with pytest.raises(FinanceError):
        change({"action": "delete", **identity}, FinanceActor("99", "其他"))
    change({"action": "delete", **identity})
    assert r.query_presets(ACTOR.actor_id) == []
