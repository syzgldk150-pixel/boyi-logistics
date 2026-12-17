"""司机申请与对账全流程，限定迁移后的本机隔离库。"""

import base64
import datetime as dt
import io
import json
import os
from decimal import Decimal
from uuid import uuid4

import pytest
from PIL import Image

from console.services.driver_delivery import admin, mobile
from shared.driver_dispatch import DriverError, ZONE
from shared.finance import FinanceActor, FinanceError, FinanceRepository
from shared.finance.driver_claims import office
from tests.test_finance_delivery_bills_mysql import ACTOR, add_rule, bill, database, require_loopback, rid  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")


def test_driver_claims_month_and_adjustment(database):  # noqa: F811
    repo = FinanceRepository(lambda: database._connection(), capability="delivery")
    add_rule(repo)
    did, other = [
        repo.create_delivery_driver({"name": label}, request_id=rid(), actor=ACTOR)["id"]
        for label in ("司机甲", "司机乙")
    ]

    def desk(action, **data):
        return office(repo, dict(action=action, **data), ACTOR, rid())

    def device(driver):
        with database._connection() as con, con.cursor() as c:
            ticket = admin(c, "activate", {"driver": driver}, "admin", True)["qr"].split("|")[1]
            result = mobile(c, "pair", {"ticket": ticket}, "")
            con.commit()

        def call(action, **data):
            with database._connection() as con, con.cursor() as c:
                reply = mobile(c, action, data, "Bearer " + result["session"])
                con.commit()
                return reply

        return call

    me, them = device(did), device(other)
    month = dt.datetime.now(ZONE).strftime("%Y-%m")
    ticket = dict(no="R001", kind="platform", name="卸货费", amount="48", reason="卸货到仓", requestId=uuid4().hex)
    with pytest.raises(DriverError):
        me("monthly", month=month, driver_id=other)
    with pytest.raises(DriverError):
        me("apply-fee", **ticket)
    assigned = repo.assign_delivery_drivers([bill(repo)["rows"][0]], did, request_id=rid(), actor=ACTOR)
    assert assigned["succeeded"] == 1
    with pytest.raises(DriverError):
        them("apply-fee", **ticket)
    with pytest.raises(DriverError):
        me("apply-fee", **ticket, photo="data:image/jpeg;base64,not-a-photo")

    def photo(color):
        buf = io.BytesIO()
        Image.new("RGB", (480, 360), color).save(buf, "JPEG")
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()

    ticket["photo"] = photo("white")
    key = me("apply-fee", **ticket)["id"]
    assert desk("list")["claims"][0]["has_photo"] and "photo" not in desk("list")["claims"][0]
    with Image.open(io.BytesIO(base64.b64decode(desk("photo", id=key)["photo"]))) as image:
        assert image.format == "JPEG" and image.size == (480, 360)
    with pytest.raises(DriverError):
        me("apply-fee", **{**ticket, "photo": photo("black")})
    assert me("apply-fee", **ticket)["id"] == key
    with pytest.raises(DriverError):
        me("apply-fee", **{**ticket, "requestId": uuid4().hex})
    desk("approve", id=key, revision=1, note="资料已核")
    desk("declare", id=key, revision=2, balance_type="付卸货费", amount="46.00", date="2026-11-02")
    extra = me("apply-fee", **{**ticket, "requestId": uuid4().hex, "kind": "other", "name": "搬运协作"})["id"]
    with pytest.raises(FinanceError):
        desk("approve", id=extra, revision=1, amount="4.50", note="核准")
    approved = desk("approve", id=extra, revision=1, amount="4.50", note="核准", checked=True)
    assert approved["on_bill"]
    row = bill(repo)["rows"][0]
    assert Decimal(row["extra_fee"]) == Decimal("4.5")
    repo.confirm_delivery_bill(row, request_id=rid(), actor=ACTOR)
    saved = repo.driver_settlement_candidates(did)["confirmed"][0]
    settled = repo.create_driver_settlement(
        dict(driver_id=did, items=[{"tracking_number": "R001", "revision": saved["revision"]}]),
        request_id=rid(),
        actor=ACTOR,
    )
    assert Decimal(settled["payable_total"]) == Decimal("34.25")
    with database._connection() as con, con.cursor() as c:
        c.execute("""INSERT INTO finance_delivery_income_checks(tracking_number,checked_at,issue,updated_by)
            VALUES('R001',NOW(6),'','test')""")
        c.execute("""INSERT INTO finance_delivery_income(tracking_number,balance_order,balance_type,balance_date,amount,included)
            VALUES('R001','A1','付卸货费','2026-11-03',12,1),('R001','A2','付卸货费','2026-12-04',15,1)""")
        con.commit()

    def get_claim():
        return next(r for r in desk("list")["claims"] if r["id"] == key)

    def get_match():
        return get_claim()["match"]

    assert get_claim()["platform_progress"] == "少结"
    assert get_claim()["driver_progress"] == "待补差"
    match = get_match()
    assert Decimal(match["delta"]) == 15 and Decimal(match["short"]) == 19
    with pytest.raises(FinanceError):
        desk("adjust", id=key, revision=3, basis="stale")
    adjusted = desk("adjust", id=key, revision=3, basis=match["basis"])
    assert Decimal(adjusted["amount"]) == 15
    with pytest.raises(FinanceError):
        desk("adjust", id=key, revision=3, basis=match["basis"])
    assert Decimal(get_match()["delta"]) == 0
    assert get_claim()["driver_progress"] == "待结算"
    adj = adjusted["adjustment_id"]
    desk("settle", id=adj, revision=1)
    with pytest.raises(FinanceError):
        desk("settle", id=adj, revision=1)
    assert get_claim()["driver_progress"] == "已结算待付款"
    report = me("monthly", month=month)
    assert "photo" not in json.dumps(report)
    assert "balance_order" not in json.dumps(report) and "actual" not in json.dumps(report)
    assert Decimal(report["summary"]["accrued"]) == 15
    assert Decimal(report["summary"]["opening"]) == Decimal("34.25")
    assert Decimal(report["summary"]["closing"]) == Decimal("49.25")
    assert them("monthly", month=month)["items"] == []
    assert them("monthly", month=month)["claims"] == []
    with pytest.raises(FinanceError):
        desk("month", driver_id=did, month=month)
    full = office(repo, dict(action="month", driver_id=did, month=month), FinanceActor("1", "管理员", True), rid())
    assert full["digest"] == report["digest"]
    response = dict(month=month, digest=report["digest"], status="disputed", reason="请核对费用")
    dispute = me("reconcile", **response)
    assert me("reconcile", **response) == dispute
    with pytest.raises(DriverError):
        me("reconcile", **{**response, "status": "confirmed", "reason": ""})
    desk("resolve", id=dispute["id"], note="已核对票号")
    assert me("monthly", month=month)["responses"][0]["reply"] == "已核对票号"
    assert me("reconcile", **{**response, "status": "confirmed", "reason": ""})["id"]
    with pytest.raises(DriverError):
        me("reconcile", **{**response, "digest": "stale"})
    # 原结算单已付款，补差未付。只认已付的同一费用项。
    with database._connection() as con, con.cursor() as c:
        c.execute(
            "UPDATE finance_delivery_driver_settlements SET status='paid',paid_at=NOW(),paid_by='test',"
            " payment_date='2026-11-30' WHERE id=%s",
            (settled["id"],),
        )
        con.commit()
    assert get_claim()["driver_progress"] == "已结算待付款"
    assert next(r for r in desk("list")["claims"] if r["id"] == extra)["driver_progress"] == "已结给司机"
    with database._connection() as con, con.cursor() as c:
        c.execute(
            "UPDATE finance_driver_adjustments SET status='paid',paid_at=NOW(),paid_by='test',"
            " payment_date=business_date WHERE id=%s",
            (adj,),
        )
        con.commit()
    assert get_claim()["driver_progress"] == "已结给司机"
    with database._connection() as con, con.cursor() as c:
        c.execute("""INSERT INTO finance_delivery_income(tracking_number,balance_order,balance_type,balance_date,amount,included)
            VALUES('R001','A3','付卸货费','2026-12-05',19,1)""")
        con.commit()
    assert get_claim()["platform_progress"] == "已到账"
    assert get_claim()["driver_progress"] == "待补差"
    assert Decimal(get_match()["delta"]) == 19
