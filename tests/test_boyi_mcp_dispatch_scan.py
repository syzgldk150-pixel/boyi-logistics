"""Validate counts and single-consumption semantics against the real scan ZIP."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from agent.boyi_mcp import ToolProblem, dispatch_scan as scans, plugin_gate
from shared.automation_project_authorization import canonical_sha256
from tests.service_v2_production_protocol_support import PackagedConnectorHost
from tests.test_scan_connectors_v2 import _host
from tests.test_production_v2_packaged_protocol import _confirm


@pytest.fixture(scope="module")
def records(tmp_path_factory):
    writes = []
    day = scans._today()
    rows = [{"bill_code": "R123456789010001", "destination": "A站", "scan_type": "到货",
             "scan_time": f"{day} 08:00:00", "scan_site": "大祥S站"}]

    def snapshot(items, day):
        writes.append("snapshot")
        return {"ok": True, "verified": True, "record_count": len(items), "readback_count": len(items),
                "identities_sha256": canonical_sha256(sorted(items, key=lambda item: item["raw_code"]))}

    def submit(_account, items, skip_station_errors):
        assert skip_station_errors is True
        writes.append("upload")
        return {"ok": True, "stage": "done", "write_started_at": day + "T00:00:00+00:00",
                "write_finished_at": day + "T00:00:05+00:00", "detail": {"items": items,
                "stations": [{"station_name": items[0]["station_name"], "count": 1,
                              "bill_codes": [row["bill_code"] for row in items]}],
                "total_scanned": len(items), "skipped_signed_codes": [], "station_errors": []}}

    def verify(_account, items, start, end):
        writes.append("verify")
        return {"ok": True, "verified": True, "record_count": len(items), "identities_sha256": canonical_sha256(items)}

    fixture = _host(scan_read_page=lambda *_: {"items": rows, "returned": 1, "total": 1, "total_authoritative": True},
                    replace_scan_snapshot=snapshot, scan_next_submit=submit, scan_next_verify=verify)
    host = PackagedConnectorHost(tmp_path_factory.mktemp("sc"), "sync_scan_codes_v2", fixture.registry, fixture.context)
    args = {"target_date": day}
    preview = host.execute({**args, "dry_run": True}, operation="preview", entrypoint="console")
    assert preview["status"] == "SUCCESS" and not writes
    formal = _confirm(host, preview, args, scan=True)
    result = host.execute(formal, operation="execute", entrypoint="console")
    assert result["status"] == "SUCCESS" and writes == ["snapshot", "upload", "verify"]
    ref = formal["_scan_preview_binding"]["preview_invocation_id"]
    return ({"status": "COMPLETED", "invocation_id": ref, "arguments_json": {**args, "dry_run": True},
             "result_json": preview},
            {"status": "COMPLETED", "invocation_id": str(uuid4()), "arguments_json": formal,
             "result_json": result, "preview_invocation_id": ref})


def _bridge(rows):
    observed, completed = rows
    called = []

    async def record(route, reference):
        assert route == plugin_gate.PREVIEW
        return deepcopy(observed if reference == observed["invocation_id"] else completed)

    async def invoke(route, **options):
        if route == plugin_gate.PREVIEW:
            return observed
        assert route == plugin_gate.DISPATCH and options["preview"] == observed["invocation_id"]
        assert not called
        called.append(route)
        observed["preview_consumed_by"] = completed["invocation_id"]
        return completed

    return SimpleNamespace(invoke=AsyncMock(side_effect=invoke), record=record, writes=called)


def _call(bridge, op, reference=None):
    args = {"platform": "ronghui"}
    if reference:
        args["preview_id"] = reference
    return asyncio.run(scans.execute(op, args, bridge))


def test_once_then_only_status(records):
    bridge = _bridge(deepcopy(records))
    preview = _call(bridge, scans.PREVIEW)
    assert preview["status"] == "preview" and preview["candidates"] == 1 and not preview["executed"]
    assert not bridge.writes
    for action in (scans.WRITE, scans.WRITE, scans.STATUS):
        result = _call(bridge, action, preview["preview_id"])
        assert result["status"] == "verified" and result["verified"] and result["scanned"] == 1
        assert not result["retry_allowed"] and "items" not in result
    assert len(bridge.writes) == 1


@pytest.mark.parametrize("condition", ["expired", "different_day", "truncated"])
def test_no_submission_across_date_incomplete_plan_or_expiry(records, monkeypatch, condition):
    preview, formal = deepcopy(records)
    if condition == "expired":
        stamp = (datetime.now(timezone.utc) - timedelta(minutes=16)).isoformat()
        preview["result_json"]["meta"]["observed_at"] = stamp
        preview["result_json"]["data"]["preview_evidence"]["observed_at"] = stamp
    if condition == "different_day":
        monkeypatch.setattr(scans, "_today", lambda: "2023-01-01")
    if condition == "truncated":
        preview["result_json"]["data"].update(truncated=True, omitted_items=1)
    bridge = _bridge((preview, formal))
    assert _call(bridge, scans.WRITE, preview["invocation_id"])["status"] == "blocked"
    assert not bridge.writes


@pytest.mark.parametrize("condition", ["missing_proof", "wrong_total", "bad_binding", "unknown", "pending"])
def test_never_resubmit_changed_or_unknown_results(records, condition):
    preview, formal = deepcopy(records)
    preview["preview_consumed_by"] = formal["invocation_id"]
    if condition == "missing_proof":
        formal["result_json"]["meta"]["evidence_refs"] = []
    if condition == "wrong_total":
        formal["result_json"]["data"]["scanned"] = 0
    if condition == "bad_binding":
        formal["preview_invocation_id"] = str(uuid4())
    if condition == "unknown":
        formal["status"] = "WRITE_OUTCOME_UNKNOWN"
    if condition == "pending":
        formal["status"] = "RUNNING"
    bridge = _bridge((preview, formal))
    result = _call(bridge, scans.WRITE, preview["invocation_id"])
    assert result["status"] == ("pending" if condition == "pending" else "unknown")
    assert result["executed"] is None and not result["retry_allowed"]
    bridge.invoke.assert_not_awaited()


def test_lost_acknowledgement(records):
    bridge = _bridge(deepcopy(records))
    bridge.invoke.side_effect = TimeoutError()
    assert _call(bridge, scans.WRITE, records[0]["invocation_id"])["status"] == "unknown"
    bridge.invoke.side_effect = ToolProblem("预览已过期")
    assert _call(bridge, scans.WRITE, records[0]["invocation_id"])["status"] == "blocked"
