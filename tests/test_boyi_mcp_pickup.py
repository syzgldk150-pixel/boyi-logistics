"""Messages, fixed plugin decision, private MCP, original-page save and positive readback."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent.boyi_mcp import service_desk as board, service_pickup as pickup
from agent.tms_runtime import monitoring_yunda as yd
from scripts import boyi_mcp_daily as daily, boyi_mcp_day_sources as sources
from shared.automatic_pickups import evidence
from tests.test_boyi_mcp_batch import _session
from tests.test_boyi_mcp_service_desk import (
    _ACCOUNT, _ARG, _SITE, _USER, RH, ORIGINAL, _install, ack, service, clocks,  # noqa: F401
)

_RH = {"TX_LOGISTIC_ID": "test_01", "PREPARE_SITE": _SITE, "ORDER_TYPE": "小程序", "STATUS": 4,
       "CREATE_DATE": "2026-12-25 10:00:00", "SEND_NAME": "模拟客户不能回显", "ITEM_NAME": "测试物品"}
_YD = {"Replace_Id": "test_02", "Order_Id": "T1", "Order_Source": "690", "Ext_Field4": "", "Special_Area_Code": "",
       "Create_Time": _RH["CREATE_DATE"], "Sender_Address": "模拟客户不能回显",
       "Replace_Status_Code": "0", "Replace_Status": "待接单", "Info_Fee": "0.00"}


def _monitor(monkeypatch, platform, row):
    if platform == "yunda":
        return yd._transfer_item(row)
    account = RH.Account("test", "演练", object(), account_id=_ACCOUNT, site=_SITE, site_code="SD", employee_code="D")
    monkeypatch.setattr(RH, "_account_context", lambda *_: {})
    monkeypatch.setattr(RH, "_read_all", lambda *_args, **_kwargs: [row])
    monkeypatch.setattr(RH, "is_recent", lambda *_: True)
    return RH._order_items(account, RH.SOURCES["ronghui:orders"])[0]


@pytest.mark.parametrize(("platform", "row", "expected"), [
    ("ronghui", {**_RH, "ORDER_TYPE": "风火递"}, "money"),
    ("ronghui", {**_RH, "COD_AMOUNT": "800.00"}, "money"),
    ("ronghui", {**_RH, "REMARK": "要求重新核价"}, "money"),
    ("ronghui", {**_RH, "ORDER_TYPE": ""}, "unknown"),
    ("ronghui", {**_RH, "STATUS": 1}, "unknown"),
    ("yunda", {**_YD, "Ext_Field4": "镇上自提"}, "money"),
    ("yunda", {**_YD, "Special_Area_Code": "A"}, "money"),
    ("yunda", {**_YD, "Create_Time": "未知"}, "unknown"),
    ("yunda", {**_YD, "Order_Id": ""}, "unknown"),
])
def test_charge_and_incomplete_rows_do_not_produce_a_preview(platform, row, expected):
    assert evidence(platform, row) == {"state": expected}


@pytest.mark.parametrize("platform", ["ronghui", "yunda"])
@pytest.mark.parametrize("case", ["verified", "lost", "charged", "changed", "wrong_account", "unverified",
                                  "tomorrow", "other_review", "revoked", "already_claimed", "changed_site"])
def test_one_native_pickup(monkeypatch, platform, case):
    env = _install(monkeypatch)
    monkeypatch.setattr(sources, "monotonic", lambda times=iter(range(1, 300)): next(times))
    native = dict(_RH if platform == "ronghui" else _YD)
    account = _ACCOUNT if platform == "ronghui" else yd.YUNDA_ACCOUNT_ID
    if case == "charged":
        native["amount"] = "400.00"
    if case == "tomorrow":
        native["CREATE_DATE" if platform == "ronghui" else "Create_Time"] = "2026-12-26 10:00:00"
    env.rows = [_monitor(monkeypatch, platform, native)]
    monkeypatch.setattr(service, "_accounts", lambda *_: ["other" if case == "wrong_account" else account])
    descriptor = {"account_id": account, "system": "yunda", "session_profile": "yunda"}
    monkeypatch.setattr(pickup, "get_account_manager", lambda: SimpleNamespace(
        require_active_binding_descriptor=lambda _: descriptor))
    monkeypatch.setattr(ack, "_scope", lambda _: (_SITE, "test", "演练"))
    if case == "already_claimed":
        monkeypatch.setattr(ack.Claim, "reserve", Mock(side_effect=ValueError("already reserved")))
    posted = []
    after = dict(native)
    if case == "changed":
        after["REMARK"] = "新增普通备注，必须重新核对"
    if case == "changed_site":
        after["PREPARE_SITE" if platform == "ronghui" else "Replace_Site_Name"] = "其他站"
    checked = {**after, "STATUS": 1} if platform == "ronghui" else {**after, "Replace_Status_Code": "1"}
    if case == "unverified":
        checked["ORDER_TYPE" if platform == "ronghui" else "Order_Id"] = "不同来源"

    def change_access(*args):
        if case == "revoked":
            env.app.state.access = replace(_USER, active=False)
        return object()

    def save(_, __, tables, ___):
        assert tables[0][0] == "TAB_UNITE_ORDERS_UPT"
        assert tables[0][1][0]["TX_LOGISTIC_ID"] == _RH["TX_LOGISTIC_ID"]
        assert set(tables[0][1][0]) == {"TX_LOGISTIC_ID", "STATUS", "MODIFIER", "MODIFY_DATE", "MODIFY_SITE"}
        posted.append("ronghui")
        if case == "lost":
            raise TimeoutError
        return {}

    def post(_, url, data):
        assert url.endswith("/accept.html") and data == {"Replace_Id[]": [_YD["Replace_Id"]]}
        posted.append("yunda")
        if case == "lost":
            raise TimeoutError
        return {"status": "1"}

    monkeypatch.setattr(ORIGINAL.base, "_build_session", change_access)
    monkeypatch.setattr(ORIGINAL, "_user_info", lambda _: dict(loginSiteName=_SITE, loginEmpName="合成员工"))
    monkeypatch.setattr(ORIGINAL.base, "_resolve_ronghui_page_context", lambda *_: {})
    monkeypatch.setattr(ORIGINAL, "_save", save)
    monkeypatch.setattr(ORIGINAL, "_inms", post)
    monkeypatch.setattr(ORIGINAL, "order_rows", lambda *_: [checked if posted else after])
    monkeypatch.setattr(ORIGINAL, "_transfer_rows", lambda _, status: [checked] if status == "1" else [] if posted else [after])

    async def run():
        async with _session(env.app, env.key) as session:
            client = sources.Client(session)
            await client.load()
            category = pickup.CATEGORIES[platform]
            day = _ARG["day"]
            source = await sources.read_scope(client, platform, day, category, board.DAY)
            if case == "tomorrow":
                assert source["status"] == "no_data" and source["source_total"] == 1
                assert source["items"] == [] and not posted
                return
            assert source["status"] == "read" and "不能回显" not in str(source) and "test_0" not in str(source)
            row = source["items"][0]
            if case in {"charged", "wrong_account"}:
                assert not row["ready"] and "ticket_ref" not in row and not posted
                assert row["next"] == ("human_funds" if case == "charged" else "human_exception")
                return
            assert row["next"] == "accept_pickup" and row["ready"]
            target = {"platform": platform, "ticket_ref": row["ticket_ref"]}
            if case == "other_review":
                row["review_ref"] = "f" * 64
            params = {**target, "review_ref": row["review_ref"], "day": day, "page": 1}
            for patch in ({"amount": 0}, {"external_id": "injected"}, {"account_id": "other"}, {"notify": True}):
                assert (await session.call_tool(pickup.ACCEPT, {**params, **patch})).isError
            reply = await daily._service_action(client, day, row, platform=platform, pickup=True)
            if case == "revoked":
                assert not posted
                return
            expected = "verified" if case == "verified" else "unknown" if case in {"unverified", "lost"} else "blocked"
            assert reply["status"] == expected and reply["acceptance_verified"] is (case == "verified")
            again = await client.request(pickup.ACCEPT, params, write=True)
            assert again["status"] == expected
            status = await client.request(pickup.STATUS, target)
            assert status["status"] == ("not_requested" if case == "other_review" else expected)
            assert posted == ([platform] if expected in {"verified", "unknown"} else [])
            assert "不能回显" not in str(env.journal.by_id)

    asyncio.run(run())
