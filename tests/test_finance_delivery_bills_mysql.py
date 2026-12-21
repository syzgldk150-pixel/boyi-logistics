"""派件账单存储（迁移 093–095 + shared.finance.delivery_bill_repository）on the isolated loopback MySQL. 数据虚构。"""
from __future__ import annotations

import json
import os
from decimal import Decimal
from uuid import uuid4

import pytest

from shared.finance import FinanceActor, FinanceError, FinanceRepository, FinanceValidationError
from shared.finance.delivery_bills import as_unconfirmed, build_bill, refresh_plan, settlement_entries
from tests.mysql_migrated_database import database  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")

ACTOR = FinanceActor("7", "测试会计")


@pytest.fixture(autouse=True)
def require_loopback():
    if os.environ.get("AGENT_DB_HOST") != "127.0.0.1" or os.environ.get("AGENT_DB_PORT") != "33330":
        pytest.fail("delivery bill tests require the isolated loopback MySQL on port 33330")


def test_migrations_seed_value_added_types(database):  # noqa: F811 - runs first, before ``repo`` resets settings
    with database._connection() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT value_added_types_json AS v, no_fee_methods_json AS m FROM finance_delivery_bill_settings")
        row = cursor.fetchone()
    loaded = {key: json.loads(value) if isinstance(value, (str, bytes)) else value for key, value in row.items()}
    assert loaded == {"v": ["付上楼费收入", "付卸货费", "付清点费收入"], "m": ["自提"]}


@pytest.fixture
def repo(database):  # noqa: F811
    with database._connection() as connection, connection.cursor() as cursor:
        for statement in ("DELETE FROM finance_delivery_drafts",
                          "DELETE FROM finance_delivery_driver_settlement_lines", "DELETE FROM finance_delivery_bill_fee_lines",
                          "DELETE FROM finance_delivery_bill_items", "DELETE FROM finance_delivery_driver_settlements",
                          "DELETE FROM finance_delivery_fee_rules", "DELETE FROM finance_delivery_drivers",
                          "DELETE FROM finance_events",
                          "UPDATE finance_delivery_bill_settings SET include_types_json=JSON_ARRAY(),"
                          " exclude_types_json=JSON_ARRAY(), value_added_types_json=JSON_ARRAY('付上楼费收入', '付卸货费'),"
                          " no_fee_methods_json=JSON_ARRAY('自提'), revision=1 WHERE id=1"):
            cursor.execute(statement)
        connection.commit()
    return FinanceRepository(lambda: database._connection(), book_id=1)


def _pay(repo, sid):
    from shared.finance.driver_finance import register_driver_payment
    record=repo.driver_settlement(sid)
    return register_driver_payment(repo.for_book(1, None), dict(kind="delivery",id=sid,revision=1,
        amount=record["payable_total"],payment_date=record["arrival_to"],account_code="1001",reference=rid()),
        actor=ACTOR,request_id=rid())


def rid() -> str:
    return str(uuid4())


def add_rule(repo, effective="2026-11-01", start="10", driver_id=None):
    form = {"effective_from": effective, "rounding": "exact", "segments": [
        {"from": "0", "first_weight": "30", "first_price": start, "extra_price": "0.5"},
        {"from": "100", "first_weight": "100", "first_price": "60", "extra_price": "0.4"}]}
    if driver_id is not None:
        form["driver_id"] = driver_id
    return repo.create_delivery_rule(form, request_id=rid(), actor=ACTOR)


def bill(repo, method="派送", unloading="12", fresh=False, *, preview_driver_id=None, day="2026-11-04",
         top_up=None, site_fee="40.5", commission="2"):
    def line(kind, money, weight="45.5"):
        return {"BILL_CODE": "R001", "BALANCE_TYPE": kind, "BALANCE_CUR_MONEY": money, "BALANCE_DATE": "2026-11-05",
                "SETTLEMENT_WEIGHT": weight, "PIECE_NUMBER": "2", "BL_DEL": "否"}
    late_fee = {**line("付卸货费", unloading), "BALANCE_DATE": "2026-12-15" if day is None else "2026-11-05"}
    rows = [line("付派送费", site_fee), line("派到付款", "-300"), late_fee, line("付代收货款手续费", commission)]
    if top_up is not None:
        rows.insert(0, {**line("付派送费", top_up), "BALANCE_DATE": "2026-12-16"})
    settlements = settlement_entries(rows)
    arrivals = [{"tracking_number": "R001", "arrival_date": day, "goods_name": "家具", "delivery_method": method}]
    return build_bill(arrivals=arrivals if day else [], settlements=settlements, codes=["R001"] if not day else None,
                      delivery_methods={"R001": {"delivery_method": method}} if not day or method == "自提" else {},
                      known_arrivals=[], missing_dates=[], settings=repo.delivery_settings(),
                      rules=repo.delivery_rules(),
                      items=(as_unconfirmed if fresh else dict)(repo.delivery_items(["R001"])),
                      drivers=repo.delivery_driver_names(require_active=preview_driver_id), preview_driver_id=preview_driver_id)


def test_settings_seed_and_revision(repo):
    settings = repo.delivery_settings()
    assert "lookahead_days" not in settings and settings["include_types"] == [] and settings["revision"] == 1
    assert settings["value_added_types"] == ["付上楼费收入", "付卸货费"] and settings["no_fee_methods"] == ["自提"]
    saved = repo.save_delivery_settings({"include_types": ["收工单罚款"], "exclude_types": [],
                                         "value_added_types": ["付上楼费收入"], "no_fee_methods": ["自提", "预约自提"],
                                         "expected_revision": 1}, request_id=rid(), actor=ACTOR)
    stored = repo.delivery_settings()
    assert saved["revision"] == 2 and stored["include_types"] == ["收工单罚款"]
    assert stored["value_added_types"] == ["付上楼费收入"] and stored["no_fee_methods"] == ["自提", "预约自提"]
    with pytest.raises(FinanceError) as stale:
        repo.save_delivery_settings({"include_types": [], "exclude_types": [],
                                     "expected_revision": 1}, request_id=rid(), actor=ACTOR)
    assert stale.value.code == "DELIVERY_SETTINGS_CHANGED"


def test_rules_unique_active_date_and_retire(repo):
    first = add_rule(repo)
    with pytest.raises(FinanceError) as taken:
        add_rule(repo)
    assert taken.value.code == "DELIVERY_RULE_DATE_TAKEN"
    rules = repo.delivery_rules()
    assert rules[0]["segments"][1] == {"from": "100", "first_weight": "100", "first_price": "60", "extra_price": "0.4"}
    assert rules[0]["content"]["formula"]["type"] == "tiers" and rules[0]["confirmed_count"] == 0
    repo.retire_delivery_rule(first["id"], {"expected_revision": 1}, request_id=rid(), actor=ACTOR)
    assert repo.delivery_rules()[0]["status"] == "retired"
    add_rule(repo)  # the date is free again once the old version is retired
    with pytest.raises(FinanceValidationError):
        repo.create_delivery_rule({"effective_from": "2026-11-02", "rounding": "exact", "segments": [
            {"from": "0", "first_weight": "30", "first_price": "x", "extra_price": "1"}]}, request_id=rid(), actor=ACTOR)


def test_confirm_revoke_round_trip_keeps_settled_value_added(repo):
    add_rule(repo)
    row = bill(repo)["rows"][0]
    assert row["ronghui_amount"] == "54.5000" and row["item_revision"] is None
    assert row["value_added_total"] == "12.0000" and row["other_income"] == "2.0000"
    assert row["payable_total"] == "29.7500"
    request_id = rid()
    confirmed = repo.confirm_delivery_bill(row, request_id=request_id, actor=ACTOR)
    assert confirmed["revision"] == 1 and confirmed["payable_total"] == "29.7500"
    assert repo.confirm_delivery_bill(row, request_id=request_id, actor=ACTOR) == confirmed  # replay, no second write
    with pytest.raises(FinanceError) as twice:
        repo.confirm_delivery_bill({**row, "item_revision": 1}, request_id=rid(), actor=ACTOR)
    assert twice.value.code == "DELIVERY_BILL_CONFIRMED"
    item = repo.delivery_items(["R001"])["R001"]
    assert item["status"] == "confirmed" and item["delivery_fee"] == "17.7500" and item["ronghui_amount"] == "54.5000"
    assert item["value_added_total"] == "12.0000"
    assert repo.delivery_rules()[0]["confirmed_count"] == 1
    with pytest.raises(FinanceError) as in_use:
        repo.retire_delivery_rule(item["delivery_rule_id"], {"expected_revision": 1}, request_id=rid(), actor=ACTOR)
    assert in_use.value.code == "DELIVERY_RULE_IN_USE"
    # 确认后融辉又改了卸货费：确认的增值费不变，并提示融辉金额与确认时不同。
    confirmed_row = bill(repo, unloading="20")["rows"][0]
    assert confirmed_row["status"] == "confirmed" and not confirmed_row["can_confirm"]
    assert confirmed_row["value_added_total"] == "12.0000" and "与确认时" in confirmed_row["problems"][0]
    repo.revoke_delivery_bill("R001", {"expected_revision": 1}, request_id=rid(), actor=ACTOR)
    reopened = repo.delivery_items(["R001"])["R001"]
    assert reopened["status"] == "open" and reopened["delivery_fee"] is None and reopened["value_added_total"] == "0.0000"


def test_self_pickup_confirms_without_delivery_fee(repo):
    row = bill(repo, method="自提")["rows"][0]  # 没有派送费规则也能确认
    assert row["no_delivery_fee"] and row["delivery_fee"] is None and row["can_confirm"]
    assert row["payable_total"] == "12.0000"
    repo.confirm_delivery_bill(row, request_id=rid(), actor=ACTOR)
    item = repo.delivery_items(["R001"])["R001"]
    assert item["status"] == "confirmed" and item["delivery_fee"] is None and item["delivery_rule_id"] is None
    assert item["payable_total"] == "12.0000"
    preview = repo.preview_delivery_reprice({"driver_id": None})
    assert preview["updated"] == 0 and preview["excluded"] == [{"tracking_number": "R001", "reason": "原单不计派送费"}]
    again = bill(repo, method="自提")["rows"][0]
    assert again["status"] == "confirmed" and again["payable_total"] == "12.0000" and again["delivery_fee"] is None
    # 仓储仍按行口径核对：标成“不算派送费”却带着派送费的行被拒绝。
    repo.revoke_delivery_bill("R001", {"expected_revision": 1}, request_id=rid(), actor=ACTOR)
    add_rule(repo)
    mixed = {**bill(repo)["rows"][0], "no_delivery_fee": True}
    with pytest.raises(FinanceError) as changed:
        repo.confirm_delivery_bill(mixed, request_id=rid(), actor=ACTOR)
    assert changed.value.code == "DELIVERY_BILL_CHANGED"


def test_confirm_refuses_when_rule_changed_after_query(repo):
    add_rule(repo)
    row = bill(repo)["rows"][0]
    add_rule(repo, effective="2026-11-03", start="20")
    with pytest.raises(FinanceError) as changed:
        repo.confirm_delivery_bill(row, request_id=rid(), actor=ACTOR)
    assert changed.value.code == "DELIVERY_RULE_CHANGED"
    fresh = bill(repo)["rows"][0]
    assert fresh["delivery_fee"] == "27.7500"
    result = repo.confirm_delivery_bills([fresh, {**fresh, "tracking_number": "R404", "can_confirm": False,
                                                  "problems": ["不在账单里"]}], request_id=rid(), actor=ACTOR)
    assert result["succeeded"] == 1 and result["failed"] == 1


def test_assign_driver_rule_and_settlement_lock(repo):
    """2026-12-01：分给司机 → 按司机规则算 → 确认 → 结算单锁定 → 作废解锁。"""
    add_rule(repo)
    driver = repo.create_delivery_driver({"name": "张师傅"}, request_id=rid(), actor=ACTOR)
    with pytest.raises(FinanceError) as taken:
        repo.create_delivery_driver({"name": "张师傅"}, request_id=rid(), actor=ACTOR)
    assert taken.value.code == "DELIVERY_DRIVER_NAME_TAKEN"
    own = add_rule(repo, effective="2026-11-01", start="20", driver_id=driver["id"])  # 同一执行日期，司机与默认各一版
    row = bill(repo)["rows"][0]
    assert row["driver_id"] is None and row["delivery_fee"] == "17.7500"
    assigned = repo.assign_delivery_drivers([row], driver["id"], request_id=rid(), actor=ACTOR)
    assert assigned["succeeded"] == 1
    # 旧快照里的版本号已过期：这单在结果里记失败，不抛错。
    stale = repo.assign_delivery_drivers([row], None, request_id=rid(), actor=ACTOR)
    assert stale["failed"] == 1 and stale["results"][0]["error_code"] == "DELIVERY_BILL_CHANGED"
    row = bill(repo)["rows"][0]
    assert row["driver_name"] == "张师傅" and row["delivery_rule_id"] == own["id"] and row["delivery_fee"] == "27.7500"
    assert row["item_revision"] == 1 and row["can_confirm"]
    repo.confirm_delivery_bill(row, request_id=rid(), actor=ACTOR)
    # 已确认：换回“不分配”后默认规则不同，要先撤销确认。
    confirmed = bill(repo)["rows"][0]
    refused = repo.assign_delivery_drivers([confirmed], None, request_id=rid(), actor=ACTOR)
    assert refused["results"][0]["error_code"] == "DELIVERY_BILL_CONFIRMED"
    drivers = repo.delivery_drivers()
    assert drivers[0]["unsettled_confirmed"] == 1 and drivers[0]["unsettled_payable"] == "39.7500"
    assert drivers[0]["own_rule_count"] == 1
    candidates = repo.driver_settlement_candidates(driver["id"])
    assert [line["tracking_number"] for line in candidates["confirmed"]] == ["R001"]
    assert candidates["totals"] == {"count": 1, "delivery": "27.7500", "value_added": "12.0000", "extra": "0.0000",
                                    "payable": "39.7500", "to_pay": "300.0000"}
    assert candidates["confirmed"][0]["to_pay_amount"] == "300.0000"
    item_revision = candidates["confirmed"][0]["revision"]
    with pytest.raises(FinanceError) as wrong:
        repo.create_driver_settlement({"driver_id": driver["id"], "items": [{"tracking_number": "R001", "revision": 99}]},
                                      request_id=rid(), actor=ACTOR)
    assert wrong.value.code == "DELIVERY_SETTLEMENT_ITEMS_CHANGED"
    settled = repo.create_driver_settlement({"driver_id": driver["id"], "note": "11 月上半月",
                                             "items": [{"tracking_number": "R001", "revision": item_revision}]},
                                            request_id=rid(), actor=ACTOR)
    assert settled["item_count"] == 1 and settled["payable_total"] == "39.7500"
    assert repo.driver_settlement_candidates(driver["id"])["confirmed"] == []
    locked = bill(repo)["rows"][0]
    assert locked["settlement_id"] == settled["id"]
    with pytest.raises(FinanceError) as no_revoke:
        repo.revoke_delivery_bill("R001", {"expected_revision": locked["item_revision"]}, request_id=rid(), actor=ACTOR)
    assert no_revoke.value.code == "DELIVERY_BILL_SETTLED"
    assert repo.assign_delivery_drivers([locked], None, request_id=rid(), actor=ACTOR)["results"][0]["error_code"] \
        == "DELIVERY_BILL_SETTLED"
    detail = repo.driver_settlement(settled["id"])
    assert detail["driver_name"] == "张师傅" and detail["status"] == "settled" and detail["note"] == "11 月上半月"
    assert detail["lines"][0]["payable_total"] == "39.7500" and detail["lines"][0]["delivery_fee"] == "27.7500"
    # 到付取确认时存下的融辉“派到付款”取反，只列出、不进应付（迁移 099）。
    assert detail["to_pay_total"] == "300.0000" and detail["lines"][0]["to_pay_amount"] == "300.0000"
    with pytest.raises(FinanceError, match="财务账套"):
        repo.change_driver_settlement(settled["id"], "paid", {"expected_revision": 1}, request_id=rid(), actor=ACTOR)
    voided = repo.change_driver_settlement(settled["id"], "void", {"expected_revision": 1}, request_id=rid(), actor=ACTOR)
    assert voided["released"] == 1
    assert repo.driver_settlements(driver["id"])[0]["status"] == "void"
    assert repo.driver_settlement(settled["id"])["lines"][0]["tracking_number"] == "R001"  # 作废后明细仍在
    unlocked = bill(repo)["rows"][0]
    assert unlocked["settlement_id"] is None
    repo.revoke_delivery_bill("R001", {"expected_revision": unlocked["item_revision"]}, request_id=rid(), actor=ACTOR)
    reopened = repo.delivery_items(["R001"])["R001"]
    assert reopened["status"] == "open" and reopened["driver_id"] == driver["id"]  # 撤销确认不丢司机


@pytest.mark.parametrize(("day", "expected"), [("2026-11-06", "29.7500"), ("2026-11-07", "21.7500")])
def test_scan_driver_quote_matches_saved_row_and_settlement(repo, day, expected):
    add_rule(repo)
    driver = repo.create_delivery_driver({"name": "测试司机"}, request_id=rid(), actor=ACTOR)["id"]
    add_rule(repo, effective="2026-06-08", start="22", driver_id=driver)
    add_rule(repo, effective="2026-11-07", start="14", driver_id=driver)
    quote = bill(repo, preview_driver_id=driver, day=day)["rows"][0]
    assert quote["driver_id"] is None and quote["delivery_fee"] == expected
    assert repo.delivery_items(["R001"]) == {}
    assert repo.assign_delivery_drivers([quote], driver, request_id=rid(), actor=ACTOR)["succeeded"] == 1
    assigned = bill(repo, day=day)["rows"][0]
    repo.confirm_delivery_bill(assigned, request_id=rid(), actor=ACTOR)
    saved = repo.delivery_items(["R001"])["R001"]
    candidate, = repo.driver_settlement_candidates(driver)["confirmed"]
    settled = repo.create_driver_settlement({"driver_id": driver, "items": [
        {"tracking_number": "R001", "revision": candidate["revision"]}]}, request_id=rid(), actor=ACTOR)
    for line in (assigned, saved, candidate, repo.driver_settlement(settled["id"])["lines"][0]):
        assert line["delivery_fee"] == expected and line["payable_total"] == quote["payable_total"]
    assert Decimal(quote["payable_total"]) - Decimal(expected) == Decimal("12")


def test_driver_rename_disable_and_disabled_cannot_take_rows(repo):
    add_rule(repo)
    driver = repo.create_delivery_driver({"name": "李师傅"}, request_id=rid(), actor=ACTOR)
    renamed = repo.update_delivery_driver(driver["id"], {"name": "李四", "expected_revision": 1}, request_id=rid(), actor=ACTOR)
    assert renamed["name"] == "李四" and renamed["revision"] == 2
    repo.update_delivery_driver(driver["id"], {"status": "disabled", "expected_revision": 2}, request_id=rid(), actor=ACTOR)
    with pytest.raises(FinanceError) as disabled:
        repo.assign_delivery_drivers([bill(repo)["rows"][0]], driver["id"], request_id=rid(), actor=ACTOR)
    assert disabled.value.code == "DELIVERY_DRIVER_DISABLED"
    with pytest.raises(FinanceError) as disabled_preview:
        bill(repo, preview_driver_id=driver["id"])
    assert disabled_preview.value.code == "DELIVERY_DRIVER_DISABLED"
    with pytest.raises(FinanceError) as stale:
        repo.update_delivery_driver(driver["id"], {"status": "active", "expected_revision": 2}, request_id=rid(), actor=ACTOR)
    assert stale.value.code == "DELIVERY_DRIVER_CHANGED"


def test_extra_fee_counts_in_payable_locks_on_confirm_and_reaches_settlement(repo):
    """2026-12-03：其他增值费人工录入（须写原因），算进应付；确认后锁定，撤销确认不清掉；结算单记合计与原因。"""
    add_rule(repo)
    row = bill(repo)["rows"][0]
    assert row["extra_fee"] == "0.0000" and row["payable_total"] == "29.7500"
    with pytest.raises(FinanceValidationError):
        repo.save_delivery_extra_fee(row, {"amount": "8", "reason": ""}, request_id=rid(), actor=ACTOR)
    saved = repo.save_delivery_extra_fee(row, {"amount": "8.5", "reason": "搬上 6 楼"}, request_id=rid(), actor=ACTOR)
    assert saved == {"tracking_number": "R001", "revision": 1, "extra_fee": "8.5000", "extra_fee_reason": "搬上 6 楼"}
    with pytest.raises(FinanceError) as stale:
        repo.save_delivery_extra_fee(row, {"amount": "9", "reason": "x"}, request_id=rid(), actor=ACTOR)
    assert stale.value.code == "DELIVERY_BILL_CHANGED"
    row = bill(repo)["rows"][0]
    assert row["extra_fee"] == "8.5000" and row["extra_fee_reason"] == "搬上 6 楼" and row["payable_total"] == "38.2500"
    with pytest.raises(FinanceError) as changed:  # 快照里的其他增值费与库里不同就不确认
        repo.confirm_delivery_bill({**row, "extra_fee": "0.0000"}, request_id=rid(), actor=ACTOR)
    assert changed.value.code == "DELIVERY_BILL_CHANGED"
    assert repo.confirm_delivery_bill(row, request_id=rid(), actor=ACTOR)["payable_total"] == "38.2500"
    confirmed = bill(repo)["rows"][0]
    with pytest.raises(FinanceError) as locked:
        repo.save_delivery_extra_fee(confirmed, {"amount": "1", "reason": "x"}, request_id=rid(), actor=ACTOR)
    assert locked.value.code == "DELIVERY_BILL_CONFIRMED"
    repo.revoke_delivery_bill("R001", {"expected_revision": confirmed["item_revision"]}, request_id=rid(), actor=ACTOR)
    reopened = bill(repo)["rows"][0]
    assert reopened["extra_fee"] == "8.5000" and reopened["payable_total"] == "38.2500"
    cleared = repo.save_delivery_extra_fee(reopened, {"amount": "0", "reason": "不要了"}, request_id=rid(), actor=ACTOR)
    assert cleared["extra_fee"] == "0.0000" and cleared["extra_fee_reason"] == ""
    row = bill(repo)["rows"][0]
    repo.save_delivery_extra_fee(row, {"amount": "3", "reason": "等候"}, request_id=rid(), actor=ACTOR)
    driver = repo.create_delivery_driver({"name": "王师傅"}, request_id=rid(), actor=ACTOR)
    repo.assign_delivery_drivers([bill(repo)["rows"][0]], driver["id"], request_id=rid(), actor=ACTOR)
    repo.confirm_delivery_bill(bill(repo)["rows"][0], request_id=rid(), actor=ACTOR)
    candidates = repo.driver_settlement_candidates(driver["id"])
    assert candidates["totals"]["extra"] == "3.0000" and candidates["totals"]["payable"] == "32.7500"
    assert candidates["confirmed"][0]["extra_fee_reason"] == "等候"
    settled = repo.create_driver_settlement({"driver_id": driver["id"], "items": [
        {"tracking_number": "R001", "revision": candidates["confirmed"][0]["revision"]}]}, request_id=rid(), actor=ACTOR)
    detail = repo.driver_settlement(settled["id"])
    assert detail["extra_fee_total"] == "3.0000" and detail["payable_total"] == "32.7500"
    assert (detail["lines"][0]["extra_fee"], detail["lines"][0]["extra_fee_reason"]) == ("3.0000", "等候")
    with pytest.raises(FinanceError) as in_settlement:
        repo.save_delivery_extra_fee(bill(repo)["rows"][0], {"amount": "1", "reason": "x"}, request_id=rid(), actor=ACTOR)
    assert in_settlement.value.code == "DELIVERY_BILL_SETTLED"


def _refresh_plan(repo, current, fresh):
    saved = repo.delivery_items(["R001"], include_settlement_details=True)
    return refresh_plan(["R001"], current, fresh, saved_items=saved)


def test_refresh_reconfirms_with_latest_value_added_and_keeps_extra_fee(repo):
    """2026-12-03：先保存（已确认）后融辉补上了卸货费，刷新时按最新重算并在同一事务覆盖确认记录；
    其他增值费照旧；版本变了、已进结算单的拒绝。"""
    add_rule(repo)
    driver = repo.create_delivery_driver({"name": "李师傅"}, request_id=rid(), actor=ACTOR)
    repo.assign_delivery_drivers([bill(repo, unloading="0")["rows"][0]], driver["id"], request_id=rid(), actor=ACTOR)
    first = bill(repo, unloading="0")["rows"][0]
    repo.save_delivery_extra_fee(first, {"amount": "3", "reason": "等候"}, request_id=rid(), actor=ACTOR)
    row = bill(repo, unloading="0")["rows"][0]
    repo.confirm_delivery_bill(row, request_id=rid(), actor=ACTOR)
    assert repo.delivery_items(["R001"])["R001"]["payable_total"] == "20.7500"  # 17.75 + 0 + 3

    current, fresh = bill(repo)["rows"], bill(repo, fresh=True)["rows"]
    writes, results = _refresh_plan(repo, current, fresh)
    assert results[0]["outcome"] == "refresh" and results[0]["after"]["payable_total"] == "32.7500"
    done = repo.refresh_delivery_bills(writes, request_id=rid(), actor=ACTOR)
    assert done["R001"]["ok"] and done["R001"]["payable_total"] == "32.7500"
    item = repo.delivery_items(["R001"])["R001"]
    assert item["status"] == "confirmed" and item["value_added_total"] == "12.0000" and item["extra_fee"] == "3.0000"
    assert item["revision"] == 4 and item["ronghui_amount"] == "54.5000"
    # 同一份旧行再刷一次：版本已变，拒绝。
    again = repo.refresh_delivery_bills(writes, request_id=rid(), actor=ACTOR)
    assert not again["R001"]["ok"] and again["R001"]["error_code"] == "DELIVERY_BILL_CHANGED"
    assert _refresh_plan(repo, bill(repo)["rows"], bill(repo, fresh=True)["rows"])[1][0]["outcome"] == "unchanged"
    # 进了结算单就不能刷新。
    stale = bill(repo, unloading="30", fresh=True)["rows"][0]
    revision = repo.driver_settlement_candidates(driver["id"])["confirmed"][0]["revision"]
    repo.create_driver_settlement({"driver_id": driver["id"], "items": [{"tracking_number": "R001", "revision": revision}]},
                                  request_id=rid(), actor=ACTOR)
    with pytest.raises(FinanceError) as settled:
        repo.confirm_delivery_bill(stale, request_id=rid(), actor=ACTOR, reconfirm=True)
    assert settled.value.code == "DELIVERY_BILL_SETTLED"
    assert "#" in _refresh_plan(repo, bill(repo)["rows"], bill(repo, fresh=True)["rows"])[1][0]["message"]


def test_refresh_saves_later_site_fee_once_when_driver_pay_is_unchanged(repo):
    add_rule(repo)
    original, = bill(repo, day=None)["rows"]
    repo.confirm_delivery_bill(original, request_id=rid(), actor=ACTOR)
    current = bill(repo, day=None, top_up="1.25")["rows"]
    fresh = bill(repo, day=None, top_up="1.25", fresh=True)["rows"]
    assert current[0]["ronghui_delivery_fee"] == "41.7500"
    assert repo.delivery_items(["R001"])["R001"]["ronghui_amount"] == "54.5000"
    writes, results = _refresh_plan(repo, current, fresh)
    assert results[0]["outcome"] == "refresh" and results[0]["before"] == results[0]["after"]
    assert repo.refresh_delivery_bills(writes, request_id=rid(), actor=ACTOR)["R001"]["ok"]
    saved = repo.delivery_items(["R001"])["R001"]
    assert saved["ronghui_amount"] == "55.7500" and saved["payable_total"] == original["payable_total"]
    assert saved["settlement_weight"] == "45.5000" and saved["pieces"] == 2 and saved["arrival_date"] == "2026-11-05"
    refreshed = bill(repo, day=None, top_up="1.25")["rows"]
    assert _refresh_plan(repo, refreshed, fresh)[1][0]["outcome"] == "unchanged"


def test_rule_value_added_selection_saves_edits_and_guards_confirm(repo):
    """每版规则勾选算给司机的增值费（2026-12-04 用户定）：存进规则、可改，改了旧查询不能确认。"""
    unloading = [{"fee_kind": "k-unload", "fee_name": "卸货费", "ronghui_type": "付卸货费"}]
    created = repo.create_delivery_rule({"effective_from": "2026-11-01", "rounding": "exact", "value_added": unloading,
                                         "segments": [{"from": "0", "first_weight": "30", "first_price": "10",
                                                       "extra_price": "0.5"}]}, request_id=rid(), actor=ACTOR)
    stored = next(rule for rule in repo.delivery_rules() if rule["id"] == created["id"])
    assert stored["value_added"] == unloading and stored["revision"] == 1
    row = bill(repo)["rows"][0]
    assert row["value_added_total"] == "12.0000" and row["value_added_rule_revision"] == 1
    # 改成不算增值费：版本加 1，原查询结果确认被拒，重新查询后卸货费算其他收入。
    changed = repo.update_delivery_rule_value_added(created["id"], {"expected_revision": 1, "value_added": []},
                                                    request_id=rid(), actor=ACTOR)
    assert changed["revision"] == 2
    with pytest.raises(FinanceError) as stale:
        repo.confirm_delivery_bill(row, request_id=rid(), actor=ACTOR)
    assert stale.value.code == "DELIVERY_RULE_CHANGED"
    with pytest.raises(FinanceError) as conflict:
        repo.update_delivery_rule_value_added(created["id"], {"expected_revision": 1, "value_added": unloading},
                                              request_id=rid(), actor=ACTOR)
    assert conflict.value.code == "DELIVERY_RULE_CHANGED"
    fresh = bill(repo)["rows"][0]
    assert fresh["value_added_total"] == "0.0000" and fresh["other_income"] == "14.0000"
    assert repo.confirm_delivery_bill(fresh, request_id=rid(), actor=ACTOR)["payable_total"] == "17.7500"
    with pytest.raises(FinanceValidationError):
        repo.update_delivery_rule_value_added(created["id"], {"expected_revision": 2}, request_id=rid(), actor=ACTOR)


def test_finance_rejects_autocommit_before_writing(database, repo):
    row = bill(repo)["rows"][0]
    unsafe = FinanceRepository(lambda: database._connection(autocommit=True))
    with pytest.raises(RuntimeError, match="autocommit=False"):
        unsafe.save_delivery_extra_fee(row, {"amount": "3", "reason": "测试"}, request_id=rid(), actor=ACTOR)
    assert not repo.delivery_items(["R001"])


def test_agent_pool_event_failure_rolls_back_and_retry_is_idempotent(database, repo, monkeypatch):
    import pymysql
    from shared.connection_pool import PooledConnectionFactory

    # Exercise the same pooled factory as Agent, including return after rollback.
    from main import _orchestration_connection
    monkeypatch.setenv("AGENT_DB_NAME", database.database)
    pool = PooledConnectionFactory(_orchestration_connection)
    ledger = FinanceRepository(pool, book_id=1)
    request_id = rid()
    row = bill(repo)["rows"][0]
    payload = {"amount": "3", "reason": "测试"}
    original = pymysql.cursors.DictCursor.execute
    pending = []

    def fail_event(cursor, sql, *args, **kwargs):
        if sql.startswith("INSERT INTO finance_events"):
            original(cursor, "SELECT extra_fee FROM finance_delivery_bill_items WHERE tracking_number='R001'")
            pending.append(cursor.fetchone()["extra_fee"])
            raise RuntimeError("event write failed")
        return original(cursor, sql, *args, **kwargs)

    def save():
        return ledger.save_delivery_extra_fee(row, payload, request_id=request_id, actor=ACTOR)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(pymysql.cursors.DictCursor, "execute", fail_event)
            with pytest.raises(RuntimeError, match="event write failed"):
                save()
        assert pending == [3]
        assert not repo.delivery_items(["R001"])
        assert pool.idle_count() == 1
        first = save()
        assert save() == first and first["revision"] == 1
        assert repo.delivery_items(["R001"])["R001"]["extra_fee"] == "3.0000"
        with database._connection() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) AS n FROM finance_events WHERE request_id=%s", (request_id,))
            assert cursor.fetchone()["n"] == 1
    finally:
        pool.close()


def test_concurrent_confirm_one_revision_one_event(database, repo):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    add_rule(repo)
    repo.save_delivery_extra_fee(bill(repo)["rows"][0], {"amount": "3", "reason": "测试"},
                                 request_id=rid(), actor=ACTOR)
    row = bill(repo)["rows"][0]
    ready = Barrier(2, timeout=10)

    def confirm(request_id):
        ready.wait()
        try:
            return repo.confirm_delivery_bill(row, request_id=request_id, actor=ACTOR)["revision"]
        except FinanceError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(confirm, [rid(), rid()]))
    assert set(results) == {2, "DELIVERY_BILL_CHANGED"}
    assert repo.delivery_items(["R001"])["R001"]["status"] == "confirmed"
    with database._connection() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) AS n FROM finance_events WHERE action='delivery_bill_confirm'")
        assert cursor.fetchone()["n"] == 1


def _saved_deliveries(repo, count=2):
    add_rule(repo)
    driver = repo.create_delivery_driver({"name": "月结司机"}, request_id=rid(), actor=ACTOR)["id"]
    seed = bill(repo, unloading="0")["rows"][0]
    items = []
    for index in range(count):
        row = {**seed, "tracking_number": f"R{index+1:03d}", "arrival_date": "2026-11-30" if not index else "2026-12-01"}
        repo.assign_delivery_drivers([row], driver, request_id=rid(), actor=ACTOR)
        row.update(item_revision=1, driver_id=driver)
        result = repo.confirm_delivery_bill(row, request_id=rid(), actor=ACTOR)
        items.append({"tracking_number": row["tracking_number"], "revision": result["revision"]})
    return driver, items


def _draft(repo, driver, action, target=None, request_id=None, **extra):
    body = {"action": action, "driver_id": driver, **extra}
    if target:
        body.update(draft_id=target["id"], expected_revision=target["revision"])
    return repo.change_delivery_draft(body, request_id=request_id or rid(), actor=ACTOR)


def _settle(repo, driver, items, draft=None):
    payload = {"driver_id": driver, "items": items}
    if draft:
        payload.update(draft_id=draft["id"], draft_revision=draft["revision"])
    return repo.create_driver_settlement(payload, request_id=rid(), actor=ACTOR)


def test_refresh_draft_updates_site_fee_once_when_other_income_offsets_change(repo):
    driver, items = _saved_deliveries(repo, 1)
    draft = _draft(repo, driver, "create", name="分项核对", items=items)
    original, = repo.driver_settlement_candidates(driver, draft_id=draft["id"])["confirmed"]
    assert original["ronghui_delivery_fee"] == "40.5000" and original["ronghui_amount"] == "42.5000"

    # 与原单同日期、同笔数，派送费增加 1.25 元，手续费减少 1.25 元。
    latest = dict(day=original["arrival_date"], unloading="0", site_fee="41.75", commission="0.75")
    current, fresh = bill(repo, **latest)["rows"], bill(repo, fresh=True, **latest)["rows"]
    assert current[0]["ronghui_types"] == fresh[0]["ronghui_types"] != original["ronghui_types"]
    assert fresh[0]["ronghui_amount"] == original["ronghui_amount"]
    writes, results = _refresh_plan(repo, current, fresh)
    assert results[0]["outcome"] == "refresh" and results[0]["before"] == results[0]["after"]
    assert repo.refresh_delivery_bills(writes, request_id=rid(), actor=ACTOR)["R001"]["ok"]

    saved, = repo.driver_settlement_candidates(driver, draft_id=draft["id"])["confirmed"]
    assert saved["revision"] == original["revision"] + 1
    assert saved["ronghui_delivery_fee"] == "41.7500" and saved["ronghui_types"] == fresh[0]["ronghui_types"]
    assert saved["payable_total"] == original["payable_total"] and saved["ronghui_amount"] == original["ronghui_amount"]
    writes, results = _refresh_plan(repo, bill(repo, **latest)["rows"], bill(repo, fresh=True, **latest)["rows"])
    assert not writes and results[0]["outcome"] == "unchanged"


def test_historical_bill_keeps_fee_date_through_draft_refresh_and_settlement(repo):
    driver = repo.create_delivery_driver({"name": "示例司机"}, request_id=rid(), actor=ACTOR)["id"]
    add_rule(repo)
    add_rule(repo, effective="2026-11-05", start="22", driver_id=driver)
    add_rule(repo, effective="2026-11-06", start="14", driver_id=driver)
    quote, = bill(repo, day=None, preview_driver_id=driver, unloading="0")["rows"]
    assert quote["delivery_fee"] == "29.7500" and quote["driver_id"] is None
    assert repo.assign_delivery_drivers([quote], driver, request_id=rid(), actor=ACTOR)["succeeded"] == 1
    assigned, = bill(repo, day=None, unloading="0")["rows"]
    repo.confirm_delivery_bill(assigned, request_id=rid(), actor=ACTOR)
    saved = repo.delivery_items(["R001"])["R001"]
    items = [{"tracking_number": "R001", "revision": saved["revision"]}]
    draft = _draft(repo, driver, "create", name="历史运单", items=items)
    current = bill(repo, day=None)["rows"]
    assert current[0]["payable_total"] == "29.7500"
    fresh = bill(repo, day=None, fresh=True)["rows"]
    writes, _ = _refresh_plan(repo, current, fresh)
    assert repo.refresh_delivery_bills(writes, request_id=rid(), actor=ACTOR)["R001"]["ok"]
    candidate, = repo.driver_settlement_candidates(driver, draft_id=draft["id"])["confirmed"]
    assert candidate["value_added_total"] == "12.0000" and candidate["payable_total"] == "41.7500"
    items[0]["revision"] = candidate["revision"]
    settled = _settle(repo, driver, items, draft)
    assert settled["item_count"] == 1 and settled["payable_total"] == "41.7500"
    line, = repo.driver_settlement(settled["id"])["lines"]
    for row in (quote, assigned, saved, candidate, line):
        assert str(row["arrival_date"]) == "2026-11-05" and row["date_source"] == "settlement"
        assert row["delivery_fee"] == "29.7500"
    writes, results = _refresh_plan(repo, bill(repo, day=None)["rows"], fresh)
    assert not writes and results[0]["outcome"] == "skipped"
    with pytest.raises(FinanceError):
        _settle(repo, driver, items)


def test_named_drafts_keep_saved_rows_and_prevent_double_settlement(repo, database):
    repo = FinanceRepository(lambda: database._connection(), capability="delivery")
    driver, items = _saved_deliveries(repo)
    other = repo.create_delivery_driver({"name": "另一位司机"}, request_id=rid(), actor=ACTOR)["id"]
    old = repo.driver_settlement_candidates(driver)
    assert old["drafts"] == [] and len(old["confirmed"]) == 2
    assert all("ronghui_types" not in row for row in old["confirmed"])
    request = rid()
    nov = _draft(repo, driver, "create", name="十一月", items=items[:1], request_id=request)
    assert nov == _draft(repo, driver, "create", name="十一月", items=items[:1], request_id=request)
    dec = _draft(repo, driver, "create", name="十二月")
    with pytest.raises(FinanceError, match="同名"):
        _draft(repo, driver, "create", name=" 十二月 ")
    with pytest.raises(FinanceError, match="十一月"):
        _draft(repo, driver, "add", dec, items=items)
    assert not repo.driver_settlement_candidates(driver, draft_id=dec["id"])["confirmed"]
    with pytest.raises(FinanceError):
        _draft(repo, other, "create", name="跨司机", items=items)
    with pytest.raises(FinanceError):
        repo.driver_settlement_candidates(other, draft_id=nov["id"])
    assert repo.driver_settlement_candidates(driver)["confirmed"] == old["confirmed"][1:]
    assert bill(repo)["rows"][0]["draft_name"] == "十一月"
    with pytest.raises(FinanceError, match="十一月"):
        _settle(repo, driver, items)
    with pytest.raises(FinanceError, match="完整草稿"):
        _settle(repo, driver, items, nov)
    with pytest.raises(FinanceError, match="十一月"):
        repo.revoke_delivery_bill("R001", {"expected_revision": 2}, request_id=rid(), actor=ACTOR)
    assert repo.assign_delivery_drivers([bill(repo)["rows"][0]], other, request_id=rid(), actor=ACTOR)["failed"] == 1
    dec2 = _draft(repo, driver, "add", dec, items=items[1:])
    with pytest.raises(FinanceError, match="已变更"):
        _draft(repo, driver, "delete", dec)
    renamed = _draft(repo, driver, "rename", dec2, name="十二月补扫")
    assert _draft(repo, driver, "remove", renamed, items=items[1:])["item_count"] == 0
    assert _draft(repo, driver, "delete", nov)["released"] == 1
    after = repo.driver_settlement_candidates(driver)
    assert after["confirmed"] == old["confirmed"] and after["totals"] == old["totals"]


def test_refresh_edit_unpaid_preserves_snapshot_and_locks_paid(repo):
    driver, items = _saved_deliveries(repo)
    nov = _draft(repo, driver, "create", name="十一月", items=items[:1])
    writes, _ = _refresh_plan(repo, bill(repo)["rows"], bill(repo, fresh=True)["rows"])
    assert repo.refresh_delivery_bills(writes, request_id=rid(), actor=ACTOR)["R001"]["ok"]
    with pytest.raises(FinanceError, match="已被别人修改"):
        _settle(repo, driver, items[:1], nov)
    saved = repo.driver_settlement_candidates(driver, draft_id=nov["id"])["confirmed"][0]
    assert saved["payable_total"] == "29.7500"
    old_id = _settle(repo, driver, [{"tracking_number": "R001", "revision": saved["revision"]}], nov)["id"]
    original = repo.driver_settlement(old_id)
    assert original["note"] == "十一月"
    request = rid()
    back = repo.change_driver_settlement(old_id, "edit", {"expected_revision": 1}, request_id=request, actor=ACTOR)
    assert back == repo.change_driver_settlement(old_id, "edit", {"expected_revision": 1}, request_id=request, actor=ACTOR)
    assert back["released"] == 1 and repo.driver_settlement(old_id)["status"] == "void"
    edit = repo.driver_settlement_candidates(driver, draft_id=back["draft_id"])
    target = edit["drafts"][0]
    line = {"tracking_number": "R001", "revision": edit["confirmed"][0]["revision"]}
    with pytest.raises(FinanceError):
        _draft(repo, driver, "extra", target, items=[line], amount="5", reason="")
    target = _draft(repo, driver, "extra", target, items=[line], amount="5", reason="等候")
    target = _draft(repo, driver, "add", target, items=items[1:])
    new_lines = repo.driver_settlement_candidates(driver, draft_id=target["id"])["confirmed"]
    replacement = _settle(repo, driver, [{k: row[k] for k in ("tracking_number", "revision")} for row in new_lines], target)
    assert replacement["payable_total"] == "52.5000" and replacement["item_count"] == 2
    assert repo.driver_settlement(old_id)["lines"] == original["lines"]
    assert repo.driver_settlement_candidates(driver)["drafts"] == []
    _pay(repo, replacement["id"])
    with pytest.raises(FinanceError, match="未付款"):
        repo.change_driver_settlement(replacement["id"], "edit", {"expected_revision": 2}, request_id=rid(), actor=ACTOR)
    assert repo.driver_settlement(replacement["id"])["status"] == "paid"


def test_posted_settlement_cannot_return_to_draft(repo, database):
    driver, items = _saved_deliveries(repo, 1)
    key = _settle(repo, driver, items)["id"]
    voucher = repo.create_draft({"voucher_type": "manual", "posting_date": "2026-11-30", "summary": "测试来源",
                                 "lines": [{"account_code": "1001", "debit": "17.75", "credit": ""},
                                           {"account_code": "500101", "debit": "", "credit": "17.75"}]},
                                request_id=rid(), actor=ACTOR)
    with database._connection() as conn, conn.cursor() as c:
        c.execute("INSERT INTO finance_voucher_sources(book_id,voucher_id,line_no,kind,source_id,amount,source_revision)"
                  " VALUES(1,%s,1,'delivery',%s,17.75,1)", (voucher["id"], key))
        conn.commit()
    add_rule(repo, driver_id=driver, start="88")
    delivery = FinanceRepository(lambda: database._connection(), capability="delivery")
    preview = delivery.preview_delivery_reprice({"driver_id": driver})
    assert not preview["updated"] and "有效凭证" in preview["excluded"][0]["reason"]
    with pytest.raises(FinanceError, match="财务凭证"):
        repo.change_driver_settlement(key, "edit", {"expected_revision": 1}, request_id=rid(), actor=ACTOR)
    assert repo.driver_settlement(key)["status"] == "settled"
    assert repo.delivery_items(["R001"])["R001"]["settlement_id"] == key
    assert repo.driver_settlement_candidates(driver)["drafts"] == []


def test_concurrent_draft_claims_are_exclusive(repo, database):
    from concurrent.futures import ThreadPoolExecutor

    repo = FinanceRepository(lambda: database._connection(), capability="delivery")
    driver, items = _saved_deliveries(repo, 1)
    targets = [_draft(repo, driver, "create", name=name) for name in ("批次甲", "批次乙")]

    def claim(target):
        try:
            _draft(repo, driver, "add", target, items=items)
            return "saved"
        except FinanceError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(claim, targets)) == ["DELIVERY_DRAFT_OCCUPIED", "saved"]
    assert sorted(d["item_count"] for d in repo.driver_settlement_candidates(driver)["drafts"]) == [0, 1]


def test_payment_and_edit_cannot_both_succeed(repo, database):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    repo = FinanceRepository(lambda: database._connection(), capability="delivery")
    driver, items = _saved_deliveries(repo, 2)
    key = _settle(repo, driver, items)["id"]
    start = Barrier(2)

    def change(action):
        start.wait(timeout=10)
        try:
            if action=="paid":
                return _pay(repo,key)["status"]
            return repo.change_driver_settlement(key, action, {"expected_revision": 1},
                                                 request_id=rid(), actor=ACTOR)["status"]
        except FinanceError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(change, ("edit", "paid")))
    status = repo.driver_settlement(key)["status"]
    assert status in ("void", "paid")
    assert sorted(results) == ["DELIVERY_SETTLEMENT_CHANGED", status]
    assert [d["item_count"] for d in repo.driver_settlement_candidates(driver)["drafts"]] == (
        [2] if status == "void" else [])
    assert {r["settlement_id"] for r in repo.delivery_items(["R001", "R002"]).values()} == (
        {None} if status == "void" else {key})


def test_unpaid_edit_checks_each_snapshot_even_when_total_still_matches(repo, database):
    driver, items = _saved_deliveries(repo, 2)
    key = _settle(repo, driver, items)["id"]
    with database._connection() as conn, conn.cursor() as cur:
        cur.execute("UPDATE finance_delivery_driver_settlement_lines"
                    " SET payable_total=payable_total+IF(tracking_number='R001',1,-1) WHERE settlement_id=%s", (key,))
        assert cur.rowcount == 2
        conn.commit()
    with pytest.raises(FinanceError, match="不一致"):
        repo.change_driver_settlement(key, "edit", {"expected_revision": 1}, request_id=rid(), actor=ACTOR)
    assert repo.driver_settlement(key)["status"] == "settled"
    assert not repo.driver_settlement_candidates(driver)["drafts"]


def test_date_preview_scope_overlap_stale_and_confirmed_amounts(repo):
    driver, items = _saved_deliveries(repo)
    first = add_rule(repo, effective="2026-11-25", driver_id=driver)
    add_rule(repo, effective="2026-12-01", driver_id=driver)
    data = {"expected_revision": 1, "effective_from": "2026-12-02"}
    preview = repo.preview_delivery_rule_date(first["id"], data)
    # 12 月 1 日已有另一版规则，移动日期只影响 11 月 30 日那单。
    assert preview["affected"] == preview["confirmed"] == 1
    with pytest.raises(FinanceError, match="已有在用"):
        repo.preview_delivery_rule_date(first["id"], {**data, "effective_from": "2026-12-01"})
    with pytest.raises(FinanceError, match="影响范围"):
        repo.update_delivery_rule_date(first["id"], {**data, "preview_hash": "stale"}, request_id=rid(), actor=ACTOR)
    before = repo.driver_settlement_candidates(driver)
    payload = {**data, "preview_hash": preview["preview_hash"]}
    request_id = rid()
    updated = repo.update_delivery_rule_date(first["id"], payload, request_id=request_id, actor=ACTOR)
    assert updated["revision"] == 2 and updated["previous"] == "2026-11-25"
    assert repo.update_delivery_rule_date(first["id"], payload, request_id=request_id, actor=ACTOR) == updated
    assert repo.driver_settlement_candidates(driver) == before
    with pytest.raises(FinanceError, match="规则已变化"):
        repo.update_delivery_rule_date(first["id"], payload, request_id=rid(), actor=ACTOR)
    assert len(items) == 2


def test_driver_edits_and_manual_row_are_atomic_and_reach_settlement(repo):
    driver, items = _saved_deliveries(repo)
    draft = _draft(repo, driver, "create", name="测试", items=items)
    values = {"arrival_date": "2026-11-02", "settlement_weight": "60.5", "delivery_fee": "20",
              "value_added_total": "4.5", "extra_fee": "1.25", "extra_fee_reason": "搬运", "to_pay_amount": "50"}
    scope = {"driver_id": driver, "draft_id": draft["id"], "draft_revision": draft["revision"]}
    manual = {**scope, **values, "tracking_number": "manual001", "confirmed": True}
    with pytest.raises(FinanceValidationError):
        repo.add_manual_delivery({**manual, "confirmed": False}, request_id=rid(), actor=ACTOR)
    key = rid()
    saved = repo.add_manual_delivery(manual, request_id=key, actor=ACTOR)
    assert repo.add_manual_delivery(manual, request_id=key, actor=ACTOR) == saved
    assert saved["tracking_number"] == "MANUAL001"
    scope["draft_revision"] += 1
    with pytest.raises(FinanceError, match="已有记录"):
        repo.add_manual_delivery({**manual, **scope}, request_id=rid(), actor=ACTOR)
    data = {**scope, "items": [{**items[0], "changes": values}, {**items[1], "changes": {"to_pay_amount": "0"}}]}
    with pytest.raises(FinanceError):
        repo.edit_delivery_candidates({"driver_id": driver, "items": data["items"]}, request_id=rid(), actor=ACTOR)
    with pytest.raises(FinanceError):
        repo.edit_delivery_candidates({**data, "items": [data["items"][0], {**data["items"][1], "revision": 99}]},
                                      request_id=rid(), actor=ACTOR)
    assert repo.delivery_items(["R001"])["R001"]["arrival_date"] == "2026-11-30"
    with pytest.raises(FinanceValidationError):
        repo.edit_delivery_candidates({**scope, "items": [{**items[0], "changes": {"payable_total": "0"}}]},
                                      request_id=rid(), actor=ACTOR)
    edited = repo.edit_delivery_candidates(data, request_id=rid(), actor=ACTOR)
    assert edited["updated"] == 2
    assert Decimal(edited["changes"][0]["before"]["to_pay_amount"]) == Decimal("300")
    result = repo.driver_settlement_candidates(driver, draft_id=draft["id"])
    rows = {r["tracking_number"]: r for r in result["confirmed"]}
    assert len(rows) == 3 and rows["R001"]["payable_total"] == rows["MANUAL001"]["payable_total"] == "25.7500"
    assert rows["MANUAL001"]["entry_source"] == "manual" and rows["R001"]["driver_edited"]
    assert rows["MANUAL001"]["ronghui_delivery_fee"] is rows["MANUAL001"]["ronghui_types"] is None
    assert rows["R001"]["ronghui_delivery_fee"] == "40.5000" and rows["R001"]["delivery_fee"] == "20.0000"
    assert rows["MANUAL001"]["date_source"] == rows["R001"]["date_source"] == "manual"
    assert rows["R002"]["date_source"] == "arrival"
    assert rows["R001"]["arrival_date"] == "2026-11-02" and rows["R001"]["settlement_weight"] == "60.5000"
    assert result["totals"]["to_pay"] == "100.0000"
    assert repo.delivery_items(["MANUAL001"])["MANUAL001"]["ronghui_amount"] is None
    settlement = _settle(repo, driver, [{"tracking_number": code, "revision": r["revision"]} for code, r in rows.items()],
                         result["drafts"][0])
    detail = repo.driver_settlement(settlement["id"])
    assert detail["to_pay_total"] == "100.0000" and detail["payable_total"] == result["totals"]["payable"]
    with pytest.raises(FinanceError):
        repo.edit_delivery_candidates({"driver_id": driver, "items": [{**items[0], "revision": rows["R001"]["revision"],
                                                                       "changes": {"delivery_fee": "99"}}]},
                                      request_id=rid(), actor=ACTOR)


def test_ungrouped_driver_edits_preserve_override_and_protect_refresh(repo):
    driver, items = _saved_deliveries(repo, 1)
    payload = {"driver_id": driver, "items": [{**items[0], "changes": {"delivery_fee": "22", "to_pay_amount": "0"}}]}
    key = rid()
    result = repo.edit_delivery_candidates(payload, request_id=key, actor=ACTOR)
    assert result == repo.edit_delivery_candidates(payload, request_id=key, actor=ACTOR)
    current = bill(repo)["rows"]
    assert current[0]["to_pay_amount"] == "0.0000" and current[0]["delivery_fee"] == "22.0000"
    writes, report = _refresh_plan(repo, current, bill(repo, fresh=True)["rows"])
    assert not writes and report[0]["outcome"] == "skipped"


def test_manual_driver_write_uses_delivery_capability_and_rejects_duplicates(database, repo):
    from concurrent.futures import ThreadPoolExecutor

    driver = repo.create_delivery_driver({"name": "补录司机"}, request_id=rid(), actor=ACTOR)["id"]
    payload = {"tracking_number": "XM011", "driver_id": driver, "confirmed": True, "arrival_date": "2026-11-01",
               "settlement_weight": "18.5", "delivery_fee": "11", "value_added_total": "0", "extra_fee": "0",
               "extra_fee_reason": "", "to_pay_amount": "0"}

    def save():
        store = FinanceRepository(lambda: database._connection(), capability="delivery")
        try:
            return store.add_manual_delivery(payload, request_id=rid(), actor=ACTOR)["tracking_number"]
        except FinanceError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(lambda _: save(), range(2))) == ["DELIVERY_ALREADY_EXISTS", "XM011"]
    assert len(repo.driver_settlement_candidates(driver)["confirmed"]) == 1
    for field, invalid in (("extra_fee", "1"), ("delivery_fee", "-1"), ("settlement_weight", "1e2"),
                           ("arrival_date", "2026-11-31"), ("to_pay_amount", ""), ("value_added_total", "1.23456")):
        with pytest.raises(FinanceValidationError):
            repo.add_manual_delivery({**payload, field: invalid}, request_id=rid(), actor=ACTOR)


def _reprice_body(preview):
    return {"driver_id": preview["driver_id"], "preview_hash": preview["preview_hash"], "confirmed": True}


def test_reprice_scope_settlements_drafts_handwritten_and_replay(repo, database):
    repo = FinanceRepository(lambda: database._connection(), capability="delivery")
    driver, items = _saved_deliveries(repo, 7)
    changes = [
        {**items[0], "changes": {"to_pay_amount": "19", "extra_fee": "4", "extra_fee_reason": "卸货",
                                "value_added_total": "8"}},
        {**items[1], "changes": {"delivery_fee": "0"}},
        {**items[2], "changes": {"settlement_weight": "60"}},
    ]
    repo.edit_delivery_candidates({"driver_id": driver, "items": changes}, request_id=rid(), actor=ACTOR)
    for row in items[:3]:
        row["revision"] += 1
    # 再改到付，仍须保留已手填的 0 元派费。
    repo.edit_delivery_candidates({"driver_id": driver, "items": [{**items[1], "changes": {"to_pay_amount": "8"}}]},
                                  request_id=rid(), actor=ACTOR)
    items[1]["revision"] += 1
    first = _settle(repo, driver, items[:2])["id"]
    paid = _settle(repo, driver, items[3:4])["id"]
    _pay(repo, paid)
    paid_before = repo.driver_settlement(paid)
    left = _draft(repo, driver, "create", name="甲", items=items[2:3])
    right = _draft(repo, driver, "create", name="乙", items=items[4:6])
    repo.add_manual_delivery({"driver_id": driver, "tracking_number": "M003", "confirmed": True,
                              "arrival_date": "2026-12-01", "settlement_weight": "40", "delivery_fee": "11",
                              "value_added_total": "4.5", "extra_fee": "0", "extra_fee_reason": "", "to_pay_amount": "9"},
                             request_id=rid(), actor=ACTOR)
    other = repo.create_delivery_driver({"name": "次司机"}, request_id=rid(), actor=ACTOR)["id"]
    add_rule(repo, driver_id=driver, start="20")
    preview = repo.preview_delivery_reprice({"driver_id": driver})
    assert repo.preview_delivery_reprice({"driver_id": other})["total"] == 0
    assert preview["total"] == 8 and preview["updated"] == 5
    assert {i["tracking_number"] for i in preview["excluded"]} == {"R002", "M003", "R004"}
    assert Decimal(preview["delta"]) == Decimal("57.25")
    assert len(preview["settlements"]) == 1 and preview["settlements"][0]["id"] == first
    original = repo.driver_settlement(first)
    assert original["payable_total"] == "29.7500"
    body, request = _reprice_body(preview), rid()
    for bad in ({**body, "confirmed": False}, {**body, "driver_id": None}, {**body, "changes": []},
                {**body, "preview_hash": "x"}):
        with pytest.raises(FinanceError):
            repo.reprice_delivery_fees(bad, request_id=rid(), actor=ACTOR)
    assert repo.driver_settlement(first) == original
    result = repo.reprice_delivery_fees(body, request_id=request, actor=ACTOR)
    assert result == preview == repo.reprice_delivery_fees(body, request_id=request, actor=ACTOR)
    assert repo.driver_settlement(paid) == paid_before
    saved = repo.driver_settlement(first)
    assert saved["payable_total"] == "39.7500" and saved["delivery_total"] == "27.7500"
    assert saved["to_pay_total"] == "27.0000" and saved["revision"] == 2
    assert {r["tracking_number"]: r["delivery_fee"] for r in saved["lines"]} == {"R001": "27.7500", "R002": "0.0000"}
    assert saved["extra_fee_total"] == "4.0000" and saved["value_added_total"] == "8.0000"
    assert repo.delivery_items(["R003"])["R003"]["delivery_fee"] == "35.0000"
    assert repo.delivery_items(["M003"])["M003"]["delivery_fee"] == "11.0000"
    assert {r["id"]: r["revision"] for r in repo.driver_settlement_candidates(driver)["drafts"]} == {
        left["id"]: left["revision"] + 1, right["id"]: right["revision"] + 1}
    assert repo.preview_delivery_reprice({"driver_id": None})["updated"] == 0
    with pytest.raises(FinanceError):
        _pay(repo, first)


def test_reprice_rejects_stale_payment_rule_and_confirmation(repo):
    driver, items = _saved_deliveries(repo, 2)
    sid = _settle(repo, driver, items[1:])["id"]
    rule = add_rule(repo, start="12", driver_id=driver)
    scope = {"driver_id": driver}
    preview = repo.preview_delivery_reprice(scope)
    _pay(repo, sid)
    with pytest.raises(FinanceError, match="重新预览"):
        repo.reprice_delivery_fees(_reprice_body(preview), request_id=rid(), actor=ACTOR)
    preview = repo.preview_delivery_reprice(scope)
    assert preview["updated"] == 1
    replace = {**scope, "effective_from": "2026-11-01", "rounding": "exact",
               "segments": [{"from": "0", "first_weight": "30", "first_price": "11", "extra_price": "0.5"}],
               "replace_id": rule["id"], "expected_revision": 1}
    with pytest.raises(FinanceError):
        repo.create_delivery_rule({**replace, "driver_id": None}, request_id=rid(), actor=ACTOR)
    new = repo.create_delivery_rule(replace, request_id=rid(), actor=ACTOR)
    assert new["replaced_id"] == rule["id"] != new["id"]
    with pytest.raises(FinanceError):
        repo.create_delivery_rule(replace, request_id=rid(), actor=ACTOR)
    with pytest.raises(FinanceError, match="重新预览"):
        repo.reprice_delivery_fees(_reprice_body(preview), request_id=rid(), actor=ACTOR)
    assert repo.delivery_items(["R001"])["R001"]["delivery_fee"] == "17.7500"
    latest = repo.preview_delivery_reprice(scope)
    assert Decimal(latest["delta"]) == 1
    repo.edit_delivery_candidates({**scope, "items": [{**items[0], "changes": {"delivery_fee": "7"}}]},
                                  request_id=rid(), actor=ACTOR)
    with pytest.raises(FinanceError, match="重新预览"):
        repo.reprice_delivery_fees(_reprice_body(latest), request_id=rid(), actor=ACTOR)
    assert repo.delivery_items(["R001"])["R001"]["delivery_fee"] == "7.0000"


def test_same_day_replacement_retains_used_version_and_reprices_by_date(repo):
    driver, _ = _saved_deliveries(repo, 3)
    old = repo.delivery_rules()[0]
    form = {"effective_from": old["effective_from"], "rounding": old["rounding"],
            "segments": [{**old["segments"][0], "first_price": "7"}, old["segments"][1]],
            "expected_revision": old["revision"], "replace_id": old["id"]}
    saved = repo.create_delivery_rule(form, request_id=rid(), actor=ACTOR)
    assert saved["replaced_id"] == old["id"]
    own = add_rule(repo, effective="2026-12-01", start="18", driver_id=driver)
    versions = {r["id"]: r for r in repo.delivery_rules()}
    assert versions[old["id"]]["status"] == "retired" and versions[old["id"]]["confirmed_count"] == 3
    assert versions[old["id"]]["content"] == old["content"]
    preview = repo.preview_delivery_reprice({"driver_id": None})
    assert preview["updated"] == 3 and Decimal(preview["delta"]) == 13
    assert [c["rule_id"] for c in preview["changes"]] == [saved["id"], own["id"], own["id"]]
    assert repo.delivery_items(["R001"])["R001"]["delivery_rule_id"] == old["id"]
    repo.reprice_delivery_fees(_reprice_body(preview), request_id=rid(), actor=ACTOR)
    assert repo.delivery_items(["R001"])["R001"]["delivery_fee"] == "14.7500"
    assert repo.delivery_items(["R002"])["R002"]["delivery_fee"] == "25.7500"


def test_repricing_corrupt_settlement_is_refused_and_race_pays_only_reviewed_total(repo, database):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    repo = FinanceRepository(lambda: database._connection(), capability="delivery")
    driver, items = _saved_deliveries(repo, 3)
    sid = _settle(repo, driver, items[:2])["id"]
    add_rule(repo, start="20", driver_id=driver)
    preview = repo.preview_delivery_reprice({"driver_id": driver})

    def change_sum(delta):
        with database._connection() as conn, conn.cursor() as cur:
            cur.execute("UPDATE finance_delivery_driver_settlements SET delivery_total=delivery_total+%s WHERE id=%s",
                        (delta, sid))
            conn.commit()

    change_sum(1)
    with pytest.raises(FinanceError, match="明细不符"):
        repo.reprice_delivery_fees(_reprice_body(preview), request_id=rid(), actor=ACTOR)
    assert repo.delivery_items(["R003"])["R003"]["delivery_fee"] == "17.7500"
    change_sum(-1)
    with database._connection() as conn, conn.cursor() as cur:
        cur.execute("UPDATE finance_delivery_driver_settlement_lines SET date_source='settlement' WHERE settlement_id=%s", (sid,))
        conn.commit()
        with pytest.raises(FinanceError, match="明细不符"):
            repo.preview_delivery_reprice({"driver_id": driver})
        cur.execute("UPDATE finance_delivery_driver_settlement_lines SET date_source='arrival' WHERE settlement_id=%s", (sid,))
        conn.commit()
    ready = Barrier(2)

    def run(action):
        ready.wait(timeout=10)
        try:
            if action == "paid":
                _pay(repo, sid)
            else:
                repo.reprice_delivery_fees(_reprice_body(preview), request_id=rid(), actor=ACTOR)
            return action
        except FinanceError as exc:
            assert exc.code in {"DELIVERY_REPRICE_CHANGED", "DELIVERY_SETTLEMENT_CHANGED"}
            return "stale"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(run, ("paid", "reprice")))
    assert outcomes.count("stale") == 1
    current = repo.driver_settlement(sid)
    assert current["revision"] == 2
    if "paid" in outcomes:
        assert (current["status"], current["payable_total"]) == ("paid", "35.5000")
    else:
        assert (current["status"], current["payable_total"]) == ("settled", "55.5000")


def test_ungrouped_export_includes_saved_ronghui_details_only_on_request(repo):
    from shared.finance.delivery_bills import manual_pricing_rows

    driver, automatic = _saved_deliveries(repo, 1)
    preview = manual_pricing_rows(
        codes=["M100"], arrivals=[], items={}, drivers={}, settings=repo.delivery_settings(),
        settlements=settlement_entries([
            {"BILL_CODE": "M100", "BALANCE_TYPE": "付派送费", "BALANCE_CUR_MONEY": "0",
             "BALANCE_DATE": "2026-11-20", "SETTLEMENT_WEIGHT": "5"},
            {"BILL_CODE": "M100", "BALANCE_TYPE": "付仓储费收入", "BALANCE_CUR_MONEY": "12.34",
             "BALANCE_DATE": "2026-11-21"},
        ]),
    )
    repo.add_manual_batch(
        {"driver_id": driver, "snapshot_id": "mock", "confirmed": True,
         "items": [{"tracking_number": "M100", "changes": {}}]}, preview, request_id=rid(), actor=ACTOR,
    )
    original = repo.driver_settlement_candidates(driver)
    for group in ("confirmed", "manual_pending"):
        assert "ronghui_types" not in original[group][0] and "ronghui_delivery_fee" not in original[group][0]
    export = repo.driver_settlement_candidates(driver, include_ronghui=True)
    pending, = export["manual_pending"]
    assert pending["ronghui_delivery_fee"] == "0.0000" and pending["ronghui_amount"] == "12.3400"
    assert pending["ronghui_types"] == preview[0]["ronghui_types"] and pending["delivery_fee"] is None
    assert export["confirmed"][0]["ronghui_delivery_fee"] == "40.5000"
    assert export["totals"] == original["totals"] and repo.driver_settlement_candidates(driver) == original
    draft = _draft(repo, driver, "create", name="核对明细", items=automatic)
    grouped = repo.driver_settlement_candidates(driver, draft_id=draft["id"])
    assert grouped["confirmed"] == export["confirmed"]
    assert repo.driver_settlement_candidates(driver, draft_id=draft["id"], include_ronghui=True) == grouped


def test_manual_pending_in_mixed_draft_cannot_settle_until_filled(repo):
    from shared.finance.delivery_bills import manual_pricing_rows

    driver, automatic = _saved_deliveries(repo, 1)
    draft = _draft(repo, driver, "create", name="混合填费", items=automatic)
    previews = manual_pricing_rows(codes=["M1234", "M9999"], arrivals=[], items={}, drivers={},
        settings=repo.delivery_settings(), settlements=settlement_entries([
            {"BILL_CODE": "M1234", "BALANCE_TYPE": "付派送费", "BALANCE_CUR_MONEY": "35.59",
             "BALANCE_DATE": "2026-08-26", "SETTLEMENT_WEIGHT": "5"},
            {"BILL_CODE": "M1234", "BALANCE_TYPE": "付卸货费", "BALANCE_CUR_MONEY": "15.11",
             "BALANCE_DATE": "2026-09-19"}]))
    payload = {"driver_id": driver, "draft_id": draft["id"], "draft_revision": 1, "snapshot_id": "mock",
               "confirmed": True, "items": [{"tracking_number": "M1234", "changes": {"delivery_fee": "20.51"}},
                                           {"tracking_number": "M9999", "changes": {}}]}
    result = repo.add_manual_batch(payload, previews, request_id=rid(), actor=ACTOR)
    assert result["pending"] == 2
    rows = repo.driver_settlement_candidates(driver, draft_id=draft["id"])
    assert rows["totals"]["count"] == 1 and len(rows["manual_pending"]) == 2
    pending = {line["tracking_number"]: line for line in rows["manual_pending"]}
    assert pending["M1234"]["ronghui_delivery_fee"] == "35.5900"
    assert pending["M1234"]["ronghui_types"] == previews[0]["ronghui_types"]
    assert pending["M9999"]["ronghui_delivery_fee"] is None and pending["M9999"]["ronghui_types"] == []
    saved = repo.delivery_items(["M1234", "M9999"])
    assert saved["M1234"]["value_added_total"] is saved["M1234"]["payable_total"] is None
    assert saved["M1234"]["ronghui_amount"] == "50.7000" and saved["M1234"]["delivery_rule_id"] is None
    assert saved["M9999"]["arrival_date"] is saved["M9999"]["ronghui_amount"] is None
    edits = {"driver_id": driver, "draft_id": draft["id"], "draft_revision": 2,
             "items": [{"tracking_number": "M1234", "revision": 1, "changes": {"value_added_total": "0"}},
                       {"tracking_number": "M9999", "revision": 1, "changes": {"value_added_total": "5.4",
                              "delivery_fee": "0", "arrival_date": "2026-08-21"}}]}
    with pytest.raises(FinanceError):
        repo.create_driver_settlement({**edits, "items": automatic + [
            {k: line[k] for k in ("tracking_number", "revision")} for line in edits["items"]]}, request_id=rid(), actor=ACTOR)
    repo.edit_delivery_candidates(edits, request_id=rid(), actor=ACTOR)
    done = repo.driver_settlement_candidates(driver, draft_id=draft["id"])
    assert not done["manual_pending"]
    filled, = [line for line in done["confirmed"] if line["tracking_number"] == "M1234"]
    assert filled["ronghui_delivery_fee"] == "35.5900" and filled["ronghui_types"] == previews[0]["ronghui_types"]
    assert Decimal(done["totals"]["payable"]) == Decimal(rows["totals"]["payable"]) + Decimal("25.91")
    assert repo.delivery_items(["M1234"])["M1234"]["ronghui_amount"] == "50.7000"
    result = repo.create_driver_settlement({**edits, "draft_revision": 3, "items": [
        {k: line[k] for k in ("tracking_number", "revision")} for line in done["confirmed"]]}, request_id=rid(), actor=ACTOR)
    assert result["item_count"] == 3 and result["payable_total"] == done["totals"]["payable"]


def test_driver_service_roles_and_temporary_profile(repo):
    driver = repo.create_delivery_driver({"name": "临时司机", "driver_type": "temporary", "service_role": "pickup"},
                                         request_id=rid(), actor=ACTOR)
    assert repo.delivery_drivers()[0]["driver_type"] == "temporary"
    with pytest.raises(FinanceError, match="仅接货"):
        repo.delivery_driver_names(require_active=driver["id"])
    repo.update_delivery_driver(driver["id"], {"service_role": "both", "expected_revision": 1}, request_id=rid(), actor=ACTOR)
    assert repo.delivery_driver_names(require_active=driver["id"]) == {driver["id"]: "临时司机"}


def test_complete_manual_batch_uses_server_snapshot_and_rolls_back_on_race(repo):
    from shared.finance.delivery_bills import manual_pricing_rows

    driver = repo.create_delivery_driver({"name": "外调司机", "driver_type": "temporary"},
                                         request_id=rid(), actor=ACTOR)
    preview = manual_pricing_rows(codes=["A100", "Z100"], arrivals=[], settlements={}, settings=repo.delivery_settings(),
                                  items={}, drivers={})
    complete = {"arrival_date": "2026-12-12", "delivery_fee": "23.70", "value_added_total": "0",
                "extra_fee": "1.8", "extra_fee_reason": "搬运"}
    item = {"tracking_number": "Z100", "changes": complete}
    payload = {"driver_id": driver["id"], "snapshot_id": "mock", "confirmed": True, "items": [item]}
    with pytest.raises(FinanceValidationError):
        repo.add_manual_batch({**payload, "items": [{**item, "changes": {**complete, "ronghui_amount": "99"}}]},
                              preview, request_id=rid(), actor=ACTOR)
    key = rid()
    result = repo.add_manual_batch(payload, preview, request_id=key, actor=ACTOR)
    assert result == repo.add_manual_batch(payload, preview, request_id=key, actor=ACTOR)
    assert result["pending"] == 0 and Decimal(result["items"][0]["payable_total"]) == Decimal("25.50")
    with pytest.raises(FinanceError) as duplicate:
        repo.add_manual_batch({**payload, "items": [{"tracking_number": "A100", "changes": {}}, item]},
                              preview, request_id=rid(), actor=ACTOR)
    assert duplicate.value.code == "DELIVERY_ALREADY_EXISTS"
    stored = repo.delivery_items(["Z100", "A100"])
    assert set(stored) == {"Z100"} and stored["Z100"]["status"] == "confirmed"
    assert stored["Z100"]["settlement_weight"] is stored["Z100"]["ronghui_amount"] is None
    assert stored["Z100"]["date_source"] == "manual" and stored["Z100"]["value_added_total"] == "0.0000"
