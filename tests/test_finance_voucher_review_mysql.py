"""财务第①期（迁移 103）：保存即记账、审核规则、改删未审核凭证、断号整理、模板、期初余额。"""
from __future__ import annotations

import os
from decimal import Decimal

import pytest

from shared.finance import FinanceActor, FinanceError, FinanceValidationError
from tests.test_finance_gl_mysql import ACTOR, database, gl_rows, post, repo, require_loopback, rid, start, voucher  # noqa: F401
from tests.test_finance_transfers_mysql import generate

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")

REVIEWER = FinanceActor("8", "测试主管")
SUPER = FinanceActor("9", "超级管理员", is_super_admin=True)


@pytest.fixture
def clean(repo, database):  # noqa: F811
    with database._connection() as connection, connection.cursor() as cursor:
        cursor.execute("DELETE FROM finance_opening_balances")
        cursor.execute("DELETE FROM finance_voucher_templates")
        connection.commit()
    return repo


def save(repo, payload, actor=ACTOR):  # noqa: F811
    return repo.create_draft({**payload, "post": True}, request_id=rid(), actor=actor)


def review(repo, ids, actor=REVIEWER, action="review"):  # noqa: F811
    return repo.review_vouchers({"ids": ids, "action": action}, request_id=rid(), actor=actor)


def net(database, voucher_id):  # noqa: F811
    rows = [r for r in gl_rows(database, voucher_id) if not r["is_cancelled"]]
    return sorted((r["account_code"], Decimal(r["debit"]), Decimal(r["credit"])) for r in rows)


def test_save_posts_unreviewed_and_edit_keeps_number(clean, database):  # noqa: F811
    repo = clean
    start(repo)
    saved = save(repo, {**voucher(("1001", "100", ""), ("3001", "", "100")), "attachment_count": 2})
    assert saved["status"] == "submitted" and saved["voucher_no"] == "记-2026-10-0001"
    assert saved["reviewed_by"] is None and saved["editable"] and saved["attachment_count"] == 2
    edited = repo.update_draft(saved["id"], {**voucher(("1001", "250", ""), ("3001", "", "250")),
                                             "expected_revision": saved["revision"]}, request_id=rid(), actor=ACTOR)
    assert edited["voucher_no"] == saved["voucher_no"] and edited["total_debit"] == "250.0000"
    assert net(database, saved["id"]) == [("1001", Decimal("250"), Decimal("0")), ("3001", Decimal("0"), Decimal("250"))]
    trial = {r["code"]: r for r in repo.trial_balance("2026-10")["rows"]}
    assert trial["1001"]["period_debit"] == "250.0000"
    # Moving to another month takes a new number there; the old month keeps a gap.
    moved = repo.update_draft(saved["id"], {**voucher(("1001", "250", ""), ("3001", "", "250"), date="2026-11-02"),
                                            "expected_revision": edited["revision"]}, request_id=rid(), actor=ACTOR)
    assert moved["voucher_no"] == "记-2026-11-0001"
    assert repo.voucher_gaps("2026-10")["gaps"] == ["记-2026-10-0001"]


def test_delete_frees_number_and_renumber_closes_gaps(clean, database):  # noqa: F811
    repo = clean
    start(repo)
    first = save(repo, voucher(("1001", "10", ""), ("3001", "", "10"), date="2026-10-03"))
    second = save(repo, voucher(("1001", "20", ""), ("3001", "", "20"), date="2026-10-01"))
    third = save(repo, voucher(("1001", "30", ""), ("3001", "", "30"), date="2026-10-02"))
    deleted = repo.delete_draft(first["id"], {"expected_revision": first["revision"]}, request_id=rid(), actor=ACTOR)
    assert deleted["voucher_no"] == "记-2026-10-0001"
    assert net(database, first["id"]) == []
    assert [v["id"] for v in repo.list_vouchers(month="2026-10")] == [second["id"], third["id"]]
    assert [v["status"] for v in repo.list_vouchers(month="2026-10", status="deleted")] == ["deleted"]
    assert repo.voucher_gaps("2026-10")["gaps"] == ["记-2026-10-0001"]
    result = repo.renumber_vouchers("2026-10", {"order": "date"}, request_id=rid(), actor=ACTOR)
    assert result["count"] == 2
    numbers = {v["id"]: v["voucher_no"] for v in repo.list_vouchers(month="2026-10")}
    assert numbers == {second["id"]: "记-2026-10-0001", third["id"]: "记-2026-10-0002"}
    assert repo.voucher_gaps("2026-10")["gaps"] == []
    nxt = save(repo, voucher(("1001", "5", ""), ("3001", "", "5")))
    assert nxt["voucher_no"] == "记-2026-10-0003"


def test_review_rules(clean):  # noqa: F811
    repo = clean
    start(repo)
    mine = save(repo, voucher(("1001", "10", ""), ("3001", "", "10")))
    own = review(repo, [mine["id"]], actor=ACTOR)
    assert own["done"] == [] and "制单人不能审核自己的凭证" in own["skipped"][0]["reason"]
    assert review(repo, [mine["id"]])["done"][0]["id"] == mine["id"]
    reviewed = repo.get_voucher(mine["id"])
    assert reviewed["reviewed_by"] == "测试主管" and not reviewed["editable"]
    with pytest.raises(FinanceError) as error:
        repo.update_draft(mine["id"], {**voucher(("1001", "11", ""), ("3001", "", "11")),
                                       "expected_revision": reviewed["revision"]}, request_id=rid(), actor=ACTOR)
    assert error.value.code == "VOUCHER_REVIEWED"
    assert review(repo, [mine["id"]], actor=ACTOR, action="unreview")["done"] == []
    assert review(repo, [mine["id"]], action="unreview")["done"]
    supers = save(repo, voucher(("1001", "10", ""), ("3001", "", "10")), actor=SUPER)
    assert review(repo, [supers["id"]], actor=SUPER)["done"]
    draft = repo.create_draft(voucher(("1001", "1", "")), request_id=rid(), actor=ACTOR)
    assert review(repo, [draft["id"]])["skipped"][0]["reason"].startswith("草稿")


def test_rule_made_voucher_cannot_be_edited_by_hand(clean, database):  # noqa: F811
    repo = clean
    start(repo)
    saved = save(repo, voucher(("1001", "10", ""), ("3001", "", "10")))
    with database._connection() as connection, connection.cursor() as cursor:
        cursor.execute("UPDATE finance_vouchers SET voucher_type='business_doc', ref_type='boyi_waybill' WHERE id=%s", (saved["id"],))
        connection.commit()
    current = repo.get_voucher(saved["id"])
    assert not current["editable"]
    with pytest.raises(FinanceError) as error:
        repo.delete_draft(saved["id"], {"expected_revision": current["revision"]}, request_id=rid(), actor=ACTOR)
    assert error.value.code == "VOUCHER_NOT_EDITABLE"
    assert review(repo, [saved["id"]])["done"]  # rule-made vouchers are reviewed like any other


def test_close_requires_review_and_closing_voucher_is_reviewed(clean):  # noqa: F811
    repo = clean
    start(repo)
    saved = save(repo, voucher(("1001", "100", ""), ("500101", "", "100")))
    status = repo.period_status("2026-10")
    check = next(c for c in status["checks"] if c["key"] == "all_reviewed")
    assert not check["ok"] and check["detail"] == "未审核 1 张" and not status["can_close"]
    [transfer] = generate(repo, "profit_loss")  # 第②期：结转损益由人生成，和其他凭证一样要审核
    review(repo, [saved["id"], transfer["id"]])
    closed = repo.close_period("2026-10", {}, request_id=rid(), actor=SUPER)
    assert closed["closing_voucher_id"] == transfer["id"] and repo.get_voucher(transfer["id"])["reviewed_at"]
    assert review(repo, [saved["id"]], action="unreview")["skipped"][0]["reason"] == "2026-10 已封账"


def test_search_and_lines_in_one_list(clean):  # noqa: F811
    repo = clean
    start(repo)
    save(repo, voucher(("1001", "123.45", ""), ("3001", "", "123.45"), summary="收到样例投资"))
    save(repo, voucher(("560201", "30", ""), ("1001", "", "30"), summary="发工资"))
    assert [v["summary"] for v in repo.list_vouchers(month="2026-10", query="投资")] == ["收到样例投资"]
    assert [v["summary"] for v in repo.list_vouchers(month="2026-10", query="123.45")] == ["收到样例投资"]
    assert [v["summary"] for v in repo.list_vouchers(month="2026-10", query="5602")] == ["发工资"]
    listed = repo.list_vouchers(month="2026-10", with_lines=True)
    assert [len(v["lines"]) for v in listed] == [2, 2] and listed[1]["lines"][0]["account_name"]


def test_templates(clean):  # noqa: F811
    repo = clean
    body = {"name": "付房租", "summary": "付房租", "lines": [{"summary": "付房租", "account_code": "560202", "debit": "3000"},
                                                          {"summary": "付房租", "account_code": "1001"}]}
    created = repo.save_voucher_template(body, request_id=rid(), actor=ACTOR)
    replaced = repo.save_voucher_template({**body, "lines": body["lines"][:1] + [{"account_code": "1002"}]}, request_id=rid(), actor=ACTOR)
    assert replaced == {"id": created["id"], "name": "付房租", "replaced": True}
    [template] = repo.list_voucher_templates()
    assert template["lines"][0]["debit"] == "3000" and template["lines"][1]["account_code"] == "1002"
    with pytest.raises(FinanceValidationError):
        repo.save_voucher_template({"name": "", "lines": []}, request_id=rid(), actor=ACTOR)
    repo.delete_voucher_template(created["id"], request_id=rid(), actor=ACTOR)
    assert repo.list_voucher_templates() == []


def opening_rows():
    return [
        {"account_code": "1001", "balance": "5000", "ytd_debit": "20000", "ytd_credit": "18000"},
        {"account_code": "3001", "balance": "5000"},
        {"account_code": "560201", "balance": "0", "ytd_debit": "1000"},
        {"account_code": "500101", "ytd_credit": "3000"},
    ]


def test_opening_balances_mid_year(clean, database):  # noqa: F811
    repo = clean
    start(repo, "2026-07")
    saved = repo.save_opening_balances({"rows": opening_rows()}, request_id=rid(), actor=ACTOR)
    assert saved["trial"]["balanced"] and saved["count"] == 4
    opening = repo.get_voucher(saved["voucher_id"])
    assert (opening["voucher_type"], opening["ref_type"], opening["posting_date"]) == ("opening", "opening_balance", "2026-07-01")
    assert not opening["editable"] and opening["reviewed_by"] is None
    assert net(database, opening["id"]) == [("1001", Decimal("5000"), Decimal("0")), ("3001", Decimal("0"), Decimal("5000"))]
    pl = repo.profit_loss("2026-07")
    ytd = {row["key"]: row["year_to_date"] for row in pl["rows"]}
    assert ytd["revenue"] == "3000.0000" and ytd["admin_expense"] == "1000.0000" and pl["net_profit"] == "0.0000"
    grid = repo.get_opening_balances()
    assert grid["has_ytd"] and grid["editable"] and grid["voucher"]["voucher_no"] == opening["voucher_no"]
    # Changing the grid replaces the same voucher (same number, 未审核 again).
    review(repo, [opening["id"]])
    rows = opening_rows()
    rows[0]["balance"], rows[1]["balance"] = "6000", "6000"
    again = repo.save_opening_balances({"rows": rows}, request_id=rid(), actor=ACTOR)
    replaced = repo.get_voucher(again["voucher_id"])
    assert again["voucher_id"] == opening["id"] and replaced["voucher_no"] == opening["voucher_no"]
    assert replaced["reviewed_by"] is None and replaced["total_debit"] == "6000.0000"
    # Unbalanced: the grid is kept, the opening voucher is withdrawn and closing is refused.
    rows[1]["balance"] = "5500"
    unbalanced = repo.save_opening_balances({"rows": rows}, request_id=rid(), actor=ACTOR)
    assert not unbalanced["trial"]["opening_balanced"] and unbalanced["voucher_id"] is None
    assert repo.get_voucher(opening["id"])["status"] == "deleted"
    check = next(c for c in repo.period_status("2026-07")["checks"] if c["key"] == "opening_balanced")
    assert not check["ok"]


def test_opening_validation_and_excel_round_trip(clean):  # noqa: F811
    repo = clean
    start(repo, "2026-07")
    for bad, message in (
        ({"account_code": "1122", "balance": "1"}, "下级科目"),
        ({"account_code": "112201", "balance": "1"}, "往来单位"),
        ({"account_code": "560201", "balance": "1"}, "损益类"),
    ):
        with pytest.raises(FinanceValidationError, match=message):
            repo.save_opening_balances({"rows": [bad]}, request_id=rid(), actor=ACTOR)
    repo.save_opening_balances({"rows": opening_rows()}, request_id=rid(), actor=ACTOR)
    name, data = repo.opening_balances_xlsx()
    assert name == "期初余额"
    parsed = repo.parse_opening_balances_xlsx(data)
    assert parsed["errors"] == []
    by_code = {r["account_code"]: r for r in parsed["rows"]}
    assert by_code["1001"]["balance"] == "5000.00" and by_code["1001"]["ytd_credit"] == "18000.00"
    assert set(by_code) == {"1001", "3001", "560201", "500101"}
    with pytest.raises(FinanceValidationError):
        repo.parse_opening_balances_xlsx(b"not a workbook")
    name, blank = repo.opening_balances_xlsx(blank=True)  # 模板：末级科目都列出，金额为空
    assert name == "期初余额模板"
    assert repo.parse_opening_balances_xlsx(blank) == {"rows": [], "errors": []}


def test_january_start_rejects_ytd(clean):  # noqa: F811
    repo = clean
    start(repo, "2026-01")
    with pytest.raises(FinanceValidationError, match="1 月"):
        repo.save_opening_balances({"rows": [{"account_code": "1001", "balance": "1", "ytd_debit": "1"}]},
                                   request_id=rid(), actor=ACTOR)
