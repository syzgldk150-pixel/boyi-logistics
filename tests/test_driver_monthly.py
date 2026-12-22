"""Synthetic monthly statements. No external calls."""

import datetime as dt
from decimal import Decimal

from shared.driver_monthly import summarize
from shared.finance.driver_claims import platform_delta


def test_month_carries_unpaid_and_cross_month_payments_without_cod():
    def row(kind, day, amount, paid=None):
        return dict(
            kind=kind,
            date=day,
            no="R001",
            state="已付款" if paid else "已确认",
            payable=amount,
            collect="58.00",
            paymentDate=paid,
        )

    rows = [
        row("delivery", "2026-07-02", "20.10", "2026-08-01"),
        row("pickup", "2026-08-02", "10.10", "2026-09-01"),
        row("adjustment", "2026-08-01", "3.20"),
        row("pickup", "2026-06-01", "11.00", "2026-06-30"),
        {**row("delivery", "2026-08-04", "999.00"), "state": "待核"},
    ]
    start, end = dt.date(2026, 8, 1), dt.date(2026, 8, 31)
    report = summarize(rows, start, end)
    assert len(report["items"]) == 4
    assert [Decimal(report["summary"][k]) for k in ("opening", "accrued", "paid", "closing", "outstanding")] == [
        Decimal("20.10"),
        Decimal("13.30"),
        Decimal("20.10"),
        Decimal("13.30"),
        Decimal("3.20"),
    ]
    rows[0]["paymentDate"] = None
    result = summarize(rows, start, end)
    assert result["summary"]["closing"] is None
    assert result["summary"]["opening"] is None and result["summary"]["paid"] is None
    assert Decimal(result["summary"]["outstanding"]) == Decimal("3.20")
    assert result["digest"] != report["digest"]


def test_adjustment_never_credits_application_or_manual_override():
    kind = "付卸货费"
    claim = {"balance_type": kind, "declared_amount": Decimal("50")}
    bill = {
        "entry_source": "ronghui",
        "driver_edited": 0,
        "settlement_id": 123,
        "frozen_value": Decimal("8"),
        "ronghui_detail_json": [{"type": kind, "part": "value_added", "counted": True, "amount": "8.0000"}],
    }
    entries = [dict(amount=Decimal("23"), included=True)]
    match = platform_delta(claim, bill, entries, Decimal("3"), [kind])
    assert match["short"] == 27 and match["delta"] == 12
    assert platform_delta(claim, bill, entries, Decimal("15"), [kind])["delta"] == 0
    assert platform_delta(claim, bill, [], 0, [kind])["actual"] is None
    for change in (dict(driver_edited=1), dict(entry_source="manual"), dict(settlement_id=None), dict(frozen_value=3)):
        assert platform_delta(claim, {**bill, **change}, entries, 0, [kind])["delta"] is None
    assert platform_delta(claim, bill, entries, 0, [])["delta"] is None


def test_claim_progress_bulk_reads_and_paid_fee_attribution():
    from shared.finance.driver_claims import _list_matches
    from shared.finance.delivery_bills import MAX_BATCH

    class Cursor:
        def __init__(self):
            self.calls = 0

        def execute(self, sql, args=()):
            self.calls += 1
            assert " FOR UPDATE" not in sql and " FOR SHARE" not in sql
            self.rows = []
            if "finance_delivery_bill_settings" in sql:
                self.rows = [{"value_added_types_json": ["付卸货费", "付清点费收入"]}]
            elif "finance_delivery_fee_rules" in sql:
                self.rows = [dict(driver_id=None, effective_from="2026-01-01", status="active", value_added_json=None)]
            elif "finance_delivery_bill_items" in sql:
                for no in args:
                    self.rows.append(
                        dict(
                            tracking_number=no,
                            driver_id=4,
                            arrival_date=dt.date(2026, 1, 1),
                            entry_source="ronghui",
                            driver_edited=0,
                            status="confirmed",
                            revision=1,
                            settlement_id=3,
                            settlement_status="paid",
                            frozen_value=Decimal("8"),
                            value_added_total=Decimal("8"),
                            extra_fee=0,
                            frozen_extra=0,
                            ronghui_detail_json=[
                                dict(type="付清点费收入", part="value_added", counted=True, amount="8.0000")
                            ],
                        )
                    )
            elif "finance_delivery_income_checks" in sql:
                self.rows = [
                    dict(tracking_number=no, checked_at="2026-12-01", issue="" if no != "T2" else "查询失败")
                    for no in args
                ]
            elif "finance_delivery_income" in sql:
                self.rows = [
                    dict(tracking_number=no, balance_type="付卸货费", amount=Decimal("8"), included=1)
                    for no in args
                    if no != "T1"
                ]
            else:
                raise AssertionError(sql)

        def fetchone(self):
            return self.rows[0]

        def fetchall(self):
            return self.rows

    c = Cursor()
    claims = [
        dict(
            id=i,
            kind="platform",
            driver_id=4,
            tracking_number=f"T{i}",
            status="declared",
            balance_type="付卸货费",
            declared_amount=Decimal("8"),
        )
        for i in range(MAX_BATCH + 1)
    ]
    _list_matches(c, claims, [])
    assert c.calls == 2 + 2 * 3  # 2 次配置查询，两个批次各三次查询，与申请行数无关。
    assert claims[0]["platform_progress"] == "已到账" and claims[0]["driver_progress"] == "待补差"
    assert claims[1]["platform_progress"] == "已申报待到账"
    assert claims[2]["platform_progress"] == "实结待核" and claims[2]["match"]["issue"] == "查询失败"
    assert claims[-1]["driver_progress"] == "待补差"


def test_today_keeps_freight_cod_estimates_and_cross_month_balance_separate():
    from shared.driver_monthly import daily_account

    row = dict(kind="delivery", date="2026-08-03", state="已确认", delivery="10.1925", value="3.1000",
               extra="0.1000", payable="13.3925", collect="50.80", cod="180.10")
    rows = [
        row,
        dict(row, state="已付款", delivery=None, payable="3.2000", collect="0", cod="0"),
        dict(row, state="待核", payable="99.37", collect="12.30", cod="8.30"),
        dict(row, date="2026-07-30", state="已结算", payable="2.00"),
        dict(row, date="2026-08-04", payable="99.99"),
        dict(date="2026-08-03", kind="pickup", state="已确认", payable="10.0000"),
        dict(date="2026-08-03", kind="adjustment", state="已结算", payable="5.00"),
    ]
    summary = daily_account(rows, "2026-08-03")
    assert summary["count"] == 3 and summary["confirmedCount"] == 2
    assert Decimal(summary["delivery"]) == Decimal("10.1925")
    assert Decimal(summary["value"]) == Decimal("6.4000")
    assert Decimal(summary["collect"]) == Decimal("63.10")
    assert Decimal(summary["cod"]) == Decimal("188.40")
    assert summary["balanceCount"] == 4 and Decimal(summary["balance"]) == Decimal("30.3925")
    assert summary["pendingCount"] == 1 and Decimal(summary["pending"]) == Decimal("99.37")
    rows.extend([dict(row, state="待核", collect=None, cod=None, payable=None)])
    partial = daily_account(rows, "2026-08-03")
    assert partial["collect"] is None and partial["cod"] is None
    assert partial["missingCollect"] == partial["missingCod"] == 1
    assert partial["pending"] is None and partial["pendingMissing"] == 1
    assert Decimal(partial["knownPending"]) == Decimal("99.37")
    assert partial["balance"] == summary["balance"]
    assert daily_account([], "2026-08-03")["delivery"] is None
    assert daily_account([], "2026-08-03")["balance"] is None
    paid = daily_account([rows[1]], "2026-08-03")
    assert all(Decimal(paid[k]) == 0 for k in ("delivery", "balance", "collect", "cod"))


def test_driver_account_cod_is_scoped_and_does_not_revise_reconciliation(monkeypatch):
    import json

    from shared.driver_dispatch import ZONE
    from shared.driver_monthly import driver_month
    from shared.finance import driver_pickups

    today = dt.datetime.now(ZONE).date()
    previous = today.replace(day=1) - dt.timedelta(days=1)
    monkeypatch.setattr(driver_pickups, "driver_pickup_rows", lambda *_: [])

    class Cursor:
        cod = "145.20"

        def execute(self, sql, args):
            assert args[0] == 7
            self.rows = []
            if "FROM driver_tasks" in sql:
                assert "p.driver_id=t.driver_id" in sql and "p.tracking_number=t.tracking_number" in sql
                self.rows = [
                    dict(tracking_number="R1", billing="confirmed", assigned=7, fresh=False, created_at=today,
                         details=json.dumps({"pay": "90.10", "collect": self.cod})),
                    dict(tracking_number="R2", billing="confirmed", assigned=19, fresh=False, created_at=previous,
                         details=json.dumps({"collect": "999"})),
                ]
            elif "FROM finance_delivery_bill_items" in sql:
                self.rows = [
                    dict(tracking_number="R1", arrival_date=today, date_source="arrival", settlement_id=None,
                         payment_date=None, settled=None, delivery_fee=Decimal("10.00"), value_added_total=Decimal("1"),
                         extra_fee=Decimal("2"), payable_total=Decimal("13.00"), driver_to_pay=Decimal("75.00"),
                         ronghui_detail_json=None)
                ]

        def fetchall(self):
            return self.rows

    cur = Cursor()
    first = driver_month(cur, 7, today.strftime("%Y-%m"))
    assert first["today"]["cod"] == "145.2000" and first["items"][0]["cod"] == "145.20"
    assert first["items"][0]["collect"] == "75.00"
    assert first["carry"][0]["cod"] is None and first["carry"][0]["state"] == "待核"
    assert first["today"]["balance"] == first["summary"]["outstanding"] == "13.0000"
    for cod, expected in (("0", "0"), (None, "0"), (" ", "0"), ("bad", None), ("-1", None)):
        cur.cod = cod
        report = driver_month(cur, 7, today.strftime("%Y-%m"))
        assert report["today"]["cod"] == (expected if expected is None else "0.0000")
        assert report["items"][0]["cod"] == expected
        assert report["digest"] == first["digest"]
    assert "today" not in driver_month(cur, 7, previous.strftime("%Y-%m"))
