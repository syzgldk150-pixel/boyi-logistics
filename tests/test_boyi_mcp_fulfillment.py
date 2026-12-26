"""Synthetic driver records, a memory Direct journal and a mock station. No external I/O."""
import asyncio
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from agent import driver_worker
from agent.boyi_mcp import ToolProblem, fulfillment as api, fulfillment_print as copies
from agent.tms_runtime import driver_delivery as office, platform_waybill_print as labels
from shared.finance.delivery_bills import SETTLEMENT_ACCOUNT_ID
from tests.test_boyi_mcp_delivery import PRINCIPAL, USER
from tests.test_boyi_mcp_printing import station  # noqa: F401
from tests.test_driver_dispatch import NO, _claimed_with_receipt, _paper, db  # noqa: F401

BILL = {"platform": "ronghui", "waybill_no": NO}


def _call(tool, *, factory=None, journal=None, access=USER, principal=PRINCIPAL, **arguments):
    return asyncio.run(api.execute(tool, {**BILL, **arguments}, connection_factory=factory or object(),
                                   invocations=journal or object(), principal=principal, access=access))


def test_closed_scopes_and_permissions():
    assert api.WRITE_STATUS == {api.PROCESS: api.INSPECT, api.ARCHIVE: api.ARCHIVE_INSPECT}
    assert {t["name"] for t in api.TOOLS} == api.READ | api.WRITE
    assert all(not t["inputSchema"]["additionalProperties"] for t in api.TOOLS)
    viewer = replace(USER, console={"driver.delivery": "view", "receipt.share": "view"})
    operator = replace(USER, console={"driver.delivery": "operate", "receipt.share": "operate"})
    for name in api.READ | api.WRITE:
        assert api.allowed(operator, name)
        assert api.allowed(USER, name) == (name not in api.ARCHIVE_TOOLS)
        assert api.allowed(viewer, name) == (name in api.READ)
        for user in (None, replace(USER, agent={}), replace(USER, person_id=""), replace(USER, active=False)):
            assert not api.allowed(user, name)
        with pytest.raises(ToolProblem):
            _call(name, principal={**PRINCIPAL, "actor_type": "console"})
        for extra in ({"platform": "best"}, {"platform": "yunda"}, {"waybill_no": NO + "0001"},
                      {"waybill_no": NO + "\n"}, {"cod": 0}, {"reprint": False}, {"confirmed": True},
                      {"sign_image": "x"}, {"host": "local"}, {"driver_id": 1}, {"account_id": "other"}):
            with pytest.raises(ToolProblem):
                _call(name, **extra)
    for ref in ("", "a" * 64 + "\n", 0, "a" * 65):
        with pytest.raises(ToolProblem):
            _call(api.PROCESS, print_ref=ref)
    with pytest.raises(ToolProblem):
        _call(api.PROCESS, access=viewer, print_ref="a" * 64)


@pytest.fixture
def device(monkeypatch, station):  # noqa: F811
    station.facts = {"signed": False, "hold": False, "quantity": "2", "pay": "0", "collect": "0",
                     "receipt": True, "receiptCode": "HR000077", "recipient": "不可回显"}
    station.row = {"PRINT_NUM": 0, "TOPAYMENT": "0.00", "GOODS_PAYMENT": 0, "INSURANCE": "0", "BILL_CODE": NO}
    station.log.return_value["waybill_no"] = NO
    monkeypatch.setattr(office, "session", lambda: ("mock-session", "fixture-profile"))
    monkeypatch.setattr(office, "query", Mock(return_value=station.facts))
    monkeypatch.setattr(office, "delivery_calls", Mock(return_value=[["ADD_PRINT_TEXT", ["签收联"]]]))
    monkeypatch.setattr(labels, "_ronghui_print_page", Mock(return_value={"html": "fixture"}))
    monkeypatch.setattr(labels, "_ronghui_row", Mock(return_value=station.row))
    return station


def _row():
    return dict(no=NO, version=3, driverId=4, claimedDay="2026-01-01", total=2, arrived=2, print="sending",
                detailError=False, handover="", proof=False, issue="", later=False, partialClaim=False, retakeReason="")


@pytest.mark.parametrize("source,field,value", [
    ("facts", "abnormal_sign", {"reason": "破损"}),
    ("facts", "signed", True), ("facts", "hold", True), ("facts", "hold", None), ("facts", "quantity", "3"),
    ("facts", "pay", None), ("facts", "pay", "0.0001"), ("facts", "collect", "2"), ("facts", "collect", None),
    ("row", "PRINT_NUM", None), ("row", "PRINT_NUM", False), ("row", "PRINT_NUM", 1),
    ("row", "INSURANCE", "1"), ("row", "GOODS_PAYMENT", "2"), ("row", "TOPAYMENT", None),
])
def test_no_spooling_when_facts_unconfirmed(device, source, field, value):
    getattr(device, source)[field] = value
    job = dict(tracking_number=NO, total=2)
    result = copies._send(Mock(), job, device.device, float("inf"))
    assert result["status"] == "blocked" and result["executed"] is False
    if source == "facts":
        office.query.assert_called_once_with("mock-session", NO, strict_release=True)
        labels._ronghui_print_page.assert_not_called()
    device.browser.assert_not_called()
    device.spool.assert_not_called()
    device.log.assert_not_called()


def test_scans_are_read_only_and_never_infer_quantity_or_release(device, monkeypatch):
    async def execute_read(**params):
        assert params["account_ids"] == (SETTLEMENT_ACCOUNT_ID,)
        return await params["handler"]()

    journal = SimpleNamespace(call_read=AsyncMock(side_effect=execute_read))
    monkeypatch.setattr(api, "_assigned", lambda db, no: _row())
    result = _call(api.SCANS, journal=journal)
    office.query.assert_called_once_with("mock-session", NO, strict_release=True)
    assert result["arrival_complete"] and result["released"] and not result["platform_signed_scan"]
    assert "不可回显" not in str(result)
    device.facts.update(quantity="3", hold=None)
    result = _call(api.SCANS, journal=journal)
    assert not result["counts_consistent"] and result["arrival_complete"] is None and result["released"] is None
    device.facts.update(quantity=None)
    with pytest.raises(ToolProblem):
        _call(api.SCANS, journal=journal)
    device.facts.update(quantity="2")
    monkeypatch.setattr(api, "_assigned", Mock(side_effect=[_row(), {**_row(), "driverId": 5}]))
    with pytest.raises(ToolProblem):
        _call(api.SCANS, journal=journal)


def test_printer_changed_while_drawing(device, monkeypatch):
    job = dict(tracking_number=NO, id=1, total=2, driver_id=4, revision=3)
    monkeypatch.setattr(copies, "_job", lambda cur, no: {**job, "state": "sending"})
    monkeypatch.setattr(copies, "current", lambda *args: _row())
    old = dict(device.device)
    device.device["revision"] = "b" * 32
    result = copies._send(lambda: nullcontext(object()), job, old, float("inf"))
    assert result["status"] == "blocked"
    device.spool.assert_not_called()
    device.log.assert_not_called()


@pytest.mark.parametrize("mode", ["queued", "lost", "rebind", "money", "locked", "stale", "default"])
def test_targeted_print_and_status_mysql(db, device, mode):  # noqa: F811
    driver = _claimed_with_receipt(db)
    driver("print", orders=[dict(no=NO, version=2)], requestId=uuid4().hex)
    params = dict(factory=db, journal=device.kwargs["invocations"])
    if mode == "default":
        device.device["source"] = "default"
        assert "print_ref" not in _call(api.INSPECT, **params)
        return
    reference = _call(api.INSPECT, **params)["print_ref"]
    if mode == "rebind":
        device.device["revision"] = "e" * 32
    if mode == "money":
        with driver_worker.transaction(db) as cur:
            cur.execute("UPDATE driver_tasks SET details=JSON_SET(details,'$.pay',1) WHERE tracking_number=%s", (NO,))
    if mode == "lost":
        device.log.side_effect = TimeoutError("不可回显")
    if mode == "stale":
        reference = "e" * 64
    if mode == "locked":
        with driver_worker.transaction(db) as cur:
            cur.execute("SELECT id FROM driver_print_jobs WHERE tracking_number=%s FOR UPDATE", (NO,))
            assert cur.fetchone()
            assert _call(api.PROCESS, **params, print_ref=reference)["status"] == "blocked"
            device.spool.assert_not_called()
            return
    result = _call(api.PROCESS, **params, print_ref=reference)
    assert "不可回显" not in str(result)
    state = _call(api.INSPECT, **params)
    if mode in ("money", "rebind", "stale"):
        assert result["status"] == "blocked" and state["print_state"] == "waiting"
        device.spool.assert_not_called()
        return
    expected = "queued" if mode == "queued" else "unknown"
    assert result["status"] == state["print_state"] == expected
    assert result["executed"] is (True if mode == "queued" else None) and not result["retry_allowed"]
    assert "print_ref" not in state and result["paper_confirmed"] is None
    replay = _call(api.PROCESS, **params, print_ref=reference)
    assert replay["status"] == ("unknown" if mode == "lost" else "blocked")
    device.spool.assert_called_once()
    device.log.assert_called_once_with("fixture-profile", NO, timeout_sec=10, first_print_only=True)
    with driver_worker.transaction(db) as cur:
        cur.execute("SELECT actor FROM driver_events WHERE action='mcp_driver_print_request'")
        assert list(cur.fetchall()) == [{"actor": "mcp:17"}]


def test_real_barcodes_and_claimed_evidence_mysql(db, device, monkeypatch):  # noqa: F811
    driver = _claimed_with_receipt(db)
    params = dict(factory=db, journal=device.kwargs["invocations"])
    assert _call(api.EVIDENCE, **params)["status"] == "no_linked_proof"
    driver("proof", id=uuid4().hex, no=NO, version=2, sign=_paper(NO), receipt=_paper("HR000077"), handover="本人入户")
    device.facts["signed"] = True
    pictures = Mock(side_effect=[True, False])
    monkeypatch.setattr(office, "_has_picture", pictures)
    result = _call(api.EVIDENCE, **params)
    assert result["original_digests_and_barcodes_checked"] and result["platform_signed_scan"]
    assert result["platform_sign_photo_confirmed"] and not result["platform_delivery_receipt_confirmed"]
    assert result["uploaded_bytes_match"] is None and "不可回显" not in str(result)
    assert pictures.call_args_list[1].args[-1] == api.fulfillment_archive.receipts_sync._ronghui_process_pic_type("派方登记")
    device.facts["receiptCode"] = "HR000088"
    with pytest.raises(ToolProblem):
        _call(api.EVIDENCE, **params)
    device.facts["receiptCode"] = "HR000077"
    with driver_worker.transaction(db) as cur:
        cur.execute("UPDATE driver_proofs SET sign_digest=%s WHERE tracking_number=%s", ("a" * 64, NO))
    with pytest.raises(ToolProblem):
        _call(api.EVIDENCE, **params)
    assert pictures.call_count == 2
