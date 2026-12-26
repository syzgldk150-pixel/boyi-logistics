"""Independent evidence policy plus a real ZIP -> bwrap -> broker -> MCP -> Host test."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent.automation_plugins.connector_registry import ConnectorRegistry
from agent.automation_plugins.developer_v2 import build_service_v2_package
from agent.automation_plugins.warehouse_connectors_v2 import build_warehouse_connectors
from plugin_core_adapters import warehouse
from service_v2_plugins.warehouse_tracking_v2.payload.review import review
from shared.mcp_execution import active_tools
from shared.warehouse_store import _tool_event
from tests.service_v2_production_protocol_support import PackagedConnectorHost
from tests.test_warehouse_ingest import observation

DAY = "2026-12-14"
AT = DAY + "T08:08:01.000+08:00"
AS_OF = DAY + "T09:01:00.000+08:00"


def point(seq=1, **extra):
    values = {"observed_at": AT.replace("08:08", f"08:{seq:02d}"), **extra}
    return _tool_event(observation(seq, **values))


def scan(code="DEMO0001", destination="隆回", main=None):
    return {"raw_code": code, "main_tracking": main or code, "code_type": "main", "destination": destination,
            "scanned_at": DAY + " 07:22:33", "snapshot_date": DAY}


def snapshot(events, scans):
    return {"revision": len(events), "events": events, "scans": scans, "next_cursor": len(events),
            "has_more": False, "as_of": AS_OF, "last_contact": AS_OF}


def report(events, scans=None, code="", aliases=""):
    scans = [scan()] if scans is None else scans

    def invoke(tool, params):
        if tool == "business.warehouse-scan-times":
            assert params["code"] == code
            return {"rows": [s for s in scans if code in {s["raw_code"], s["main_tracking"]}], "code": code}
        assert tool == "business.warehouse-events"
        return snapshot(events, scans)
    return review(invoke, {"code": code, "day": DAY, "outlet_aliases": aliases})


def test_live_updates_replace_the_same_alert_and_keep_evidence():
    first = report([point()])
    assert first["suspected"] == 1 and first["items"][0]["alerts"] == ["疑似错放"]
    later = report([point(2, kind="relocate", zone_candidates=["隆回"]), point()])
    assert later["suspected"] == 0 and later["total"] == 1
    assert first["items"][0]["id"] == later["items"][0]["id"]
    assert [event["kind"] for event in later["items"][0]["path"]] == ["drop", "relocate"]


@pytest.mark.parametrize("last,state", [
    ({"kind": "last_seen"}, "last_seen"), ({"kind": "load"}, "loaded"), ({"kind": "split"}, "split"),
    ({"kind": "pickup"}, "moving"), ({"kind": "move"}, "moving"),
    ({"zone_candidates": []}, "unknown"), ({"zone_candidates": ["隆回", "武冈"]}, "border"),
    ({"kind": "gap", "zone_candidates": [], "association": "unknown", "code": None,
      "pallet_id": None, "track_id": "other"}, "unknown"),
    ({"kind": "move", "association": "candidate", "code": None, "pallet_id": None}, "unknown"),
])
def test_uncertainty_and_subsequent_moves_invalidate_old_location(last, state):
    result = report([point(), point(2, **last)])
    assert result["suspected"] == 0 and result["items"][0]["state"] == state


def test_no_nearest_time_no_invented_scan_or_destination():
    guess = point(association="candidate", code=None, pallet_id=None)
    result = report([guess])
    assert (result["total"], result["unlinked"], result["suspected"]) == (0, 1, 0)
    result = report([guess], code="DEMO0001")
    assert result["items"][0]["path"] == [] and not result["candidates"]
    assert report([point()], [])["suspected"] == 0
    assert report([point()], [scan(destination="未知")])["suspected"] == 0
    assert report([point()], [scan(), scan(destination="新邵")])["suspected"] == 0
    assert report([point()], [scan(destination="隆回二部")], aliases="隆回二部=隆回")["suspected"] == 1


def test_only_current_same_pallet_membership_can_signal_mixing():
    scans = [scan(), scan("DEMO0002", "武冈")]
    other = point(2, code="DEMO0002", track_id="other", association="pallet")
    both = report([point(), other], scans)
    assert [r["alerts"] for r in both["items"]] == [["疑似混货"], ["疑似错放", "疑似混货"]]
    assert all(r["mixed_evidence"][0]["point"]["camera"] == 2 for r in both["items"])
    assert report([point(), other], scans, "DEMO0001")["items"][0]["mixed_outlets"] == ["武冈", "隆回"]
    apart = report([point(), dict(other, pallet_id="apart")], scans)
    assert all("疑似混货" not in r["alerts"] for r in apart["items"])
    split = report([point(), other, point(3, kind="split")], scans)
    assert not split["suspected"]


def test_partial_data_and_conflicting_same_time_are_not_confirmations():
    assert report([point(), point(2, observed_at=point()["observed_at"], zone_candidates=["城步"])])["pending"] == 1
    with pytest.raises(ValueError):
        review(lambda *_: dict(snapshot([point()], []), has_more=True, next_cursor=0), {"code": "", "day": DAY})


def test_actual_zip_calls_identical_tools_and_preserves_broker_proof(tmp_path, monkeypatch):
    calls = []

    def mock_scan(params):
        calls.append((active_tools(), params))
        return {"code": "DEMO0001", "main_tracking": "DEMO0001", "lookback_days": 60, "rows": [scan()]}

    def mock_events(params):
        calls.append((active_tools(), params))
        return snapshot([point()], [scan()])

    monkeypatch.setitem(warehouse.READS, "warehouse-scan-times", mock_scan)
    monkeypatch.setitem(warehouse.READS, "warehouse-events", mock_events)
    registry = ConnectorRegistry(build_warehouse_connectors(warehouse.warehouse_handlers()))
    context = SimpleNamespace(automation_id="warehouse_integration", account_bindings={}, resource_bindings={})
    host = PackagedConnectorHost(tmp_path, "warehouse_tracking_v2", registry, context, package_builder=build_service_v2_package)
    result = host.execute({"day": DAY, "code": "DEMO0001"}, operation="inspect")
    assert result["status"] == "SUCCESS", result
    assert result["data"]["items"][0]["alerts"] == ["疑似错放"]
    assert [stack for stack, _ in calls] == [
        ("host.service.invoke.scan_times", "business.warehouse-scan-times"),
        ("host.service.invoke.events", "business.warehouse-events"),
    ]
    assert calls[1][1]["codes"] == ["DEMO0001"]
    assert len(host.observations) == 2 and not host.receipts
    assert all(not row["write_started"] and row["evidence_ref"] for row in host.observations)


@pytest.mark.parametrize("outlet", ["双清区", "五丰铺", "邵阳县"])
def test_verified_outlet_signs_are_compared_but_dispatch_is_not_an_outlet(outlet):
    assert report([point()], [scan(destination=outlet)])["suspected"] == 1
    assert report([point(zone_candidates=["发货区"])], [scan(destination=outlet)])["suspected"] == 0


def test_first_loss_invalidates_position_but_never_relabels_the_last_clear_frame():
    first = point()
    lost = point(2, kind="last_seen", zone_candidates=[], association="unknown", code=None)
    row = report([first, lost])["items"][0]
    assert row["state"] == "unknown" and not row["alerts"]
    assert "无法继续辨认" in row["note"]
    assert row["location_event"] == row["path"][0]["event"] == first["event_id"]
    assert row["path"][-1]["event"] == lost["event_id"]


def test_simultaneous_conflict_does_not_pick_an_arbitrary_zone():
    second = point(2, observed_at=point()["observed_at"], zone_candidates=["城步"])
    row = report([point(), second])["items"][0]
    assert not row["zones"] and row["state"] == "unknown"
    assert {p["zones"][0] for p in row["path"]} == {"城步", "武冈"}


@pytest.mark.parametrize("clock_changed", [False, True])
def test_pagination_holds_event_revision_and_visibility_time_together(clock_changed):
    calls = []

    def invoke(name, params):
        assert name == "business.warehouse-events"
        calls.append(params)
        if len(calls) == 1:
            assert "as_of" not in params
            return dict(snapshot([point()], [scan()]), revision=2, has_more=True)
        assert params == {"day": DAY, "codes": [], "revision": 2, "after": 1, "as_of": AS_OF}
        return dict(snapshot([point(2, zone_candidates=["隆回"])], [scan()]), revision=2, next_cursor=2,
                    as_of=AS_OF.replace("09:01", "09:02") if clock_changed else AS_OF)

    def run():
        return review(invoke, {"code": "", "day": DAY})

    if clock_changed:
        with pytest.raises(ValueError, match="inconsistent"):
            run()
    else:
        result = run()
        assert not result["suspected"] and len(result["items"][0]["path"]) == 2
    assert len(calls) == 2
