"""固定资产（财务第④期，迁移 106）on the isolated loopback MySQL：卡片、购入凭证、计提折旧、清理、变动、对账。"""
from __future__ import annotations

import os

import pytest

from shared.finance import FinanceActor, FinanceError, FinanceValidationError
from tests.test_finance_gl_mysql import ACTOR, database, post, repo, require_loopback, rid, start, voucher  # noqa: F401
from tests.test_finance_transfers_mysql import generate, lines_of, template

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")

SUPER = FinanceActor("1", "超级管理员", is_super_admin=True)
REVIEWER = FinanceActor("8", "测试主管")


def category(repo, name):  # noqa: F811
    return next(c for c in repo.list_asset_categories() if c["name"] == name)


def new_card(repo, **fields):  # noqa: F811
    body = {"name": "示例笔记本电脑", "category_id": category(repo, "电子设备")["id"], "start_date": "2026-10-10",
            "entry_month": "2026-10", "original_value": "36000", "department": "财务部", **fields}
    return repo.create_asset(body, request_id=rid(), actor=ACTOR)


def purchase(repo, asset, counter="1001"):  # noqa: F811
    change = next(c for c in repo.list_asset_changes(asset["entry_month"])["changes"] if c["asset_id"] == asset["id"])
    return repo.generate_asset_voucher(change["id"], {"counter_account": counter}, request_id=rid(), actor=ACTOR)


def test_seeded_categories_templates_and_accounts(repo):  # noqa: F811
    categories = {c["name"]: c for c in repo.list_asset_categories()}
    assert categories["电子设备"]["months"] == 36 and categories["运输工具"]["months"] == 48
    assert {c["expense_account"] for c in categories.values()} == {"560209"}
    assert {c["residual_rate"] for c in categories.values()} == {"5.00"}
    kinds = {t["kind"]: t for t in repo.list_transfer_templates()}
    assert kinds["depreciation"]["code"] == "S05" and kinds["asset_clearing"]["content"]["loss_account"] == "571102"
    names = {c["name"]: c for c in repo.list_cash_categories()}
    assert names["处置资产收入"]["counter_account"] == "1606" and names["资产清理费用"]["direction"] == "out"
    with pytest.raises(FinanceError) as refused:
        repo.save_asset_category({"code": "09", "name": "x", "method": "none", "months": 12, "residual_rate": "0",
                                  "expense_account": "560209", "accum_account": "1602"}, request_id=rid(), actor=ACTOR)
    assert refused.value.code == "SUPER_ADMIN_REQUIRED"


def test_card_purchase_depreciation_disposal_and_clearing(repo):  # noqa: F811
    start(repo)
    asset = new_card(repo)
    assert asset["code"] == "000001" and asset["method"] == "straight_line" and asset["months"] == 36 and asset["fresh"]
    assert asset["expense_account"] == "560209" and not asset["is_original"]
    # 购入凭证：借 1601、贷所选科目；凭证页不能改、删、作废
    bought = purchase(repo, asset)
    assert lines_of(bought) == [("1001", "", "36000.0000"), ("1601", "36000.0000", "")]
    with pytest.raises(FinanceError) as from_voucher_page:
        repo.delete_draft(bought["id"], {"expected_revision": bought["revision"]}, request_id=rid(), actor=ACTOR)
    assert from_voucher_page.value.code == "VOUCHER_NOT_EDITABLE"
    with pytest.raises(FinanceError):
        repo.cancel_voucher(bought["id"], {"expected_revision": bought["revision"], "reason": "x"}, request_id=rid(), actor=SUPER)
    october = repo.list_assets("2026-10")
    assert october["rows"][0]["this_month"] == "0.0000"  # 当月增加当月不提
    assert repo.asset_reconcile("2026-10")["balanced"]
    assert not template(repo, "depreciation")["proposals"]
    # 11 月计提 950 = (36000 − 1800) / 36
    saved = generate(repo, "depreciation", "2026-11")
    assert len(saved) == 1 and lines_of(saved[0]) == [("1602", "", "950.0000"), ("560209", "950.0000", "")]
    november = repo.list_assets("2026-11")["rows"][0]
    assert (november["this_month"], november["generated"], november["accumulated_end"], november["net_value"]) == (
        "950.0000", True, "950.0000", "35050.0000")
    assert not template(repo, "depreciation", "2026-11")["proposals"]
    assert not repo.get_asset(asset["id"])["fresh"]
    with pytest.raises(FinanceError) as locked:
        repo.delete_asset(asset["id"], {"expected_revision": repo.get_asset(asset["id"])["revision"]}, request_id=rid(), actor=ACTOR)
    assert locked.value.code == "ASSET_IN_USE"
    # 12 月清理：先要生成 12 月折旧
    current = repo.get_asset(asset["id"])
    with pytest.raises(FinanceError) as pending:
        repo.dispose_asset(asset["id"], {"month": "2026-12", "expected_revision": current["revision"]}, request_id=rid(), actor=ACTOR)
    assert pending.value.code == "ASSET_DEPRECIATION_PENDING"
    generate(repo, "depreciation", "2026-12")
    disposed = repo.dispose_asset(asset["id"], {"month": "2026-12", "expected_revision": current["revision"]}, request_id=rid(), actor=ACTOR)
    assert disposed["status"] == "disposed" and disposed["can_undo"]
    change = disposed["changes"][-1]
    disposal_voucher = repo.get_voucher(change["voucher"]["id"])
    assert lines_of(disposal_voucher) == [("1601", "", "36000.0000"), ("1602", "1900.0000", ""), ("1606", "34100.0000", "")]
    assert repo.asset_reconcile("2026-12")["balanced"]
    # 卖了 30000：日记账记入 1606，再结转清理净损失 4100 到营业外支出
    repo.create_journal({"account_code": "1001", "posting_date": "2026-12-20", "summary": "卖旧电脑", "direction": "in", "amount": "30000",
                         "category_id": next(c for c in repo.list_cash_categories() if c["name"] == "处置资产收入")["id"]},
                        request_id=rid(), actor=ACTOR)
    cleared = generate(repo, "asset_clearing", "2026-12")
    assert lines_of(cleared[0]) == [("1606", "", "4100.0000"), ("571102", "4100.0000", "")]
    # 撤销清理：凭证未审核时删除凭证并恢复在用
    with pytest.raises(FinanceError) as not_latest:
        repo.undo_asset_change(asset["id"], {"expected_revision": disposed["revision"], "change_id": disposed["changes"][0]["id"]},
                               request_id=rid(), actor=ACTOR)
    assert not_latest.value.code == "ASSET_CHANGE_NOT_LATEST"
    assert next(c for c in repo.list_asset_changes("2026-12")["changes"] if c["change_type"] == "dispose")["can_undo"]
    restored = repo.undo_asset_change(asset["id"], {"expected_revision": disposed["revision"], "change_id": change["id"]},
                                      request_id=rid(), actor=ACTOR)
    assert restored["status"] == "in_use" and repo.get_voucher(disposal_voucher["id"])["status"] == "deleted"
    december = repo.list_assets("2026-12")["rows"][0]
    assert december["accumulated_end"] == "1900.0000" and december["year_to_date"] == "1900.0000"


def test_depreciation_amounts_must_match_cards_and_deleting_the_voucher_reopens_the_month(repo):  # noqa: F811
    start(repo)
    asset = new_card(repo)
    purchase(repo, asset)

    def doubled(body):
        for line in body["lines"]:
            for side in ("debit", "credit"):
                if line.get(side):
                    line[side] = "1900"
        return body

    with pytest.raises(FinanceError) as mismatch:
        generate(repo, "depreciation", "2026-11", edit=doubled)
    assert mismatch.value.code == "ASSET_DEPRECIATION_MISMATCH"
    saved = generate(repo, "depreciation", "2026-11")[0]
    repo.delete_draft(saved["id"], {"expected_revision": saved["revision"]}, request_id=rid(), actor=ACTOR)
    row = repo.list_assets("2026-11")["rows"][0]
    assert (row["generated"], row["this_month"], row["pending"]) == (False, "950.0000", "950.0000")
    assert template(repo, "depreciation", "2026-11")["proposals"]


def test_original_card_opening_value_and_value_change(repo):  # noqa: F811
    start(repo)
    hint = repo.opening_hint({"start_date": "2025-12-20", "entry_month": "2026-10", "method": "straight_line", "original_value": "36000",
                              "months": 36, "residual_rate": "5"})
    assert hint == {"months_used": 9, "accumulated": "8550.0000"}
    asset = new_card(repo, start_date="2025-12-20", opening_accumulated="8550")
    assert asset["is_original"] and asset["purchase_recorded"]
    change = repo.list_asset_changes("2026-10")["changes"][0]
    assert not change["can_generate"] and change["no_voucher_reason"] == "原始卡片的购入在期初余额里"
    with pytest.raises(FinanceValidationError):
        new_card(repo, opening_accumulated="100")  # 本期新增没有期初累计折旧
    assert repo.list_assets("2026-10")["rows"][0]["this_month"] == "950.0000"
    # 期初余额没录 1601/1602：对账不平，结账只提醒
    status = repo.period_status("2026-10")
    item = next(c for c in status["checks"] if c["key"] == "fixed_assets_reconciled")
    assert not item["ok"] and not item["blocking"] and item["group"] == "other"
    # 原值调整：10 月调到 40000，凭证在“变动·生成凭证”里生成；之后按剩余月数摊
    changed = repo.change_asset(asset["id"], {"type": "value", "month": "2026-10", "original_value": "40000",
                                              "expected_revision": asset["revision"]}, request_id=rid(), actor=ACTOR)
    value_change = next(c for c in repo.list_asset_changes("2026-10")["changes"] if c["change_type"] == "value")
    assert value_change["can_generate"] and value_change["amount"] == "4000.0000"
    adjusted = repo.generate_asset_voucher(value_change["id"], {"counter_account": "1001"}, request_id=rid(), actor=ACTOR)
    assert lines_of(adjusted) == [("1001", "", "4000.0000"), ("1601", "4000.0000", "")]
    assert changed["original_value"] == "40000.0000"
    assert repo.list_assets("2026-10")["rows"][0]["this_month"] == "1090.7400"  # (40000 − 2000 − 8550) / 27


def test_locked_card_edits_only_descriptive_fields_and_ledger(repo):  # noqa: F811
    start(repo)
    asset = new_card(repo)
    purchase(repo, asset)
    generate(repo, "depreciation", "2026-11")
    current = repo.get_asset(asset["id"])
    with pytest.raises(FinanceError) as locked:
        repo.update_asset(asset["id"], {"original_value": "1", "expected_revision": current["revision"]}, request_id=rid(), actor=ACTOR)
    assert locked.value.code == "ASSET_LOCKED"
    renamed = repo.update_asset(asset["id"], {"name": "示例台式电脑", "expected_revision": current["revision"]}, request_id=rid(), actor=ACTOR)
    assert renamed["name"] == "示例台式电脑"
    moved = repo.change_asset(asset["id"], {"type": "transfer", "month": "2026-11", "department": "运营部",
                                            "expected_revision": renamed["revision"]}, request_id=rid(), actor=ACTOR)
    assert moved["department"] == "运营部" and moved["changes"][-1]["change_text"] == "部门/人员/地点"
    with pytest.raises(FinanceError) as after_depreciation:
        repo.change_asset(asset["id"], {"type": "params", "month": "2026-11", "months": 48, "expected_revision": moved["revision"]},
                          request_id=rid(), actor=ACTOR)
    assert after_depreciation.value.code == "ASSET_DEPRECIATED"
    ledger = repo.asset_ledger(asset["id"], "2026-11")
    events = [(r["month"], r["summary"], r["original_balance"], r["accum_balance"]) for r in ledger["rows"] if r["kind"] == "event"]
    assert events == [("2026-10", "新增资产", "36000.0000", "0.0000"), ("2026-11", "计提折旧", "36000.0000", "950.0000")]
    report = repo.depreciation_report("2026-11")
    assert report["rows"][0]["name"] == "电子设备" and report["totals"]["this_month"] == "950.0000"
    fresh = new_card(repo, name="示例打印机", original_value="1200")
    repo.delete_asset(fresh["id"], {"expected_revision": fresh["revision"]}, request_id=rid(), actor=ACTOR)
    assert [r["name"] for r in repo.list_assets("2026-11")["rows"]] == ["示例台式电脑"]
