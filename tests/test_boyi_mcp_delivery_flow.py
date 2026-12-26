"""A single real proof reservation and archive with a disposable DB and simulated upstreams."""
import asyncio
import json
import secrets
from dataclasses import replace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from agent import driver_worker
from agent.boyi_mcp import delivery, delivery_flow as flow, fulfillment_archive
from agent.boyi_mcp.http import parse_grants
from agent.tms_runtime import driver_delivery as office
from tests.test_boyi_mcp_batch import _session
from tests.test_boyi_mcp_fulfillment_archive import OPERATOR, _Store
from tests.test_boyi_mcp_printing import Journal, _direct
from tests.test_boyi_mcp_server import PERSON, _grant, _station_app
from tests.test_driver_dispatch import NO, _claimed_with_receipt, _paper, db  # noqa: F401

_GRANTS = flow.REQUIRES | {flow.NAME}
_TARGET = dict(platform="ronghui", waybill_no=NO)


@pytest.mark.parametrize("missing", sorted(flow.REQUIRES))
def test_write_requires_every_delegated_capability(missing):
    raw = dict(_grant(secrets.token_urlsafe(32)), platforms=["ronghui"], tools=list(_GRANTS - {missing}))
    with pytest.raises(ValueError):
        parse_grants(json.dumps([raw]))


def test_never_granted_by_implication():
    async def run():
        key = secrets.token_urlsafe(32)
        for grants, nas, share in [(flow.REQUIRES, True, True), (_GRANTS, False, True), (_GRANTS, True, False)]:
            app = _station_app(key, tools=grants, receipt_archive_store=_Store() if nas else None)
            if share:
                app.state.access = replace(OPERATOR, person_id=PERSON)
            async with _session(app, key) as session:
                assert flow.NAME not in {t.name for t in (await session.list_tools()).tools}
                assert (await session.call_tool(flow.NAME, _TARGET)).isError
    asyncio.run(run())


@pytest.mark.parametrize("case", ["ok", "wrong_version", "money", "delivery_lost", "archive_lost",
                                   "access_lost", "changed_proof", "bad_archive_read"])
def test_signed_and_archived_or_precise_partial_result(db, monkeypatch, case):  # noqa: F811
    driver = _claimed_with_receipt(db)
    pid = uuid4().hex
    assert driver("proof", id=pid, no=NO, version=2, sign=_paper(NO), receipt=_paper("HR000077"),
                  handover="本人入户")["state"] == "ready"
    if case == "money":
        with driver_worker.transaction(db) as cur:
            cur.execute("UPDATE driver_tasks SET details=%s WHERE tracking_number=%s",
                        (json.dumps(dict(receipt=True, receiptCode="HR000077", pay="0", collect="1")), NO))
    store = _Store()
    store.lose_ack = case == "archive_lost"
    journal = _direct(Journal())
    key = secrets.token_urlsafe(32)
    app = _station_app(key, tools=_GRANTS, invocations=journal, connection_factory=db, receipt_archive_store=store)
    app.state.access = replace(OPERATOR, person_id=PERSON)
    attempts = []

    def submit(job, *, strict_release):
        assert strict_release is True
        assert job["tracking_number"] == NO and job["id"] == pid
        office.validate_photos(job, {"receiptCode": "HR000077"})
        attempts.append(pid)
        if case == "delivery_lost":
            raise TimeoutError("不得回显")
        if case == "access_lost":
            app.state.access = replace(app.state.access, console={"driver.delivery": "operate"})
        return dict(state="signed", signed=True, received=True, verified=True)

    monkeypatch.setattr(office, "submit", submit)
    monkeypatch.setattr(office, "session", lambda: ("fixture", "profile"))
    monkeypatch.setattr(office, "query", Mock(return_value={"signed": True, "receipt": True, "receiptCode": "HR000077"}))
    monkeypatch.setattr(office, "_has_picture", Mock(return_value=True))
    if case == "bad_archive_read":
        monkeypatch.setattr(fulfillment_archive, "inspect", AsyncMock(side_effect=TimeoutError("不得回显")))
    if case == "changed_proof":
        original = fulfillment_archive._proof

        def other(database, number):
            return dict(original(database, number), revision=3)
        monkeypatch.setattr(fulfillment_archive, "_proof", other)

    async def run():
        async with _session(app, key) as session:
            tool = next(t for t in (await session.list_tools()).tools if t.name == flow.NAME)
            assert tool.annotations.destructiveHint and not tool.annotations.readOnlyHint
            read = (await session.call_tool(delivery.INSPECT, _TARGET)).structuredContent
            arguments = dict(_TARGET, proof_ref="d" * 64 if case == "wrong_version" else read["proof_ref"])
            for bad in (dict(price=0), dict(confirmed=True), dict(platform="best"), dict(url="untrusted")):
                assert (await session.call_tool(flow.NAME, {**arguments, **bad})).isError
            reply = await session.call_tool(flow.NAME, arguments)
            assert not reply.isError and "不得回显" not in str(reply)
            result = reply.structuredContent
            assert result["retry_allowed"] is False and "proof_ref" not in result
            if case in ("money", "wrong_version"):
                assert result["status"] == "blocked" and result["executed"] is False and not attempts
            elif case == "delivery_lost":
                assert result["status"] == "unknown" and result["archive"] == "not_started"
            elif case == "ok":
                assert result["status"] == "verified" and result["archive"] == "archived"
            else:
                assert result["status"] == "partial" and result["delivery"] == "verified"
                assert result["archive"] == ("unknown" if case == "archive_lost" else "not_started")
            if case != "access_lost":
                assert (await session.call_tool(flow.NAME, arguments)).structuredContent["status"] == "blocked"
            assert len(attempts) == (0 if case in ("money", "wrong_version") else 1)
            assert store.writes == int(case in ("ok", "archive_lost"))

    asyncio.run(run())
