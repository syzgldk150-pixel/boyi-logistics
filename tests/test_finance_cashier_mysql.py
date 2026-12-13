"""出纳（财务第③期，迁移 105）：资金账户、收支类型、日记账、对账单导入、核对、余额调节表与资金报表。"""
from __future__ import annotations

import os

import pytest

from shared.finance import FinanceActor, FinanceError, FinanceValidationError
from shared.finance.cash.statements import parse_mapping, parse_rows, read_table, suggest_mapping
from shared.finance.xlsx import write_xlsx
from tests.test_finance_gl_mysql import ACTOR, database, post, repo, require_loopback, rid, start, voucher  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")

SUPER = FinanceActor("1", "超级管理员", is_super_admin=True)
REVIEWER = FinanceActor("8", "测试主管")


def category(repo, name):  # noqa: F811
    return next(c for c in repo.list_cash_categories() if c["name"] == name)


def journal(repo, **fields):  # noqa: F811
    body = {"account_code": "1001", "posting_date": "2026-10-05", "summary": "收现金运费", "direction": "in", "amount": "100",
            "category_id": category(repo, "收运费")["id"], **fields}
    return repo.create_journal(body, request_id=rid(), actor=ACTOR)


def bank(repo, database):  # noqa: F811
    # The shared fixture resets 1002 to a leaf for the older tests; migration 105 makes an unused 1002 a group.
    with database._connection() as connection, connection.cursor() as cursor:
        cursor.execute("UPDATE finance_accounts SET is_group=1 WHERE code='1002'")
        connection.commit()
    return repo.create_fund_account({"kind": "bank", "display_name": "示例银行基本户", "bank_name": "示例银行", "account_no": "6222000011112222"},
                                    request_id=rid(), actor=SUPER)


CSV = ("示例银行交易明细\n"
       "交易日期,摘要,对方户名,收入金额,支出金额,余额,流水号\n"
       "2026-10-03,货款,示例客户甲,500.00,,1500.00,T001\n"
       "2026/10/04,手续费,,,2.50,1497.50,T002\n"
       "20261006,运输费结算,示例物流,,300,1197.50,T003\n"
       "2026-10-06,运输费结算,示例物流,,300,897.50,T004\n"
       "合计,,,500,602.5,,\n").encode("gb18030")


def test_seeded_cashier_setup(repo):  # noqa: F811
    funds = {f["account_code"]: f for f in repo.list_fund_accounts()["accounts"]}
    assert set(funds) == {"1001", "101201", "101202", "101203", "101204", "101205"}
    assert funds["1001"]["kind"] == "cash" and funds["101203"]["kind"] == "platform"
    assert funds["101203"]["platform_account_id"] is None  # 绑定哪个融辉账号由超级管理员选，不猜
    names = {c["name"]: c for c in repo.list_cash_categories()}
    assert names["收运费"]["counter_account"] == "500101" and names["收运费"]["direction"] == "in"
    assert names["收月结款"]["requires_party"] and names["内部转出"]["is_transfer"] and names["内部转出"]["counter_account"] is None
    assert repo.get_cash_settings()["settings"] == {"date_window_days": 3, "require_counterparty": False}
    assert all(s["kind"] != "import" for s in repo.list_sources())


def test_setup_is_super_admin_only_and_bank_accounts_go_under_1002(repo, database):  # noqa: F811
    with pytest.raises(FinanceError) as refused:
        repo.save_cash_category({"name": "x", "direction": "in", "counter_account": "500101"}, request_id=rid(), actor=ACTOR)
    assert refused.value.code == "SUPER_ADMIN_REQUIRED"
    created = bank(repo, database)
    assert created["account_code"] == "100201" and created["kind"] == "bank" and created["account_name"] == "示例银行基本户"
    second = repo.create_fund_account({"kind": "bank", "display_name": "示例银行一般户"}, request_id=rid(), actor=SUPER)
    assert second["account_code"] == "100202"
    with pytest.raises(FinanceValidationError):
        repo.save_cash_category({"name": "转银行", "direction": "out", "counter_account": "100201"}, request_id=rid(), actor=SUPER)
    saved = repo.save_cash_category({"name": "收保险费", "direction": "in", "counter_account": "505101", "keywords": "保险，保费"},
                                    request_id=rid(), actor=SUPER)
    assert saved["keywords"] == "保险，保费"
    renamed = repo.update_fund_account(created["id"], {"display_name": "示例银行基本户A", "statement_opening_date": "2026-10-01",
                                                       "statement_opening_balance": "1000", "expected_revision": created["revision"]},
                                       request_id=rid(), actor=SUPER)
    assert renamed["account_name"] == "示例银行基本户A" and renamed["statement_opening_balance"] == "1000.0000"
    with pytest.raises(FinanceValidationError):
        repo.update_fund_account(created["id"], {"display_name": "x", "platform_account_id": "price_default",
                                                 "expected_revision": renamed["revision"]}, request_id=rid(), actor=SUPER)


def test_journal_posts_a_voucher_and_lists_with_running_balance(repo):  # noqa: F811
    start(repo)
    first = journal(repo)
    assert first["voucher_type"] == "journal" and first["status"] == "submitted" and not first["reviewed_at"]
    assert [(l["account_code"], l["debit"], l["credit"]) for l in first["lines"]] == [
        ("1001", "100.0000", "0.0000"), ("500101", "0.0000", "100.0000")]
    journal(repo, posting_date="2026-10-08", summary="买文具", direction="out", amount="30", category_id=category(repo, "报销")["id"],
            counterparty_name="示例文具店")
    post(repo, voucher(("1001", "50", ""), ("3001", "", "50"), date="2026-10-09"))
    listed = repo.list_journal(account_code="1001", month="2026-10")
    assert (listed["opening_balance"], listed["income"], listed["expense"], listed["closing_balance"]) == (
        "0.0000", "150.0000", "30.0000", "120.0000")
    assert [(r["summary"], r["balance"], r["source"], r["editable"]) for r in listed["rows"]] == [
        ("收现金运费", "100.0000", "journal", True), ("买文具", "70.0000", "journal", True), ("测试凭证", "120.0000", "voucher", False)]
    assert listed["rows"][1]["category_name"] == "报销" and listed["rows"][1]["counter_account"]["code"] == "560205"
    with pytest.raises(FinanceValidationError) as mismatch:
        journal(repo, direction="out")
    assert mismatch.value.code == "CATEGORY_DIRECTION_MISMATCH"
    with pytest.raises(FinanceError) as needs_party:
        journal(repo, category_id=category(repo, "收月结款")["id"])
    assert needs_party.value.code == "DIMENSION_REQUIRED"


def test_journal_edit_delete_and_transfer(repo):  # noqa: F811
    start(repo)
    created = journal(repo)
    form = repo.get_journal(created["id"])
    assert (form["direction"], form["amount"], form["account_code"]) == ("in", "100.0000", "1001")
    edited = repo.update_journal(created["id"], {**{k: form[k] for k in ("account_code", "posting_date", "summary", "direction",
                                                                       "category_id")}, "amount": "120",
                                                 "expected_revision": form["revision"]}, request_id=rid(), actor=ACTOR)
    assert edited["voucher_no"] == created["voucher_no"] and edited["total_debit"] == "120.0000"
    with pytest.raises(FinanceError) as from_voucher_page:
        repo.update_draft(created["id"], {"voucher_type": "manual", "posting_date": "2026-10-05", "summary": "x",
                                          "lines": [{"account_code": "1001", "debit": "1"}, {"account_code": "3001", "credit": "1"}],
                                          "expected_revision": edited["revision"]}, request_id=rid(), actor=ACTOR)
    assert from_voucher_page.value.code == "VOUCHER_NOT_EDITABLE"
    transfer = journal(repo, account_code="1001", direction="out", amount="40", summary="存现金到微信",
                       category_id=category(repo, "内部转出")["id"], transfer_account="101201")
    assert sorted((l["account_code"], l["debit"]) for l in transfer["lines"]) == [("1001", "0.0000"), ("101201", "40.0000")]
    assert repo.list_journal(account_code="101201", month="2026-10")["closing_balance"] == "40.0000"
    repo.delete_draft(transfer["id"], {"expected_revision": transfer["revision"]}, request_id=rid(), actor=ACTOR)
    assert repo.list_journal(account_code="101201", month="2026-10")["rows"] == []


def test_statement_file_mapping_and_dedup():
    rows = read_table("示例.csv", CSV)
    mapping = suggest_mapping(rows)
    assert mapping == {"header_row": 2, "date": 0, "summary": 1, "counterparty": 2, "income": 3, "expense": 4, "balance": 5,
                       "reference": 6}
    lines, errors = parse_rows(rows, parse_mapping(mapping))
    assert errors == [] and [(str(l["business_date"]), str(l["amount"])) for l in lines] == [
        ("2026-10-03", "500.0000"), ("2026-10-04", "-2.5000"), ("2026-10-06", "-300.0000"), ("2026-10-06", "-300.0000")]
    xlsx = write_xlsx("明细", [["日期", "交易金额", "用途"], ["2026-10-03", "18.5", "利息"], ["2026-10-04", "-3", "短信"]])
    rows = read_table("示例.xlsx", xlsx)
    lines, _ = parse_rows(rows, parse_mapping(suggest_mapping(rows)))
    assert [str(l["amount"]) for l in lines] == ["18.5000", "-3.0000"]
    with pytest.raises(FinanceValidationError):
        read_table("old.xls", b"\xd0\xcf\x11\xe0")
    with pytest.raises(FinanceValidationError):
        parse_mapping({"header_row": 1, "date": 0, "income": 1})


def test_import_reconcile_generate_and_balance_table(repo, database):  # noqa: F811
    start(repo)
    account = bank(repo, database)
    code = account["account_code"]
    repo.update_fund_account(account["id"], {"display_name": account["display_name"], "statement_opening_date": "2026-10-02",
                                             "statement_opening_balance": "1000", "expected_revision": account["revision"]},
                             request_id=rid(), actor=SUPER)
    post(repo, voucher((code, "1000", ""), ("3001", "", "1000"), date="2026-10-01"))
    preview = repo.preview_statement_file(code, file_name="示例.csv", data=CSV)
    assert preview["mapping"]["header_row"] == 2 and not preview["mapping_saved"] and preview["sample"]["line_count"] == 4
    result = repo.import_statement_file(code, file_name="示例.csv", data=CSV, mapping=preview["mapping"], request_id=rid(), actor=ACTOR)
    assert (result["imported"], result["skipped"]) == (4, 0)
    again = repo.import_statement_file(code, file_name="示例.csv", data=CSV, mapping=preview["mapping"], request_id=rid(), actor=ACTOR)
    assert (again["imported"], again["skipped"]) == (0, 4)
    assert repo.preview_statement_file(code, file_name="示例.csv", data=CSV)["mapping_saved"]
    # 日记账先录一笔货款，日期差 1 天，智能核对能对上；手续费日记账日期差 5 天对不上。
    journal(repo, account_code=code, posting_date="2026-10-04", summary="收货款", amount="500",
            category_id=category(repo, "收运费")["id"], counterparty_name="示例客户甲")
    journal(repo, account_code=code, posting_date="2026-10-09", summary="手续费", direction="out", amount="2.5",
            category_id=category(repo, "银行手续费")["id"])
    matched = repo.auto_reconcile(code, {"date_from": "2026-10-01", "date_to": "2026-10-31"}, request_id=rid(), actor=ACTOR)
    assert matched == {"matched": 1, "statements_left": 3}
    view = repo.reconcile_view(account_code=code, date_from="2026-10-01", date_to="2026-10-31")
    open_lines = [s for s in view["statements"] if not s["reconciled"]]
    assert [s["summary"] for s in open_lines] == ["手续费", "运输费结算", "运输费结算"]
    assert open_lines[0]["suggested_category_id"] == category(repo, "银行手续费")["id"]
    assert open_lines[1]["suggested_category_id"] == category(repo, "付干线运费")["id"]
    fee_entry = next(e for e in view["entries"] if e["summary"] == "手续费")
    with pytest.raises(FinanceError) as unequal:
        repo.manual_reconcile(code, {"line_ids": [open_lines[1]["id"]], "entry_ids": [fee_entry["id"]]}, request_id=rid(), actor=ACTOR)
    assert unequal.value.code == "RECONCILE_AMOUNT_MISMATCH"
    repo.manual_reconcile(code, {"line_ids": [open_lines[0]["id"]], "entry_ids": [fee_entry["id"]]}, request_id=rid(), actor=ACTOR)
    # 已核对的日记账不能改删。
    fee_voucher = repo.get_voucher(fee_entry["voucher_id"])
    with pytest.raises(FinanceError) as locked:
        repo.delete_draft(fee_voucher["id"], {"expected_revision": fee_voucher["revision"]}, request_id=rid(), actor=ACTOR)
    assert locked.value.code == "VOUCHER_RECONCILED"
    # 剩下两行运费结算：人确认收支类型后生成日记账并自动核对。
    generated = repo.generate_journals(code, {"items": [{"line_id": line["id"], "category_id": line["suggested_category_id"]}
                                                        for line in open_lines[1:]]}, request_id=rid(), actor=ACTOR)
    assert len(generated["created"]) == 2
    for item in generated["created"]:
        data = {"kind": "cash", "items": [{"id": item["registration_id"], "revision": 1}]}
        preview = repo.preview_import(data)[0]
        repo.commit_import({**data, "digest": preview["digest"]}, request_id=rid(), actor=ACTOR)
    view = repo.reconcile_view(account_code=code, date_from="2026-10-01", date_to="2026-10-31")
    assert view["counts"] == {"statements_open": 0, "entries_open": 1}  # 期初那笔 1000 是对账单期初，未核对
    table = repo.balance_reconciliation(account_code=code, as_of="2026-10-31")
    assert table["bank_balance"] == "897.5000" and table["book_balance"] == "897.5000"
    assert table["balanced"] and table["book_in_bank_not"]["total"] == "0.0000"  # 期初日之前的日记账不参与调节
    # 取消核对后回到未核对。
    repo.cancel_reconciliations(code, {"entry_ids": [fee_entry["id"]]}, request_id=rid(), actor=ACTOR)
    assert repo.reconcile_view(account_code=code, date_from="2026-10-01", date_to="2026-10-31")["counts"]["statements_open"] == 1
    table = repo.balance_reconciliation(account_code=code, as_of="2026-10-31")
    assert table["balanced"] and table["bank_out_book_not"]["total"] == "2.5000" and table["book_out_bank_not"]["total"] == "2.5000"
    checks = {c["key"]: c for c in repo.period_status("2026-10")["checks"]}
    assert checks["cash_reconciled"]["blocking"] is False


def test_cash_reports(repo):  # noqa: F811
    start(repo)
    journal(repo)
    journal(repo, posting_date="2026-10-08", summary="买文具", direction="out", amount="30", category_id=category(repo, "报销")["id"])
    journal(repo, direction="out", amount="20", summary="存微信", category_id=category(repo, "内部转出")["id"], transfer_account="101201")
    summary = repo.cash_summary(date_from="2026-10-01", date_to="2026-10-31")
    cash = next(g for g in summary["groups"] if g["kind"] == "cash")["rows"][0]
    assert (cash["income"], cash["expense"], cash["closing"], cash["in_count"], cash["out_count"]) == (
        "100.0000", "50.0000", "50.0000", 1, 2)
    assert summary["total"]["closing"] == "70.0000"
    flows = repo.cash_flows(date_from="2026-10-01", date_to="2026-10-31", query="文具")
    assert [r["summary"] for r in flows["rows"]] == ["买文具"]
    analysis = repo.cash_analysis(date_from="2026-10-01", date_to="2026-10-31")
    assert analysis["series"] == [{"bucket": "2026-10-05", "income": "100.0000", "expense": "0.0000"},
                                  {"bucket": "2026-10-08", "income": "0.0000", "expense": "30.0000"}]
    assert analysis["composition"]["out"] == [{"name": "报销", "amount": "30.0000"}]
