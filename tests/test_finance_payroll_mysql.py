"""工资（财务第⑤期，迁移 107）：部门、员工、工资表、计提（期末结转 S07）与发放."""
from __future__ import annotations


import pytest

from shared.finance import FinanceActor, FinanceError, FinanceValidationError
from tests.test_finance_gl_mysql import ACTOR, database, post, repo, require_loopback, rid, start, voucher  # noqa: F401
from tests.test_finance_transfers_mysql import generate, template

SUPER = FinanceActor("1", "超级管理员", is_super_admin=True)


def setup_social(repo):  # noqa: F811
    items = repo.payroll_setup()["social_items"]
    rates = {"pension": ("16", "8"), "injury": ("0.4", None), "housing_fund": ("5", "5")}
    body = [{"code": s["code"], "base": "5000" if s["code"] in rates else None,
             "company_rate": rates.get(s["code"], (None, None))[0], "personal_rate": rates.get(s["code"], (None, None))[1],
             "expected_revision": s["revision"]} for s in items]
    repo.save_social_items({"items": body}, request_id=rid(), actor=SUPER)


def office(repo):  # noqa: F811
    return next(d for d in repo.payroll_setup()["departments"] if d["name"] == "办公室")


def items(repo):  # noqa: F811
    return {i["name"]: i["id"] for i in repo.payroll_setup()["items"]}


def hire(repo, name, **extra):  # noqa: F811
    body = {"name": name, "department_id": office(repo)["id"], "join_month": "2026-01", **extra}
    return repo.save_employee(None, body, request_id=rid(), actor=ACTOR)


def fill(repo, month, amounts):  # noqa: F811
    sheet = repo.get_payroll(month)
    lines = [{"employee_id": line["employee_id"], "items": {str(k): v for k, v in amounts.get(line["name"], {}).items()}}
             for line in sheet["lines"]]
    repo.save_payroll(month, {"lines": lines, "expected_revision": sheet["revision"]}, request_id=rid(), actor=ACTOR)
    return repo.get_payroll(month)


def test_seeded_setup_and_accounts(repo):  # noqa: F811
    setup = repo.payroll_setup()
    assert setup["settings"]["wage_payable"] == "221101" and setup["settings"]["tax_account"] == "222106"
    assert [i["name"] for i in setup["items"]] == ["基本工资", "津贴", "绩效", "扣款"]
    assert len(setup["social_items"]) == 7 and all(s["company_rate"] is None for s in setup["social_items"])
    assert office(repo)["wage_account"] == "560201"
    accounts = {a["code"]: a for a in repo.list_accounts()}
    assert accounts["2211"]["is_group"] and accounts["221102"]["parent_code"] == "2211"
    with pytest.raises(FinanceError) as refused:
        repo.save_social_items({"items": []}, request_id=rid(), actor=ACTOR)
    assert refused.value.code == "SUPER_ADMIN_REQUIRED"


def test_sheet_computes_tax_and_accrues_then_pays(repo):  # noqa: F811
    start(repo)
    setup_social(repo)
    hire(repo, "示例员工甲", special_deduction="1000")
    hire(repo, "示例员工乙", social_enabled=False)
    ids = items(repo)
    repo.create_payroll({"month": "2026-10"}, request_id=rid(), actor=ACTOR)
    sheet = fill(repo, "2026-10", {"示例员工甲": {ids["基本工资"]: "9000", ids["绩效"]: "1000"},
                                   "示例员工乙": {ids["基本工资"]: "4000", ids["扣款"]: "100"}})
    first = next(line for line in sheet["lines"] if line["name"] == "示例员工甲")
    # 个人 8%+5% of 5000 = 650；10000−5000−650−1000=3350 → 100.50
    assert (first["gross"], first["personal_total"], first["tax_reference"]) == ("10000.00", "650.00", "100.50")
    assert first["net"] == "9249.50" and first["company_social"] == "820.00" and first["company_fund"] == "250.00"
    assert sheet["totals"]["gross"] == "13900.00" and sheet["editable"]

    found = template(repo, "payroll_accrual")
    assert found["pending_total"] == "14970.0000"  # 13900 + 820 + 250
    generate(repo, "payroll_accrual")
    sheet = repo.get_payroll("2026-10")
    assert sheet["accrued"] and not sheet["editable"]
    with pytest.raises(FinanceError) as refused:
        repo.save_payroll("2026-10", {"lines": [], "expected_revision": sheet["revision"]}, request_id=rid(), actor=ACTOR)
    assert refused.value.code == "PAYROLL_LOCKED"

    with pytest.raises(FinanceValidationError):
        repo.pay_payroll("2026-10", {"fund_account": "1001", "posting_date": "2026-09-30", "expected_revision": sheet["revision"]},
                         request_id=rid(), actor=ACTOR)
    paid = repo.pay_payroll("2026-10", {"fund_account": "1001", "posting_date": "2026-10-31", "expected_revision": sheet["revision"]},
                            request_id=rid(), actor=ACTOR)
    lines = {(line["account_code"], line["debit"], line["credit"]) for line in paid["lines"]}
    assert ("221101", "13900.0000", "0.0000") in lines and ("224102", "0.0000", "650.0000") in lines
    assert ("222106", "0.0000", "100.5000") in lines and ("1001", "0.0000", "13149.5000") in lines
    with pytest.raises(FinanceError):
        repo.delete_draft(paid["id"], {"expected_revision": paid["revision"]}, request_id=rid(), actor=ACTOR)
    accrual = repo.get_payroll("2026-10")["accrual_vouchers"][0]
    detail = repo.get_voucher(accrual["id"])
    with pytest.raises(FinanceError) as refused:
        repo.delete_draft(accrual["id"], {"expected_revision": detail["revision"]}, request_id=rid(), actor=ACTOR)
    assert refused.value.code == "PAYROLL_PAID"

    sheet = repo.get_payroll("2026-10")
    repo.delete_payroll_payment("2026-10", {"expected_revision": sheet["revision"]}, request_id=rid(), actor=ACTOR)
    assert not repo.get_payroll("2026-10")["paid"]
    assert repo.trial_balance("2026-10")["balanced"]


def test_second_month_uses_cumulative_tax_and_copy_previous(repo):  # noqa: F811
    start(repo)
    setup_social(repo)
    hire(repo, "示例员工丙", social_enabled=False)
    ids = items(repo)
    repo.create_payroll({"month": "2026-10"}, request_id=rid(), actor=ACTOR)
    fill(repo, "2026-10", {"示例员工丙": {ids["基本工资"]: "40000"}})
    with pytest.raises(FinanceError) as refused:
        repo.create_payroll({"month": "2026-09"}, request_id=rid(), actor=ACTOR)
    assert refused.value.code == "PAYROLL_NOT_LATEST"
    repo.create_payroll({"month": "2026-11", "copy_previous": True}, request_id=rid(), actor=ACTOR)
    november = repo.get_payroll("2026-11")
    line = november["lines"][0]
    assert line["items"] == {str(ids["基本工资"]): "40000.00"}
    # 10 月：35000×3% = 1050；11 月累计 80000−10000=70000 → 4480−1050 = 3430
    assert line["tax_reference"] == "3430.00" and line["tax_detail"]["withheld"] == "1050.00"
    assert not repo.get_payroll("2026-10")["editable"]

    edited = {"employee_id": line["employee_id"], "items": line["items"], "tax_final": "3400"}
    repo.save_payroll("2026-11", {"lines": [edited], "expected_revision": november["revision"]}, request_id=rid(), actor=ACTOR)
    saved = repo.get_payroll("2026-11")["lines"][0]
    assert saved["tax_final"] == "3400.00" and saved["tax_overridden"] and saved["net"] == "36600.00"
    summary = repo.payroll_summary(2026)
    assert [r["month"] for r in summary["rows"]] == ["2026-10", "2026-11"] and summary["total"]["gross"] == "80000.00"


def test_opening_cumulative_and_employee_rules(repo):  # noqa: F811
    start(repo)
    created = hire(repo, "示例员工丁", social_enabled=False,
                   opening={"year": 2026, "months": 9, "income": "90000", "social": "0", "special": "0", "tax": "1350"})
    assert created["code"] == "000001"
    repo.create_payroll({"month": "2026-10"}, request_id=rid(), actor=ACTOR)
    sheet = fill(repo, "2026-10", {"示例员工丁": {items(repo)["基本工资"]: "10000"}})
    # 累计 100000−50000=50000 → 50000×10%−2520=2480，已扣 1350 → 1130
    assert sheet["lines"][0]["tax_reference"] == "1130.00"
    employee = next(e for e in repo.list_employees() if e["name"] == "示例员工丁")
    with pytest.raises(FinanceError) as refused:
        repo.delete_employee(employee["id"], {"expected_revision": employee["revision"]}, request_id=rid(), actor=ACTOR)
    assert refused.value.code == "EMPLOYEE_USED"
    with pytest.raises(FinanceError) as refused:
        repo.delete_payroll_item(items(repo)["基本工资"], {"expected_revision": 1}, request_id=rid(), actor=SUPER)
    assert refused.value.code == "PAYROLL_ITEM_USED"
    dept = office(repo)
    with pytest.raises(FinanceError) as refused:
        repo.delete_department(dept["id"], {"expected_revision": dept["revision"]}, request_id=rid(), actor=SUPER)
    assert refused.value.code == "DEPARTMENT_USED"
    sheet = repo.get_payroll("2026-10")
    repo.delete_payroll("2026-10", {"expected_revision": sheet["revision"]}, request_id=rid(), actor=ACTOR)
    assert not repo.get_payroll("2026-10")["exists"]
