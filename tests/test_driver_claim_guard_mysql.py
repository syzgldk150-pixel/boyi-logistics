"""核准后直接记入派件单的费用不能随改派转给其他人，也不能被手改覆盖。"""

import os
from decimal import Decimal
from uuid import uuid4

import pytest

from shared.driver_monthly import mobile_ledger
from shared.finance import FinanceError, FinanceRepository
from shared.finance.driver_claims import office
from tests.test_finance_delivery_bills_mysql import (
    ACTOR,
    _draft,
    _settle,
    add_rule,
    bill,
    database,  # noqa: F401
    require_loopback,  # noqa: F401
    rid,
)

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")


def test_approved_extra_stays_with_original_driver(database):  # noqa: F811
    r = FinanceRepository(database._connection, capability="delivery")
    add_rule(r)

    def save(method, *args):
        return method(*args, request_id=rid(), actor=ACTOR)

    def current():
        return bill(r)["rows"][0]

    a, b = [save(r.create_delivery_driver, {"name": name})["id"] for name in ("测试司机甲", "测试司机乙")]
    other = dict(current(), tracking_number="R002")
    assert save(r.assign_delivery_drivers, [current(), other], a)["succeeded"] == 2
    with database._connection() as con, con.cursor() as c:
        body = dict(no="R001", kind="other", name="协作", amount="5", reason="现场搬运", requestId=uuid4().hex)
        claim = mobile_ledger(c, a, "apply-fee", body)
        con.commit()
    approved = office(
        r,
        dict(action="approve", id=claim["id"], revision=1, note="已核实", amount="4.50", checked=True),
        ACTOR,
        rid(),
    )
    assert approved["on_bill"]
    # 同批中未关联申请的普通运单仍可转派。
    mixed = save(r.assign_delivery_drivers, [current(), dict(other, item_revision=1)], b)
    assert (mixed["succeeded"], mixed["failed"]) == (1, 1)
    assert mixed["results"][0]["error_code"] == "DELIVERY_CLAIM_LOCKED"
    assert r.delivery_items(["R002"])["R002"]["driver_id"] == b
    assert save(r.assign_delivery_drivers, [current()], None)["failed"] == 1
    with pytest.raises(FinanceError, match="已核准其他增值费"):
        save(r.save_delivery_extra_fee, current(), dict(amount="0", reason=""))
    assert current()["driver_id"] == a and Decimal(current()["extra_fee"]) == Decimal("4.5")
    saved = save(r.confirm_delivery_bill, current())
    item = dict(tracking_number="R001", revision=saved["revision"])
    assert save(r.assign_delivery_drivers, [current()], b)["failed"] == 1
    draft = _draft(r, a, "create", name="核准费用", items=[item])
    with pytest.raises(FinanceError, match="已核准其他增值费"):
        _draft(r, a, "extra", draft, items=[item], amount="10", reason="手改")

    def edit(**changes):
        return save(
            r.edit_delivery_candidates,
            dict(
                driver_id=a, draft_id=draft["id"], draft_revision=draft["revision"], items=[dict(item, changes=changes)]
            ),
        )

    with pytest.raises(FinanceError, match="已核准其他增值费"):
        edit(extra_fee="4.50", extra_fee_reason="抹掉原申请说明")
    assert edit(delivery_fee="22")["updated"] == 1
    item["revision"] += 1
    draft["revision"] += 1

    # 模拟旧记录上金额与申请不符，即使原单加总平衡，整张结算单仍需拒绝。
    def simulate_fee(value):
        with database._connection() as con, con.cursor() as c:
            c.execute(
                "UPDATE finance_delivery_bill_items SET payable_total=payable_total-extra_fee+%s,extra_fee=%s"
                " WHERE tracking_number='R001'",
                (value, value),
            )
            con.commit()

    simulate_fee("8.00")
    with pytest.raises(FinanceError, match="已核准其他增值费"):
        _settle(r, a, [item], draft)
    simulate_fee("4.50")
    result = _settle(r, a, [item], draft)
    assert Decimal(result["payable_total"]) == Decimal("22") + Decimal("12") + Decimal("4.50")


def test_platform_declaration_locks_only_declaring_driver(database):  # noqa: F811
    r = FinanceRepository(database._connection, capability="delivery")
    a, b = [
        r.create_delivery_driver({"name": label}, actor=ACTOR, request_id=rid())["id"]
        for label in ("申报司机甲", "申报司机乙")
    ]
    code = "R003"
    base = dict(bill(r)["rows"][0], tracking_number=code)

    def current():
        item = r.delivery_items([code]).get(code)
        return dict(base, item_revision=item["revision"] if item else None)

    def change(driver_id):
        return r.assign_delivery_drivers([current()], driver_id, actor=ACTOR, request_id=rid())["results"][0]

    assert change(a)["ok"]
    with database._connection() as con, con.cursor() as c:
        body = dict(no=code, kind="platform", name="卸货费", amount="5", reason="卸货", requestId=uuid4().hex)
        claim = mobile_ledger(c, a, "apply-fee", body)
        con.commit()
    assert change(b)["ok"] and change(a)["ok"]
    office(r, dict(action="approve", id=claim["id"], revision=1, note="已核对"), ACTOR, rid())
    assert change(b)["ok"] and change(a)["ok"]
    office(
        r,
        dict(action="declare", id=claim["id"], revision=2, balance_type="付卸货费", amount="5", date="2026-11-02"),
        ACTOR,
        rid(),
    )
    assert change(b)["error_code"] == "DELIVERY_CLAIM_LOCKED"
    assert change(None)["error_code"] == "DELIVERY_CLAIM_LOCKED"
    assert change(a)["ok"]
    # 平台申报不占用独立的其他增值费字段。
    saved = r.save_delivery_extra_fee(current(), dict(amount="3", reason="等候"), actor=ACTOR, request_id=rid())
    assert Decimal(saved["extra_fee"]) == Decimal("3")
