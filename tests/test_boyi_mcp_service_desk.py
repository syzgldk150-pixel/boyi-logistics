"""No network. Exercise the actual original-page validation, table builder and two independent readbacks."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime
import json
import secrets
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent.boyi_mcp import after_sales as service, service_ack as ack, service_desk as board
from agent.boyi_mcp.http import parse_grants
from tests.test_boyi_mcp_batch import _session
from tests.test_boyi_mcp_delivery_desk import _PLANNING
from tests.test_boyi_mcp_plugin_bridge import bound_entry
from tests.test_boyi_mcp_order_watch_mysql import AUTH, BILL
from tests.test_boyi_mcp_printing import Journal, _direct
from tests.test_boyi_mcp_server import _app, _grant
from tests.test_boyi_mcp_shipping import REVIEW

RH = ack.monitoring_ronghui
ORIGINAL = ack.original
_NOW = datetime(2026, 12, 25, 12, 0)
_ARG = {"platform": "ronghui", "day": "2026-12-25", "category": "work_response", "page": 1}
_SITE = "演练站"
_ACCOUNT = "synthetic-station"
_USER = replace(AUTH, super_admin=True)
_ALL = board.NAMES | {service.WORK, service.EXCEPTIONS, service.CASES}
_ROW = {"WORK_ORDER_CODE": "WX000001", "WORK_TYPE": "咨询单", "WORK_NAME": "催派", "BILL_CODE": BILL,
        "WORK_STATE": "待责任方响应", "WORK_CONTENT": "请尽快派送", "REGISTER_DATE": "2026-12-25 10:00:00",
        "RESPONSIBLE_PARTY": _SITE, "FIRST_RESPONSE_END_DATE": "2026-12-25 18:00:00"}


def _item(**patch):
    account = RH.Account("test", "synthetic", object(), account_id=_ACCOUNT, site=_SITE, employee="员工甲")
    return RH._work_order_item(account, {**_ROW, **patch}, ([], 0), "2", "提醒")


def _binding(key):
    return {**_grant(key), "platforms": ["ronghui", "yunda"], "tools": sorted(_ALL), "projects": [_PLANNING]}


@pytest.fixture(autouse=True)
def clocks(monkeypatch):
    # Both sides of the MCP session must observe the date of the synthetic work items.
    monkeypatch.setattr("scripts.boyi_mcp_daily._today", lambda: _NOW.date())
    monkeypatch.setattr(ack, "_now", lambda: _NOW)
    monkeypatch.setattr(service.monitoring_window, "today", lambda: _NOW.date())
    monkeypatch.setattr(ack, "get_account_manager", Mock(side_effect=AssertionError("business adapter must be isolated")))
    monkeypatch.setattr(service.monitoring, "build_complaint_cases", Mock(side_effect=AssertionError("unmocked case")))
    monkeypatch.setattr(service.monitoring, "build_monitoring_items", Mock(side_effect=AssertionError("unmocked inbox")))
    monkeypatch.setattr(service, "_accounts", lambda db, platform: [_ACCOUNT])


@pytest.mark.parametrize("patch", [
    {"WORK_TYPE": "通知类-无需响应完结"},
    {"WORK_TYPE": "投诉"}, {"WORK_NAME": "延误投诉"}, {"WORK_CONTENT": "请尽快派送，超时罚款50元"},
    {"WORK_CONTENT": "请处理"}, {"WORK_CONTENT": "请尽快派送\n另一条"}, {"WORK_CONTENT": "请立即开单"},
    {"REGISTER_DATE": "2026-12-24 10:00:00"}, {"FIRST_RESPONSE_END_DATE": "2026-12-25 11:59:59"},
    {"BILL_CODE": "?"}, {"WORK_ORDER_CODE": "invalid id"}, {"WORK_TYPE": "理赔"}, {"BILL_CODE": BILL + "0001"},
])
def test_only_a_very_narrow_neutral_query_can_be_acknowledged(patch):
    assert ack.eligible(_item(**patch), [_ACCOUNT]) is None
    task = ack.eligible(_item(), [_ACCOUNT])
    assert task and task.number == BILL and task.code == "WX000001"


@pytest.mark.parametrize("patch", [
    {"platforms": ["yunda"]}, {"projects": []}, *({"tools": sorted(_ALL - {missing})}
                                                 for missing in (board.DAY, ack.STATUS, service.CASES, service.WORK)),
])
def test_closed_scope(patch):
    with pytest.raises(ValueError):
        parse_grants(json.dumps([{**_binding(secrets.token_urlsafe(32)), **patch}]))


def _install(monkeypatch):
    # The private service reservation is exercised here. Native claim concurrency uses isolated MySQL.
    monkeypatch.setattr(ack.Claim, "reserve", lambda claim: setattr(claim, "started", True))
    monkeypatch.setattr(ack.Claim, "verify", lambda claim: None)
    key = secrets.token_urlsafe(32)
    journal = Journal()
    policy = SimpleNamespace()
    policy.identity_access = SimpleNamespace(account=lambda account: app.state.access)
    entry = bound_entry(_PLANNING, generation=1)
    policy._plugin_catalog = SimpleNamespace(require=Mock(return_value=entry), get=lambda _: entry)
    app = _app(key, binding=_binding(key), plugin_policy=policy, connection_factory=Mock(), invocations=_direct(journal))
    app.state.access = _USER
    setup = SimpleNamespace(app=app, key=key, journal=journal, rows=[_item()], entry=entry, unsafe=False)
    def inbox(*, system, category_id, page, force):
        assert force is True and page == 1
        return dict(ok=True, status="ok", system=system, category_id=category_id, items=setup.rows,
                    total=len(setup.rows), stale=False, refreshing=False, page=1, page_size=20, has_more=False)
    async def suggestions(gate, rows):
        if not rows:
            return []
        assert all(set(x) == {"platform", "kind", "category", "ready", "risk"} for x in rows)
        return ["acknowledge" if setup.unsafe else choice["next"] for choice in REVIEW(rows)["decisions"]]
    monkeypatch.setattr(board.desk, "decisions", suggestions)
    monkeypatch.setattr(service.monitoring, "build_monitoring_items", inbox)
    return setup


def test_two_platform_inbox_keeps_funds_and_ambiguous_items_human(monkeypatch):
    env = _install(monkeypatch)
    env.unsafe = True
    async def run():
        async with _session(env.app, env.key) as client:
            for source, category in (("ronghui", "work_response"), ("yunda", "work_orders")):
                env.rows = [_item(WORK_CONTENT="请尽快派送，涉及退费99元及赔偿", WORK_ORDER_CODE="A8"),
                            _item(WORK_CONTENT="去查不可回显", WORK_ORDER_CODE="B9"), _item()]
                reply = await client.call_tool(board.DAY, {**_ARG, "platform": source, "category": category})
                assert not reply.isError, reply
                result = reply.structuredContent
                assert result["source_total"] == result["returned"] == 3 and result["complete"]
                assert [x["next"] for x in result["items"]] == [
                    "human_funds", "human_exception", "acknowledge" if source == "ronghui" else "human_exception"]
                for text in (BILL, "去查", "99元", "员工甲", _ACCOUNT, "WX000001"):
                    assert text not in reply.content[0].text
                assert all("ticket_ref" not in item for item in result["items"][:2])
            env.rows = [{**_item(), "partial": True}]
            assert (await client.call_tool(board.DAY, _ARG)).isError
            env.rows = [_item(), _item()]
            assert (await client.call_tool(board.DAY, _ARG)).isError
            env.rows = []
            result = await client.call_tool(board.DAY, _ARG)
            assert not result.isError and result.structuredContent["source_total"] == 0
    asyncio.run(run())


@pytest.mark.parametrize("case", ["ok", "response_lost", "state_missing", "guid_missing", "already_handled",
                                  "changed_site", "new_content", "funds", "deadline", "expired_permission",
                                  "account_changed", "not_bound", "gone", "approval_lost", "plugin_changed"])
def test_exact_native_ack_and_replay(monkeypatch, case):
    env = _install(monkeypatch)
    rows = []
    session = Mock()
    account = RH.Account("test", "演练", session, account_id=_ACCOUNT, site=_SITE, site_code="SD", employee_code="D")
    info = dict(loginSiteName=_SITE, loginSiteCode="SD", loginEmpCode="D", loginEmpName="员工甲")
    monkeypatch.setattr(RH, "_open_account", lambda *_: account)
    monkeypatch.setattr(RH, "_work_items", lambda *_: [] if case == "gone" else env.rows)
    monkeypatch.setattr(ack, "_scope", lambda _: (_SITE if case != "account_changed" else "其他站", "test", "演练"))
    monkeypatch.setattr(ORIGINAL, "_user_info", lambda *_: info)
    monkeypatch.setattr(ORIGINAL.base, "_resolve_ronghui_page_context", lambda *_: {})
    monkeypatch.setattr(ORIGINAL, "_subpage_context", lambda *_: {})
    monkeypatch.setattr(ORIGINAL, "_server_now", lambda *_: (
        "2026-12-25 19:00:00" if case == "deadline" else "2026-12-25 12:00:00"))

    def find(_, parent, operation, params):
        if operation == "FIND_TAB_WORK_ORDER":
            record = dict(_ROW)
            # Native list rows include the unused compensation, deduction and appeal columns.
            record.update(WORK_VERDICT_STATE="待裁定", VERDICT_STATUS=0, APPEAL_STATUS=None, APPEAL_CLAIM_AMOUNT=None)
            for group in ("APPEAL", "VERDICT"):
                record[group + "_COMP_AMOUNT"] = None
                for field in ("SITE", "SITE_CODE", "AMOUNT"):
                    record.update({f"{group}_DEDUCT_{field}{n}": None for n in (1, 2, 3)})
            if case == "new_content":
                record["WORK_CONTENT"] = "请尽快派送并赔付运费"
            if case == "changed_site":
                record["RESPONSIBLE_PARTY"] = "其他站"
            if case == "funds":
                record["VERDICT_DEDUCT_AMOUNT1"] = "10.20"
            if rows and case != "state_missing":
                record["WORK_STATE"] = "待责任方处理"
            return [record]
        assert operation == "FIND_TAB_WORK_ORDER_DETAILS"
        if "HANDLE_STATE" in params:
            if case == "expired_permission":
                env.app.state.access = replace(_USER, active=False)
            if case == "approval_lost":
                env.app.state.access = replace(_USER, super_admin=False)
            if case == "plugin_changed":
                env.entry.package_sha256 = "f" * 64
            return [{}] if case == "already_handled" else []
        return rows if case != "guid_missing" else []

    def save(session, dialog, tables, label):
        assert not rows
        detail = tables[0][1][0]
        assert detail["HANDLE_CONTENT"] == ack._REPLY and not tables[2][1]
        assert tables[1][1] == [{"WORK_STATE": 3, "RESPONSE_DATE": "2026-12-25 12:00:00",
                                 "WORK_ORDER_CODE": _ROW["WORK_ORDER_CODE"]}]
        rows.append(detail)
        if case == "response_lost":
            raise TimeoutError("never echo")
        return {}
    monkeypatch.setattr(ORIGINAL, "_find", find)
    monkeypatch.setattr(ORIGINAL, "_save", save)

    async def run():
        async with _session(env.app, env.key) as client:
            result = (await client.call_tool(board.DAY, _ARG)).structuredContent["items"][0]
            target = dict(platform="ronghui", day=_ARG["day"], page=1,
                          ticket_ref=result["ticket_ref"], review_ref=result["review_ref"])
            assert not (await client.call_tool(ack.STATUS, {"platform": "ronghui",
                                                           "ticket_ref": result["ticket_ref"]})).isError
            for extra in ({"message": "任意回复"}, {"amount": "0"}, {"account": "a"}, {"platform": "yunda"}):
                assert (await client.call_tool(ack.ACK, {**target, **extra})).isError
            if case == "not_bound":
                target["review_ref"] = "b" * 64
            if case == "ok":
                from scripts import boyi_mcp_day_sources as sources, boyi_mcp_daily as daily
                bridge = sources.Client(client)
                await bridge.load()
                observed = await sources.read_scope(bridge, "ronghui", target["day"], "work_response", board.DAY)
                assert observed["status"] == "read" and observed["selected"] == 1
                receipt = await daily._service_action(bridge, target["day"], observed["items"][0],
                                                      platform="ronghui", pickup=False)
                assert receipt["status"] == "verified" and receipt["response_verified"]
                from scripts import boyi_mcp_outcomes as outcomes

                recovered = await outcomes.check(bridge, kind="service", platform="ronghui", ticket_ref=target["ticket_ref"])
                assert recovered["lookup_only"] and recovered["response_verified"] and not recovered["retry_allowed"]
            done = await client.call_tool(ack.ACK, target)
            assert not done.isError, done
            status = done.structuredContent
            unknown = case in ("response_lost", "guid_missing", "state_missing")
            assert status["status"] == ("verified" if case == "ok" else "unknown" if unknown else "blocked")
            assert not status["retry_allowed"] and status["response_verified"] is (case == "ok")
            if case == "plugin_changed":
                available = {x.name for x in (await client.list_tools()).tools}
                assert ack.ACK not in available and board.DAY not in available and ack.STATUS in available
                assert (await client.call_tool(ack.ACK, target)).isError
                receipt = await client.call_tool(ack.STATUS, {"platform": "ronghui", "ticket_ref": target["ticket_ref"]})
                assert receipt.structuredContent["status"] == status["status"]
            elif case not in {"expired_permission", "approval_lost"}:
                again = await client.call_tool(ack.ACK, target)
                assert again.structuredContent["status"] == status["status"]
            assert len(rows) == int(case == "ok" or unknown)
            assert "never echo" not in done.content[0].text
    asyncio.run(run())
    if case != "not_bound":
        assert len(env.journal.by_id) == 1
        dump = json.dumps(env.journal.by_id, ensure_ascii=False, default=str)
        assert all(str(v) not in dump for v in (BILL, "员工甲", "请尽快派送", _ROW["WORK_ORDER_CODE"]))
