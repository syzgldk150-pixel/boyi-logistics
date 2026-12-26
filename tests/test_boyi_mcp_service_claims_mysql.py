"""A scheduled package and a private client may read the same row before either has written."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest

from agent import automatic_service_claims as claims
from agent.driver_worker import transaction
from agent.tms_runtime.scripts import original_page_processing as page
from tests.direct_invocation_fixture import direct_repository  # noqa: F401


def _request(identifier):
    return {"platform": "yunda", "account_id": "fixture-one", "kind": "transfer", "operation": "accept",
            "action": "process", "item": {"external_id": identifier}, "payload": {"automatic": False}}


def _state(factory, request):
    target = claims.reference("yunda", "pickup", request["item"]["external_id"])
    with transaction(factory) as cur:
        cur.execute("SELECT * FROM automatic_service_claims WHERE target_hash=%s", (target,))
        return cur.fetchone()


@pytest.mark.parametrize("lost", [False, True])
def test_concurrent_automatic_pickup_submits_once(direct_repository, monkeypatch, lost):  # noqa: F811
    factory = direct_repository._connection_factory
    identifier = uuid4().hex
    source = {"Replace_Id": identifier, "Order_Id": "order-1", "Order_Source": "690", "Ext_Field4": "",
              "Special_Area_Code": "", "Replace_Status_Code": "0", "Info_Fee": "0.00"}
    request = _request(identifier)
    monkeypatch.setattr(page.base, "_build_session", lambda *args: SimpleNamespace(sent=False))
    sent = []

    def read(session, state):
        if state == "0":
            return [] if session.sent else [source]
        assert state == "1" and session.sent
        return [{**source, "Replace_Status_Code": "1"}]

    def post(session, url, data):
        assert _state(factory, request)["outcome"] == "STARTED"
        sent.append(data["Replace_Id[]"])
        session.sent = True
        if lost:
            raise TimeoutError("response lost")
        return {"status": "1"}

    monkeypatch.setattr(page, "_transfer_rows", read)
    monkeypatch.setattr(page, "_inms", post)
    barrier = Barrier(2)

    def attempt(origin):
        return claims.submit(factory, {**request, "account_id": "fixture-" + origin}, origin=origin,
                             guard=lambda row: barrier.wait(timeout=5))

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, ("plugin", "mcp")))
    codes = sorted([r.get("error_code", "VERIFIED") for r in outcomes])
    assert codes == ["REPLY_RULE_REJECTED", "WRITE_OUTCOME_UNKNOWN" if lost else "VERIFIED"]
    row = _state(factory, request)
    assert row["outcome"] == ("STARTED" if lost else "VERIFIED")
    assert identifier not in str(row) and "fixture" not in str(row)
    # Stale replicas still show pending to a new session. Never reinterpret that as permission.
    for origin in ("plugin", "mcp"):
        assert claims.submit(factory, request, origin=origin)["error_code"] == "REPLY_RULE_REJECTED"
    assert sent == [[identifier]]


def test_financial_or_no_database_no_write_and_no_claim(direct_repository, monkeypatch):  # noqa: F811
    factory = direct_repository._connection_factory
    req = _request(uuid4().hex)
    source = {"Replace_Id": req["item"]["external_id"], "Order_Source": "690", "Order_Id": "X1",
              "Replace_Status_Code": "0", "Special_Area_Code": "", "Ext_Field4": "", "Info_Fee": "2"}
    monkeypatch.setattr(page.base, "_build_session", lambda *args: object())
    monkeypatch.setattr(page, "_transfer_rows", lambda *_: [source])
    monkeypatch.setattr(page, "_inms", lambda *_a, **_k: pytest.fail("no carrier submit allowed"))
    assert claims.submit(factory, req, origin="plugin")["error_code"] == "REPLY_RULE_REJECTED"
    source["Info_Fee"] = "0"
    assert claims.submit(None, req, origin="mcp").get("ok") is False
    assert _state(factory, req) is None


def test_neutral_response_shares_the_same_claim_as_a_scheduled_zip(direct_repository, monkeypatch):  # noqa: F811
    factory = direct_repository._connection_factory
    task = uuid4().hex
    claim = claims.Claim(factory, "ronghui", "response", task, "fixture", "mcp")
    claim.reserve()
    claim.verify()
    req = {"platform": "ronghui", "account_id": "other", "kind": "work_order", "operation": "respond",
           "action": "process", "item": {"external_id": task}, "payload": {"HANDLE_CONTENT": "收到，将核实"}}

    def respond(session, operation, item, payload, *, before_save):
        assert operation == "respond" and payload["automatic"] is True
        before_save({"WORK_ORDER_CODE": task}, {}, "", 0)
        pytest.fail("duplicate carrier submit")

    monkeypatch.setattr(page.base, "_build_session", lambda *args: object())
    monkeypatch.setattr(page, "_work_order_process", respond)
    assert claims.submit(factory, req, origin="plugin")["error_code"] == "REPLY_RULE_REJECTED"
    # Same identifier in a different platform or a different native operation does not collide.
    claims.Claim(factory, "yunda", "response", task, "fixture", "plugin").reserve()
    claims.Claim(factory, "ronghui", "pickup", task, "fixture", "mcp").reserve()
