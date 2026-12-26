"""Only synthetic proofs. The project driver fixture requires a disposable local socket."""
import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4, uuid5, NAMESPACE_URL

import pytest

from agent import driver_worker
from agent.boyi_mcp import ToolProblem, delivery
from shared.identity_permissions import IdentityAccess
from tests.test_driver_dispatch import NO, _claimed_with_receipt, _paper, db  # noqa: F401

USER = IdentityAccess(active=True, person_id=str(uuid4()), agent={"business.query": "direct"},
                      console={"driver.delivery": "operate"})
PRINCIPAL = {"actor_id": "17", "actor_type": "mcp", "authenticated_by": "mcp_client"}
ORDER = {"platform": "ronghui", "waybill_no": NO}
PROCESS = delivery.PROCESS
INSPECT = delivery.INSPECT


def call(name, *, factory=None, service=None, access=USER, principal=PRINCIPAL, **arguments):
    return asyncio.run(delivery.execute(name, {**ORDER, **arguments}, access=access, principal=principal,
                                        connection_factory=factory, invocations=service))


def test_requires_matching_real_permissions_and_authenticated_actor():
    assert delivery.allowed(USER, PROCESS)
    viewer = replace(USER, console={"driver.delivery": "view"})
    assert delivery.allowed(viewer, INSPECT) and not delivery.allowed(viewer, PROCESS)
    for user in (None, replace(USER, active=False), replace(USER, person_id=None), replace(USER, console={}),
                 replace(USER, agent={})):
        assert not delivery.allowed(user, PROCESS) and not delivery.allowed(user, INSPECT)
    assert not delivery.allowed(USER, "sign")
    with pytest.raises(ToolProblem):
        call(INSPECT, principal={**PRINCIPAL, "actor_type": "console"})
    with pytest.raises(ToolProblem):
        call(PROCESS, proof_ref="c" * 64, access=viewer)


@pytest.mark.parametrize("extra", [
    {"platform": "best"}, {"platform": "yunda"}, {"waybill_no": NO + "0001"}, {"waybill_no": "H00001"},
    {"waybill_no": NO + "\n"}, {"account": "someone"}, {"delivered": True}, {"cod": 0},
    {"proof_ref": "invalid"}, {"sign_image": "external"}, {"confirmed": True},
])
def test_rejects_cross_scope_and_client_assertions(extra):
    factory = Mock()
    with pytest.raises(ToolProblem):
        call(PROCESS, factory=factory, service=object(), **{"proof_ref": "f" * 64, **extra})
    factory.assert_not_called()


def evidence():
    return dict(id="a" * 32, tracking_number=NO, driver_id=1, revision=2, sign_digest="b"*64,
                receipt_digest="c"*64, state="ready", sign_verified=False, receipt_verified=False, has_receipt=True)


def test_reference_bound_to_task_revision_originals_and_owner(monkeypatch):
    proof = evidence()
    monkeypatch.setattr(delivery, "_read", lambda db, no: proof)
    result = call(INSPECT)
    ref = result["proof_ref"]
    assert result["proof_state"] == "ready"
    assert not ({"driver_id", "id", "sign_digest", "receipt_digest"} & result.keys())
    for field in ("id", "tracking_number", "driver_id", "revision", "sign_digest", "receipt_digest"):
        assert delivery._reference({**proof, field: "changed"}) != ref
    for state in ("pilot", "review", "checked", "unknown", "sending", "signed", "verify"):
        proof["state"] = state
        assert "proof_ref" not in call(INSPECT)


@pytest.mark.parametrize("failed", ["mismatch", "unsigned", "receipt_missing", "lost", "timeout", "none"])
def test_no_unverified_success_or_blind_retry(monkeypatch, failed):
    proof = evidence()
    monkeypatch.setattr(delivery, "_claim", lambda *args: dict(proof, receipt_image=b"fixture"))
    outcome = dict(state="signed", verified=True, signed=True, received=True)
    mock = AsyncMock(return_value=outcome)
    monkeypatch.setattr(driver_worker, "execute_reserved", mock)
    saved = dict(proof, state="signed", sign_verified=True, receipt_verified=True)
    if failed == "mismatch":
        saved["revision"] += 1
    if failed == "unsigned":
        saved["sign_verified"] = False
    if failed == "receipt_missing":
        outcome["received"] = False
    if failed == "timeout":
        mock.side_effect = TimeoutError()
    if failed == "lost":
        saved = None
    monkeypatch.setattr(delivery, "_read", lambda *args: saved)
    result = call(PROCESS, service=object(), proof_ref=delivery._reference(proof))
    if failed == "none":
        assert result["executed"] is True and result["status"] == "verified"
    else:
        assert result["status"] == "unknown" and result["executed"] is None and not result["retry_allowed"]
    mock.assert_awaited_once()


@pytest.mark.parametrize("field,value", [
    ("pay", None), ("pay", "0.001"), ("cod", None), ("cod", "10"), ("cod", "invalid"),
    ("detailError", True), ("handover", "unknown"), ("proofState", "review"),
])
def test_does_not_transition_on_unclear_or_cash_related_task(monkeypatch, field, value):
    from contextlib import nullcontext
    from shared.driver_dispatch import DriverError

    proof = dict(evidence(), sign_image=b"fixture", signed_at=None, receipt_at=None, reason="")
    cursor = Mock()
    cursor.fetchone.return_value = proof
    row = dict(pay="0", cod="0.00", detailError=False, handover="", proofState="ready")
    row[field] = value
    monkeypatch.setattr(driver_worker, "check_job", Mock(return_value=row))
    with pytest.raises(DriverError):
        delivery._claim(lambda: nullcontext(cursor), NO, delivery._reference(proof), "mcp:17")
    cursor.execute.assert_called_once()


@pytest.mark.parametrize("mode", ["delivered", "lost", "disable", "money"])
def test_targeted_proof_mysql(db, monkeypatch, mode):  # noqa: F811
    driver = _claimed_with_receipt(db)
    pid = uuid4().hex
    assert driver("proof", id=pid, no=NO, version=2, sign=_paper(NO), receipt=_paper("HR000077"),
                  handover="本人入户")["state"] == "ready"
    with driver_worker.transaction(db) as cur:
        # A different ready task at the queue head must never get processed.
        cur.execute("""INSERT INTO driver_proofs(id,tracking_number,driver_id,revision,sign_image,sign_digest,
            verified_code,state,created_at) VALUES(%s,'R00000002345',1,2,'other',%s,1,'ready',NOW()-INTERVAL 1 DAY)""",
                    (uuid4().hex, "d"*64))
        if mode == "disable":
            cur.execute("UPDATE driver_settings SET automatic=0")
        if mode == "money":
            cur.execute("UPDATE driver_tasks SET details=%s WHERE tracking_number=%s",
                        (json.dumps(dict(receipt=True, receiptCode="HR000077", pay="0", collect="1")), NO))
    reference = call(INSPECT, factory=db)["proof_ref"]
    attempts = []

    def submit(job, *, strict_release):
        assert strict_release is True
        assert job["tracking_number"] == NO and job["id"] == pid
        driver_worker.tms.validate_photos(job, {"receiptCode": "HR000077"})
        attempts.append(job["id"])
        if mode == "lost":
            raise TimeoutError()
        return dict(state="signed", signed=True, received=True, verified=True)

    async def invoke(**params):
        assert params["operation"] == "driver-sign"
        assert params["request_id"] == str(uuid5(NAMESPACE_URL, "driver/sign/" + pid))
        return {"result": await params["handler"]()}

    monkeypatch.setattr(driver_worker.tms, "submit", submit)
    journal = SimpleNamespace(call_business=invoke)
    assert call(PROCESS, factory=db, service=journal, proof_ref="e"*64)["status"] == "blocked"
    if mode == "delivered":
        with driver_worker.transaction(db) as cur:
            cur.execute("SELECT id FROM driver_proofs WHERE id=%s FOR UPDATE", (pid,))
            assert cur.fetchone()["id"] == pid
            assert call(PROCESS, factory=db, service=journal, proof_ref=reference)["status"] == "blocked"
            assert not attempts
    reply = call(PROCESS, factory=db, service=journal, proof_ref=reference)
    if mode in ("disable", "money"):
        assert reply["status"] == "blocked" and not attempts
        return
    assert reply["status"] == ("verified" if mode == "delivered" else "unknown")
    assert call(PROCESS, factory=db, service=journal, proof_ref=reference)["status"] == "blocked"
    assert attempts == [pid]
    with driver_worker.transaction(db) as cur:
        cur.execute("SELECT state FROM driver_proofs WHERE id<>%s", (pid,))
        assert cur.fetchone()["state"] == "ready"
        cur.execute("SELECT actor FROM driver_events WHERE action='mcp_sign_request'")
        assert list(cur.fetchall()) == [{"actor": "mcp:17"}]


@pytest.mark.parametrize("source, expected", [
    ({}, None), ({"WAITNOTIFY_SEND_TEXT": "是"}, None), ({"WAITNOTIFY_SEND_TEXT": "否"}, None),
    ({"WAITNOTIFY_SEND_TEXT": "是", "WAITNOTIFY_SEND_STATUS_TEXT": "未放货"}, True),
    ({"WAITNOTIFY_SEND_TEXT": "是", "WAITNOTIFY_SEND_STATUS_TEXT": "待核实"}, None),
    ({"WAITNOTIFY_SEND_TEXT": "否", "WAITNOTIFY_SEND_STATUS_TEXT": "待核实"}, None),
    ({"WAITNOTIFY_SEND_TEXT": "否", "WAITNOTIFY_SEND_STATUS_TEXT": None}, False),
])
def test_mcp_requires_positive_release_evidence_without_changing_driver_hold(source, expected):
    assert driver_worker.tms._delivery_hold(source, strict_release=True) is expected
    assert driver_worker.tms._delivery_hold(source, strict_release=False) is (expected is True)


@pytest.mark.parametrize("details, accepted", [
    ({"hold": None}, False), ({"hold": True}, False), ({"hold": 0}, False),
    ({"quantity": True}, False), ({"quantity": 1.5}, False), ({"quantity": "1.5"}, False),
    ({"quantity": None}, False), ({"quantity": "1"}, True), ({"quantity": 1}, True),
    ({"abnormal_sign": {"reason": "破损"}}, False),
])
def test_mcp_sign_rechecks_live_release_and_quantity(monkeypatch, details, accepted):
    from shared.driver_dispatch import DriverError

    tms = driver_worker.tms
    session = object()
    facts = dict(signed=False, hold=False, receipt=False, pay="0", collect=0, quantity=1)
    facts.update(details)
    monkeypatch.setattr(tms, "session", lambda: (session, None))
    monkeypatch.setattr(tms, "query", Mock(return_value=facts))
    verify = Mock(side_effect=DriverError("下一步核验照片"))
    monkeypatch.setattr(tms, "validate_photos", verify)
    with pytest.raises(DriverError, match="下一步核验照片" if accepted else "签收条件变化"):
        tms.submit(dict(tracking_number=NO, receipt_image=None, total=1), strict_release=True)
    tms.query.assert_called_once_with(session, NO, strict_release=True)
    assert verify.call_count == int(accepted)
