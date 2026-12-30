"""Actual migrated private MySQL. All identities and statements are synthetic."""

import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from shared.finance import FinanceActor, FinanceError
from tests.test_finance_books_mysql import ADMIN, new, save
from tests.test_finance_gl_mysql import database, require_loopback  # noqa: F401
from shared.finance.yunda_reconcile import reconcile
from shared.finance.yunda_source import REPORTS
from tests.test_yunda_branches import PERIOD, branch_row, cash, example

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")


def test_statement_scope_replay_and_concurrent_review(database):  # noqa: F811
    first, second = new(database), new(database)
    first = first.for_book(first.book_id, ADMIN, "assign")
    first.check_yunda_pull()
    who = FinanceActor("999999", "无权限用户")
    stranger = first.for_book(first.book_id, who, "assign")
    with pytest.raises(FinanceError):
        stranger.check_yunda_pull()
    with pytest.raises(FinanceError):
        stranger.yunda_statement(PERIOD)
    snapshot = example()
    original = save(first.save_yunda_statement, snapshot)
    assert not original["duplicate"]
    assert save(first.save_yunda_statement, snapshot) == dict(original, duplicate=True)
    doc = first.yunda_statement(PERIOD)
    assert doc["branches"][0]["summary"]["delta"] == -400
    assert second.yunda_statement(PERIOD) is None
    save(second.save_yunda_statement, snapshot)
    assert second.yunda_statement(PERIOD)["revision"] != doc["revision"]
    decision = dict(revision=doc["revision"], kind="claim", key=doc["pending"][0]["key"],
                    branch="ONE", reason="原单复核")
    with pytest.raises(FinanceError, match="已更新"):
        save(second.review_yunda, PERIOD, decision)
    req = str(uuid4())
    def post():
        return first.review_yunda(PERIOD, decision, actor=ADMIN, request_id=req)
    with ThreadPoolExecutor(2) as executor:
        results = list(executor.map(lambda _:post(), range(2)))
    assert results[0] == results[1]
    with pytest.raises(FinanceError):
        save(first.review_yunda, PERIOD, decision)
    doc = first.yunda_statement(PERIOD)
    assert not doc["pending"] and len(doc["actions"]) == 1
    assert doc["branches"][0]["summary"]["delta"] == -1100
    save(first.review_yunda, PERIOD, dict(decision, kind="collect", amount="7", revision=doc["revision"]))
    snapshot["checks"]["counts"]["dispatch"] += 1
    assert save(first.save_yunda_statement, snapshot)["id"] != original["id"]
    refreshed = first.yunda_statement(PERIOD)
    assert len(refreshed["actions"]) == 2
    assert refreshed["branches"][0]["summary"]["delta"] == -400
    assert not second.yunda_statement(PERIOD)["actions"]
    save(second.save_yunda_statement, snapshot)
    with pytest.raises(FinanceError):
        save(second.review_yunda, PERIOD, dict(decision,revision=refreshed["revision"]))
    assert len(second.yunda_statement(PERIOD)["pending"]) == 1
def test_original_collection_can_be_offset_only_once_between_months(database):  # noqa: F811
    book = new(database)
    save(book.save_yunda_statement, example())
    doc = book.yunda_statement(PERIOD)
    charge = doc["branches"][1]["rows"][0]
    receipt = save(book.review_yunda, PERIOD, dict(kind="collect", key=charge["key"], revision=doc["revision"],
                                                branch="TWO", amount="5.00", reason="测试收款证明"))
    original = book.yunda_statement(PERIOD)
    # The database also enforces the book boundary on direct references to the original receipt.
    import pymysql
    other = new(database)
    target = save(other.save_yunda_statement, example())
    with pytest.raises(pymysql.err.IntegrityError) as rejected, database._connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO finance_yunda_decisions "
                           "(book_id,statement_id,period_month,line_key,decision_kind,evidence,original_id,actor) "
                           "VALUES (%s,%s,%s,%s,'resolve','{}',%s,'fixture')",
                           (other.book_id, target["id"], PERIOD, charge["key"], receipt["id"]))
    assert rejected.value.args[0] == 1452
    for month in ("2026-05", "2026-06"):
        data = {kind: [] for kind in REPORTS}
        data.update(branches=[branch_row("TWO"), dict(branch_row("HEAD"), super_branch_code="BANK",
                                                      super_branch_name="测试BANK")],
                    secondary_cash=[cash("LATE"+month, "服务违规罚款", "-5", "TWO",
                                         month+"-10 12:00:00", shipment_id="TEST_B")])
        save(book.save_yunda_statement, reconcile(month, data))
        latest = book.yunda_statement(month)
        line, = latest["pending"]
        assert line["previous"][0]["id"] == receipt["id"] and line["offset"] is None
        assert latest["totals"]["delta"] == 0 and latest["totals"]["paid"] == 500
        command = dict(kind="resolve", revision=latest["revision"], key=line["key"], branch="TWO",
                       previous_id=receipt["id"], amount="5.00", period=PERIOD, reason="核对往期收据")
        if month == "2026-05":
            save(book.review_yunda, month, command)
            assert book.yunda_statement(month)["totals"]["delta"] == 500
            continue
        with pytest.raises(FinanceError, match="重复抵扣"):
            save(book.review_yunda, month, command)
        assert book.yunda_statement(month)["totals"]["adjustment"] == 0
    assert book.yunda_statement(PERIOD) == original
