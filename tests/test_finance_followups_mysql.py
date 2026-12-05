"""Finance follow-ups (migration 073): P&L split by dimension and xlsx exports."""
from __future__ import annotations

import io
import os

import pytest

from shared.finance import FinanceError
from shared.finance.exports import build_export
from tests.test_finance_gl_mysql import ACTOR, database, post, repo, require_loopback, rid, start, voucher  # noqa: F401
from tests.test_finance_waybill_posting_mysql import confirm, waybills  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")


def line(report, key):
    return next(r for r in report["rows"] if r["key"] == key)


def test_profit_loss_split_by_site_and_business_line(repo, waybills):  # noqa: F811
    start(repo)
    post(repo, voucher(("1001", "100", "", {"site_code": "甲站"}), ("500101", "", "100", {"site_code": "甲站", "business_line": "零担"})))
    post(repo, voucher(("1001", "60", ""), ("500101", "", "60", {"site_code": "乙站", "business_line": "整车"})))
    post(repo, voucher(("560201", "25", ""), ("1001", "", "25")))
    # Boyi waybill vouchers take the posting rule's dimensions.
    rule = next(r for r in repo.list_doc_rules() if r["payment_method"] == "寄付")
    repo.update_doc_rule("寄付", {**{k: rule[k] for k in ("receivable_account", "freight_income_account", "transfer_income_account",
                                                          "party_mode", "fixed_party_id")},
                                 "site_code": "乙站", "business_line": "零担", "expected_revision": rule["revision"]},
                         request_id=rid(), actor=ACTOR)
    confirm(repo, waybills("BYS001", freight_fee="40"))

    by_site = repo.profit_loss("2026-10", split="site_code")
    assert [c["label"] for c in by_site["columns"]] == ["乙站", "甲站", "未指定"]
    revenue = line(by_site, "revenue")
    assert revenue["values"] == {"乙站": "100.0000", "甲站": "100.0000", "": "0.0000"} and revenue["total"] == "200.0000"
    assert line(by_site, "admin_expense")["values"][""] == "25.0000"
    assert by_site["net_profit"] == repo.profit_loss("2026-10")["net_profit"] == "175.0000"
    by_line = repo.profit_loss("2026-10", split="business_line", scope="year")
    assert {c["label"] for c in by_line["columns"]} == {"零担", "整车", "未指定"}
    assert line(by_line, "revenue")["values"]["零担"] == "140.0000"
    with pytest.raises(FinanceError):
        repo.profit_loss("2026-10", split="party_id")


def test_xlsx_exports_open_with_amounts_as_numbers(repo):  # noqa: F811
    openpyxl = pytest.importorskip("openpyxl")
    start(repo)
    post(repo, voucher(("1001", "88.5", "", {"site_code": "甲站"}), ("500101", "", "88.5", {"site_code": "甲站"})))
    for kind, params in (("trial-balance", {"month": "2026-10"}), ("journal", {"month": "2026-10"}),
                         ("ledger", {"account": "1001", "start": "2026-10-01", "end": "2026-10-31"}),
                         ("profit-loss", {"month": "2026-10"}), ("profit-loss", {"month": "2026-10", "split": "site_code"}),
                         ("balance-sheet", {"month": "2026-10"}), ("cash-flow", {"month": "2026-10"}),
                         ("waybill-margin", {"start": "2026-10-01", "end": "2026-10-31"}),
                         ("aging", {"as_of": "2026-10-31", "kind": "receivable"})):
        name, data = build_export(repo, kind, params)
        sheet = openpyxl.load_workbook(io.BytesIO(data)).active
        assert name.endswith(".xlsx") and sheet.max_row >= 2, kind
    _, data = build_export(repo, "trial-balance", {"month": "2026-10"})
    sheet = openpyxl.load_workbook(io.BytesIO(data)).active
    row = next(r for r in sheet.iter_rows(values_only=True) if r[0] == "1001")
    assert row[6] == 88.5 and sheet["A1"].font.b
