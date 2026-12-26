"""Published duty list -> current driver evidence -> sign -> archive, all external edges simulated."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime
import json
import secrets
from types import SimpleNamespace
from uuid import uuid4

import pytest

from agent import driver_worker
from agent.boyi_mcp import delivery, delivery_desk as board, delivery_flow, fulfillment, plugin_gate
from agent.boyi_mcp.http import parse_grants
from agent.tms_runtime import driver_delivery as office
from tests.test_boyi_mcp_batch import _session
from tests.test_boyi_mcp_fulfillment_archive import _Store
from tests.test_boyi_mcp_order_watch_mysql import AUTH
from tests.test_boyi_mcp_printing import Journal, _direct
from tests.test_boyi_mcp_server import _app, _grant
from tests.test_boyi_mcp_shipping import REVIEW
from tests.test_driver_dispatch import NO, PART, _claimed_with_receipt, _paper, db  # noqa: F401

_ALL = board.NAMES | {delivery_flow.NAME, fulfillment.SCANS, fulfillment.EVIDENCE} | delivery_flow.REQUIRES
_USER = replace(AUTH, console={**AUTH.console, "driver.delivery": "operate", "receipt.share": "operate"})
_PLANNING = {"plugin": plugin_gate.DESK, "instance": "test-desk", "packages": ["d" * 64]}


def binding(key, tools=_ALL):
    return {**_grant(key), "platforms": ["ronghui"], "projects": [_PLANNING], "tools": sorted(tools)}


def projection(row, **patch):
    data = {"kind": "delivery", "platform": "ronghui", "funds": "zero", "complete": True, "released": True,
            "proof": "ready", "receipt": "yes", "original": True, "archive": "not_checked"}
    return REVIEW([{**data, **row, **patch}])["decisions"][0]["next"]


@pytest.mark.parametrize(("changes", "action"), [
    ({"proof": "ready"}, "sign_and_archive"), ({"original": False, "receipt": "no"}, "sign"),
    ({"released": None}, "inspect_delivery"), ({"proof": "no_linked_proof"}, "await_proof"),
    ({"released": False}, "human_exception"), ({"complete": False}, "human_exception"),
    ({"receipt": "unknown"}, "human_exception"), ({"proof": "blocked"}, "human_exception"),
    ({"funds": "due"}, "human_funds"), ({"funds": "unknown"}, "verify_funds"),
    ({"proof": "signed", "archive": "ready"}, "archive"),
    ({"proof": "signed", "archive": "archived"}, "verified"),
    ({"proof": "signed", "archive": "unknown"}, "review_receipt"),
    ({"proof": "signed", "receipt": "no"}, "verified"),
])
def test_planner_decisions(changes, action):
    assert projection(changes) == action


@pytest.mark.parametrize("missing", [board.DAY, board.INSPECT, fulfillment.EVIDENCE, fulfillment.SCANS,
                                     delivery.INSPECT, delivery.PROCESS])
def test_dependencies_must_be_explicit(missing):
    with pytest.raises(ValueError):
        parse_grants(json.dumps([binding(secrets.token_urlsafe(32), _ALL - {missing})]))


@pytest.mark.parametrize("case", ["ok", "changed", "unknown_funds", "cod", "release", "extra_scan", "missing_pic",
                                  "access", "archive_lost", "no_archive", "ledger_incomplete", "forged_decision",
                                  "wrong_count", "lost"])
def test_driver_current_assignment_mysql(db, monkeypatch, case):  # noqa: F811
    driver = _claimed_with_receipt(db)
    pid, key = uuid4().hex, secrets.token_urlsafe(32)
    assert driver("proof", id=pid, no=NO, version=2, sign=_paper(NO), receipt=_paper("HR000077"),
                  handover="本人入户")["state"] == "ready"
    if case in {"cod", "unknown_funds", "forged_decision"}:
        data = dict(receipt=True, receiptCode="HR000077", pay="0")
        if case != "unknown_funds":
            data["collect"] = "0.01"
        with driver_worker.transaction(db) as cur:
            cur.execute("UPDATE driver_tasks SET details=%s WHERE tracking_number=%s", (json.dumps(data), NO))
    if case == "ledger_incomplete":
        with driver_worker.transaction(db) as cur:
            cur.execute("UPDATE daily_sign_ledger SET r13_current=0 WHERE tracking_number=%s", (NO,))
    store = _Store()
    store.lose_ack = case == "archive_lost"
    from tests.test_boyi_mcp_plugin_bridge import bound_entry

    entry = bound_entry(_PLANNING)
    policy = SimpleNamespace(_plugin_catalog=SimpleNamespace(get=lambda _: entry))
    app = _app(key, binding=binding(key, _ALL - {delivery_flow.NAME} if case == "no_archive" else _ALL),
               plugin_policy=policy, connection_factory=db, invocations=_direct(Journal()),
               receipt_archive_store=store)
    app.state.access = _USER
    submissions = []

    def submit(job, *, strict_release):
        assert job["id"] == pid and job["tracking_number"] == NO and strict_release
        assert len(submissions) == 0
        office.validate_photos(job, {"receiptCode": "HR000077"})
        submissions.append(NO)
        if case == "lost":
            raise TimeoutError("not returned")
        return dict(state="signed", signed=True, received=True, verified=True)

    def query(session, number, **kwargs):
        assert session == "mock" and number == NO
        return {"receipt": True, "signed": bool(submissions) or case == "extra_scan",
                "hold": None if case == "release" else False, "quantity": 3 if case == "wrong_count" else 2,
                "receiptCode": "HR000077"}

    async def evaluate(bridge, rows):
        for row in rows:
            assert not {"waybill_no", "driverId", "goods", "recipient", "pay", "cod", "address"} & row.keys()
        return ["sign_and_archive" if case == "forged_decision" else projection(row) for row in rows]

    monkeypatch.setattr(board.desk, "decisions", evaluate)
    monkeypatch.setattr(office, "submit", submit)
    monkeypatch.setattr(office, "session", lambda: ("mock", "profile"))
    monkeypatch.setattr(office, "query", query)
    monkeypatch.setattr(office, "_has_picture", lambda *_: bool(submissions) or case == "missing_pic")

    async def run():
        async with _session(app, key) as session:
            tools = {t.name: t for t in (await session.list_tools()).tools}
            assert board.NAMES <= tools.keys()
            assert tools[board.DAY].annotations.readOnlyHint and tools[board.PROCESS].annotations.destructiveHint
            args = dict(platform="ronghui", day=datetime.now(board.jobs.ZONE).date().isoformat())
            reply = await session.call_tool(board.DAY, args)
            if case == "ledger_incomplete":
                assert reply.isError and not submissions
                return
            assert not reply.isError, reply
            day = reply.structuredContent
            assert day["total"] == day["returned"] == 2 and not day["has_more"]
            row, = [r for r in day["items"] if r["waybill_no"] == NO]
            assert next(r for r in day["items"] if r["waybill_no"] == PART)["assigned"] is False
            assert "示例甲" not in reply.content[0].text and pid not in reply.content[0].text
            target = dict(platform="ronghui", waybill_no=NO, case_ref=row["case_ref"])
            assert (await session.call_tool(board.PROCESS, {**target, "pay": 0})).isError
            assert (await session.call_tool(board.PROCESS, {**target, "case_ref": "9" * 64})).isError
            result = await session.call_tool(board.INSPECT, target)
            assert not result.isError and not submissions and not result.structuredContent["executed"], result
            if case == "changed":
                with driver_worker.transaction(db) as cur:
                    cur.execute("UPDATE driver_settings SET automatic=0")
            if case == "access":
                app.state.access = replace(_USER, agent={**_USER.agent, "plugins.execute": "confirm"})
            attempt = await session.call_tool(board.PROCESS, target)
            if case in ("access", "changed"):
                assert attempt.isError
                return
            assert not attempt.isError, attempt
            outcome = attempt.structuredContent
            expected = {"ok": "verified", "lost": "unknown", "archive_lost": "partial"}.get(case, "blocked")
            assert outcome["status"] == expected, (case, row, outcome)
            assert outcome["retry_allowed"] is False
            if case in {"ok", "archive_lost", "lost"}:
                assert (await session.call_tool(board.PROCESS, target)).isError
                new = (await session.call_tool(board.DAY, args)).structuredContent
                current = next(r for r in new["items"] if r["waybill_no"] == NO)
                again = await session.call_tool(board.PROCESS, {**target, "case_ref": current["case_ref"]})
                assert not again.isError and again.structuredContent["executed"] is False
                assert again.structuredContent["status"] == ("verified" if case == "ok" else "blocked")
    asyncio.run(run())
    assert len(submissions) == int(case in ("ok", "lost", "archive_lost"))
    assert store.writes == int(case in ("ok", "archive_lost"))
