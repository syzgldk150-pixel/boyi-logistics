"""期末结转（财务第②期，迁移 104）on the isolated loopback MySQL."""
from __future__ import annotations

import os

import pytest

from shared.finance import FinanceActor, FinanceError, FinanceValidationError
from shared.finance.gl.transfer_formula import parse_formula
from tests.test_finance_gl_mysql import ACTOR, database, post, repo, require_loopback, rid, start, voucher  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")

SUPER = FinanceActor("1", "超级管理员", is_super_admin=True)
REVIEWER = FinanceActor("8", "测试主管")


def template(repo, kind_or_name, month="2026-10"):  # noqa: F811
    data = repo.measure_transfers(month)
    return next(t for t in data["templates"] if kind_or_name in (t["kind"], t["name"]))


def generate(repo, kind_or_name, month="2026-10", *, part=None, edit=None, basis=None, actor=ACTOR):  # noqa: F811
    """Save every proposal of one template as the page would (optionally edited); returns the saved vouchers."""

    saved = []
    while True:
        # The page measures again after each save (a 收入/支出 pair is two saves).
        found = template(repo, kind_or_name, month)
        proposal = next((p for p in found["proposals"] if part in (None, p["part"])), None)
        if proposal is None:
            return saved
        lines = [{k: v for k, v in line.items() if v not in (None, "")} for line in proposal["lines"]]
        body = {"posting_date": repo.measure_transfers(month)["posting_date"], "summary": proposal["summary"], "lines": lines}
        if edit:
            body = edit(body)
        saved.append(repo.generate_transfer({"template_id": found["id"], "month": month, "basis": basis or found["basis"],
                                             "voucher": body}, request_id=rid(), actor=actor))


def review_all(repo, month):  # noqa: F811
    pending = [v["id"] for v in repo.list_vouchers(month=month, status="unreviewed")]
    if pending:
        repo.review_vouchers({"ids": pending, "action": "review"}, request_id=rid(), actor=REVIEWER)


def _amount(text):
    return "" if text in (None, "", "0.0000") else text


def lines_of(saved):
    return sorted((line["account_code"], _amount(line["debit"]), _amount(line["credit"])) for line in saved["lines"])


def october(repo):  # noqa: F811
    start(repo)
    post(repo, voucher(("1001", "1000", ""), ("3001", "", "1000"), date="2026-10-01"))
    post(repo, voucher(("1001", "300", ""), ("500101", "", "300"), date="2026-10-05"))
    post(repo, voucher(("540101", "120", ""), ("1001", "", "120"), date="2026-10-06"))
    post(repo, voucher(("560201", "30", ""), ("1001", "", "30"), date="2026-10-20"))


def test_formula_parser_refuses_code_and_bad_input():
    assert parse_formula("期末余额(1123)/12") == ("/", ("fn", "期末余额", "1123"), ("num", 12))
    assert parse_formula("借贷差额") == "借贷差额"
    for bad in ("__import__('os')", "期末余额(1123", "1 +", "借贷差额*2", "期末余额(abc)"):
        with pytest.raises(FinanceValidationError):
            parse_formula(bad)


def test_profit_loss_transfer_is_manual_reviewed_and_close_checks_it(repo):  # noqa: F811
    october(repo)
    pl = template(repo, "profit_loss")
    assert pl["is_builtin"] and pl["pending_total"] == "450.0000" and pl["already_total"] == "0.0000"
    review_all(repo, "2026-10")
    checks = {c["key"]: c for c in repo.period_status("2026-10")["checks"]}
    assert not checks["profit_loss_transferred"]["ok"] and "500101" in checks["profit_loss_transferred"]["detail"]
    with pytest.raises(FinanceError) as refused:
        repo.close_period("2026-10", {}, request_id=rid(), actor=SUPER)
    assert refused.value.code == "PERIOD_CHECKS_FAILED"
    [saved] = generate(repo, "profit_loss")
    assert saved["voucher_type"] == "closing" and saved["status"] == "submitted" and not saved["reviewed_at"]
    assert saved["ref_type"] == "transfer_template" and saved["deletable"] and not saved["editable"]
    assert lines_of(saved) == [("3103", "", "150.0000"), ("500101", "300.0000", ""), ("540101", "", "120.0000"),
                               ("560201", "", "30.0000")]
    assert repo.profit_loss("2026-10")["net_profit"] == "150.0000"  # closing vouchers stay out of the 利润表
    after = template(repo, "profit_loss")
    assert after["proposals"] == [] and after["already_total"] == "450.0000" and after["vouchers"][0]["id"] == saved["id"]
    status = repo.period_status("2026-10")
    assert not status["can_close"] and [c["key"] for c in status["checks"] if not c["ok"] and c["blocking"]] == ["all_reviewed"]
    review_all(repo, "2026-10")
    closed = repo.close_period("2026-10", {}, request_id=rid(), actor=SUPER)
    assert closed["closing_voucher_id"] == saved["id"] and closed["net_profit"] == "150.0000"
    # Reopen keeps the hand-made transfer voucher.
    repo.reopen_period("2026-10", {"reason": "补记"}, request_id=rid(), actor=SUPER)
    assert repo.get_voucher(saved["id"])["status"] == "submitted"


def test_rerun_transfers_only_the_difference(repo):  # noqa: F811
    october(repo)
    [first] = generate(repo, "profit_loss")
    post(repo, voucher(("560201", "10", ""), ("1001", "", "10"), date="2026-10-25"))
    pl = template(repo, "profit_loss")
    assert pl["pending_total"] == "10.0000" and pl["already_total"] == "450.0000"
    [second] = generate(repo, "profit_loss")
    assert lines_of(second) == [("3103", "10.0000", ""), ("560201", "", "10.0000")]
    assert repo.get_voucher(first["id"])["status"] == "submitted"  # the first transfer is left as it was
    assert template(repo, "profit_loss")["proposals"] == []
    tb = {row["code"]: row for row in repo.trial_balance("2026-10")["rows"]}
    assert tb["3103"]["closing_credit"] == "140.0000"


def test_stale_basis_is_refused_and_unreviewed_transfer_can_be_deleted(repo):  # noqa: F811
    october(repo)
    stale = template(repo, "profit_loss")
    generate(repo, "profit_loss")
    proposal = stale["proposals"][0]
    with pytest.raises(FinanceError) as changed:  # a second person measured before the first saved
        repo.generate_transfer({"template_id": stale["id"], "month": "2026-10", "basis": stale["basis"], "voucher": {
            "posting_date": "2026-10-31", "summary": proposal["summary"],
            "lines": [{k: v for k, v in line.items() if v not in (None, "")} for line in proposal["lines"]]}},
            request_id=rid(), actor=ACTOR)
    assert changed.value.code == "TRANSFER_BASIS_CHANGED"
    saved = repo.get_voucher(template(repo, "profit_loss")["vouchers"][0]["id"])
    with pytest.raises(FinanceError) as no_edit:
        repo.update_draft(saved["id"], {**voucher(("1001", "1", ""), ("3001", "", "1"), date="2026-10-31"),
                                        "expected_revision": saved["revision"]}, request_id=rid(), actor=ACTOR)
    assert no_edit.value.code == "VOUCHER_NOT_EDITABLE"
    repo.delete_draft(saved["id"], {"expected_revision": saved["revision"]}, request_id=rid(), actor=ACTOR)
    assert template(repo, "profit_loss")["pending_total"] == "450.0000"


def test_separate_income_and_expense_and_edit_before_saving(repo):  # noqa: F811
    october(repo)
    pl = template(repo, "profit_loss")
    repo.save_transfer_template({"id": pl["id"], "expected_revision": pl["revision"], "summary": "结转 {月份}",
                                 "content": {"separate": True}, "is_active": True, "sort_order": pl["sort_order"]},
                                request_id=rid(), actor=SUPER)

    def renamed(body):
        return {**body, "summary": body["summary"] + "（人工改）", "attachment_count": 1}

    income, expense = generate(repo, "profit_loss", edit=renamed)
    assert income["summary"] == "结转 2026-10（收入）（人工改）" and income["attachment_count"] == 1
    assert lines_of(income) == [("3103", "", "300.0000"), ("500101", "300.0000", "")]
    assert lines_of(expense) == [("3103", "150.0000", ""), ("540101", "", "120.0000"), ("560201", "", "30.0000")]


def test_mapping_allocates_unassigned_expense_to_sites(repo):  # noqa: F811
    start(repo)
    post(repo, voucher(("560202", "1000", ""), ("1001", "", "1000"), date="2026-10-03"))
    post(repo, voucher(("560202", "50", "", {"site_code": "示例网点乙"}), ("1001", "", "50"), date="2026-10-04"))
    body = {"code": "Z01", "name": "房租分摊到网点", "kind": "mapping", "summary": "房租分摊 {月份}",
            "content": {"source": {"account_code": "560202", "value": "balance", "filter": "no_site"},
                        "targets": [{"account_code": "", "site_code": "示例网点甲", "ratio": "33.33"},
                                    {"account_code": "", "site_code": "示例网点乙", "ratio": "66.67"}]}}
    with pytest.raises(FinanceError) as only_super:
        repo.save_transfer_template(body, request_id=rid(), actor=ACTOR)
    assert only_super.value.code == "SUPER_ADMIN_REQUIRED"
    with pytest.raises(FinanceValidationError):
        repo.save_transfer_template({**body, "content": {**body["content"], "source": {**body["content"]["source"], "filter": "none"}}},
                                    request_id=rid(), actor=SUPER)
    repo.save_transfer_template(body, request_id=rid(), actor=SUPER)
    [saved] = generate(repo, "房租分摊到网点")
    assert saved["voucher_type"] == "transfer" and saved["summary"] == "房租分摊 2026-10"
    by_site = sorted((line["site_code"] or "", _amount(line["debit"]), _amount(line["credit"])) for line in saved["lines"])
    assert by_site == [("", "", "1000.0000"), ("示例网点乙", "666.7000", ""), ("示例网点甲", "333.3000", "")]
    assert template(repo, "房租分摊到网点")["proposals"] == []
    split = repo.profit_loss("2026-10", split="site_code")
    assert split  # the 利润表 counts the allocation like any other voucher


def test_formula_amortizes_prepaid_and_balancing_line(repo):  # noqa: F811
    start(repo)
    party = repo.create_party({"party_type": "supplier", "name": "示例房东"}, request_id=rid(), actor=ACTOR)["id"]
    post(repo, voucher(("112301", "1200", "", {"party_id": party}), ("1001", "", "1200"), date="2026-10-02"))
    repo.save_transfer_template({"code": "Z02", "name": "摊销预付房租", "kind": "formula", "summary": "摊销预付 {月份}",
                                 "content": {"lines": [
                                     {"account_code": "560202", "direction": "debit", "formula": "期末余额(1123)/12"},
                                     {"account_code": "112301", "direction": "credit", "formula": "借贷差额",
                                      "party_id": party}]}},
                                request_id=rid(), actor=SUPER)
    [saved] = generate(repo, "摊销预付房租")
    assert lines_of(saved) == [("112301", "", "100.0000"), ("560202", "100.0000", "")]
    assert template(repo, "摊销预付房租")["proposals"] == []  # own vouchers are left out of 期末余额


def test_december_year_end_transfer_is_required(repo):  # noqa: F811
    start(repo, "2026-12")
    post(repo, voucher(("1001", "80", ""), ("500101", "", "80"), date="2026-12-03"))
    assert template(repo, "year_end", "2026-12")["pending_total"] == "0.0000"
    generate(repo, "profit_loss", "2026-12")
    checks = {c["key"]: c for c in repo.period_status("2026-12")["checks"]}
    assert checks["profit_loss_transferred"]["ok"] and not checks["year_end_transferred"]["ok"]
    [year_end] = generate(repo, "year_end", "2026-12")
    assert lines_of(year_end) == [("3103", "80.0000", ""), ("310401", "", "80.0000")]
    review_all(repo, "2026-12")
    closed = repo.close_period("2026-12", {}, request_id=rid(), actor=SUPER)
    assert closed["year_end_voucher_id"] == year_end["id"]
    assert not template(repo, "year_end", "2026-11")["applicable"]


def test_template_code_is_required_and_unique(repo):  # noqa: F811
    body = {"name": "摊销甲", "kind": "formula", "content": {"lines": [
        {"account_code": "560202", "direction": "debit", "formula": "100"},
        {"account_code": "1001", "direction": "credit", "formula": "借贷差额"}]}}
    with pytest.raises(FinanceValidationError) as missing:
        repo.save_transfer_template(body, request_id=rid(), actor=SUPER)
    assert missing.value.code == "TRANSFER_CODE_REQUIRED"
    with pytest.raises(FinanceValidationError) as taken:
        repo.save_transfer_template({**body, "code": "S01"}, request_id=rid(), actor=SUPER)
    assert taken.value.code == "TRANSFER_CODE_TAKEN"
    saved = repo.save_transfer_template({**body, "code": "Z09"}, request_id=rid(), actor=SUPER)
    assert saved["code"] == "Z09"
    codes = [t["code"] for t in repo.list_transfer_templates()]
    assert {"S01", "S02", "S03", "S09", "S10", "Z09"} <= set(codes)


def test_measure_only_ticked_templates(repo):  # noqa: F811
    october(repo)
    pl = template(repo, "profit_loss")
    data = repo.measure_transfers("2026-10", [pl["id"]])
    by_kind = {t["kind"]: t for t in data["templates"]}
    assert by_kind["profit_loss"]["measured"] and by_kind["profit_loss"]["pending_total"] == "450.0000"
    assert not by_kind["vat"]["measured"] and by_kind["vat"]["pending_total"] is None


def test_vat_surtax_and_income_tax_are_accrued(repo):  # noqa: F811
    start(repo, "2026-09")
    # 含税收入 10100，小规模 1%：增值税 = 10100 × 1 ÷ 101 = 100
    post(repo, voucher(("1001", "10100", ""), ("500101", "", "10100", {"site_code": "示例网点甲"}), date="2026-09-05"))
    post(repo, voucher(("540101", "4000", ""), ("1001", "", "4000"), date="2026-09-06"))
    [vat] = generate(repo, "vat", "2026-09")
    assert vat["voucher_type"] == "transfer"
    assert lines_of(vat) == [("222101", "", "100.0000"), ("500101", "100.0000", "")]
    assert vat["lines"][0]["site_code"] == "示例网点甲"  # 按网点拆出
    # 附加税按月：基数 100 × 0.5% / 1.5% / 1%
    [surtax] = generate(repo, "surtax", "2026-09")
    assert lines_of(surtax) == [("222102", "", "0.5000"), ("222103", "", "1.5000"), ("222104", "", "1.0000"),
                                ("5403", "3.0000", "")]
    # 所得税（9 月是季末）：利润总额 10000 − 4000 − 3 = 5997；小微 25% × 20% = 299.85
    [tax] = generate(repo, "income_tax", "2026-09")
    assert lines_of(tax) == [("222105", "", "299.8500"), ("5801", "299.8500", "")]
    rows = {row["key"]: row for row in repo.profit_loss("2026-09")["rows"]}
    assert rows["taxes"]["month"] == "3.0000" and rows["income_tax"]["month"] == "299.8500"
    assert rows["net_profit"]["month"] == "5697.1500"
    for kind in ("vat", "surtax", "income_tax"):
        assert template(repo, kind, "2026-09")["proposals"] == []
    assert not template(repo, "income_tax", "2026-10")["applicable"]  # 按季：10 月不做


def test_income_tax_brackets_and_fixed_rate():
    from decimal import Decimal

    from shared.finance.gl.tax_transfers import income_tax_for, parse_tax_content

    small = parse_tax_content("income_tax", {"method": "small", "expense_account": "5801", "payable_account": "222105",
                                             "brackets": [{"upto": "3000000", "ratio": "25", "rate": "20"}]})
    assert income_tax_for(Decimal("1000000"), small) == Decimal("50000.00")
    assert income_tax_for(Decimal("3000001"), small) == Decimal("750000.25")  # 超过上限全额 25%
    assert income_tax_for(Decimal("-5"), small) == 0
    fixed = {**small, "method": "fixed", "fixed_rate": "25"}
    assert income_tax_for(Decimal("400"), fixed) == Decimal("100.00")
    with pytest.raises(FinanceValidationError):
        parse_tax_content("income_tax", {**small, "brackets": [{"upto": "100", "ratio": "25", "rate": "20"},
                                                               {"upto": "50", "ratio": "50", "rate": "20"}]})


def test_flagged_voucher_blocks_close_and_groups_are_listed(repo):  # noqa: F811
    october(repo)
    for kind in ("vat", "surtax", "profit_loss"):
        generate(repo, kind)
    review_all(repo, "2026-10")
    status = repo.period_status("2026-10")
    assert status["can_close"], [c for c in status["checks"] if not c["ok"]]
    groups = {g["key"]: g for g in status["groups"]}
    assert list(groups) == ["assets", "transfer", "aging", "expense", "other"]
    assert groups["transfer"]["blocking"] == 0 and groups["assets"]["total"] == 4
    target = repo.list_vouchers(month="2026-10")[0]
    with pytest.raises(FinanceValidationError):
        repo.flag_voucher_error(target["id"], {"action": "flag", "reason": "", "expected_revision": target["revision"]},
                                request_id=rid(), actor=REVIEWER)
    flagged = repo.flag_voucher_error(target["id"], {"action": "flag", "reason": "科目选错",
                                                     "expected_revision": target["revision"]}, request_id=rid(), actor=REVIEWER)
    assert flagged["error_note"] == "科目选错" and flagged["error_flagged_by"] == "测试主管"
    assert [v["id"] for v in repo.list_vouchers(month="2026-10", status="flagged")] == [target["id"]]
    status = repo.period_status("2026-10")
    assert not status["can_close"] and {g["key"]: g for g in status["groups"]}["other"]["blocking"] == 1
    with pytest.raises(FinanceError):
        repo.close_period("2026-10", {}, request_id=rid(), actor=SUPER)
    repo.flag_voucher_error(target["id"], {"action": "clear", "expected_revision": flagged["revision"]},
                            request_id=rid(), actor=REVIEWER)
    assert repo.period_status("2026-10")["can_close"]


def test_asset_deficit_and_expense_limits_only_remind(repo):  # noqa: F811
    start(repo)
    post(repo, voucher(("1001", "1000", ""), ("500101", "", "1000"), date="2026-10-02"))
    post(repo, voucher(("560206", "100", ""), ("1002", "", "100"), date="2026-10-03"))  # 银行赤字
    checks = {c["key"]: c for c in repo.period_status("2026-10")["checks"]}
    assert not checks["asset_1002"]["ok"] and not checks["asset_1002"]["blocking"] and "100.00" in checks["asset_1002"]["detail"]
    # 招待费 100：60% = 60，收入 5‰ = 5 → 可扣 5，调增 95
    assert not checks["entertainment"]["ok"] and "需纳税调增 95.00" in checks["entertainment"]["detail"]
    rules = repo.get_close_rules()
    assert rules["rules"]["aging_days"] == 365
    with pytest.raises(FinanceError) as only_super:
        repo.save_close_rules({"rules": rules["rules"], "expected_revision": rules["revision"]}, request_id=rid(), actor=ACTOR)
    assert only_super.value.code == "SUPER_ADMIN_REQUIRED"
    changed = repo.save_close_rules({"rules": {**rules["rules"], "asset_accounts": ["1001"], "entertainment_account": ""},
                                     "expected_revision": rules["revision"]}, request_id=rid(), actor=SUPER)
    assert changed["revision"] == rules["revision"] + 1
    keys = {c["key"] for c in repo.period_status("2026-10")["checks"]}
    assert "asset_1002" not in keys and "entertainment" not in keys
