"""Bounded MCP desktop coordinator. The session uses the real per-tool JSON schemas."""
from __future__ import annotations

import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from agent.boyi_mcp import (
    ToolProblem, delivery_desk as delivery, dispatch_scan as scan, extended, fulfillment, order_watch as orders,
    queries, receipt_review, service_ack, service_desk as service, service_pickup as pickup,
)
from scripts import boyi_mcp_daily as daily, boyi_mcp_day_sources as sources
from tests.test_boyi_mcp_order_watch_mysql import BILL
from tests.test_boyi_mcp_orders_client import BEST, _watch

DAY = "2026-12-25"
ALL = frozenset({"shipping", "registered_orders", "delivery", *service.CATEGORY_TO_TOOL["ronghui"]})


class Private:
    def __init__(self, *, fault=None):
        self.fault = fault
        self.order_id = str(uuid4())
        self.preview_id = str(uuid4())
        self.events = []
        self.writes = []
        self.names = {}
        for group in (orders, scan, delivery, service, queries, receipt_review, fulfillment):
            for spec in group.TOOLS:
                self.names[spec["name"]] = SimpleNamespace(
                    name=spec["name"], inputSchema=spec["inputSchema"],
                    annotations=SimpleNamespace(readOnlyHint=spec["name"] not in extended.WRITES))

    async def list_tools(self):
        return SimpleNamespace(nextCursor=None, tools=list(self.names.values()))

    async def call_tool(self, name, params):
        self.events.append((name, dict(params)))
        if name in extended.WRITES:
            self.writes.append(name)
        data = self.dispatch(name, params)
        return SimpleNamespace(isError=False, structuredContent=data)

    def dispatch(self, name, params):
        provider = params["platform"]
        target = {k: v for k, v in params.items() if k not in {"page", "snapshot"}}
        if name in (orders.DAY, orders.LIST, delivery.DAY, service.DAY):
            assert not self.writes
            page = params["page"]
            if name == service.DAY:
                if self.fault == "auth" and params["category"] == "work_processing":
                    raise PermissionError("do not report this string")
                rows = []
                if params["category"] == "work_response":
                    rows = [{"item_ref": "4" * 64, "ready": True, "next": "acknowledge",
                             "risk": "money" if self.fault == "unsafe" else "ordinary",
                             "review_ref": "5" * 64, "ticket_ref": "6" * 64}]
                    if self.fault == "two_pages":
                        return {**target, "items": rows if page == 2 else [], "source_total": 21, "returned": int(page == 2),
                                "has_more_source_pages": page == 1, "status": "read", "complete": False, "page": page,
                                "executed": False}
                    if self.fault == "unstable":
                        if len([v for n, v in self.events if n == service.DAY and v == params]) > 1:
                            rows[0]["next"] = "human_funds"
                        return {**target, "items": rows if page == 1 else [], "source_total": 21, "returned": int(page == 1),
                                "has_more_source_pages": page == 1, "status": "read", "complete": False, "page": page,
                                "executed": False}
                if (self.fault in {"pickup", "pickup_lost", "pickup_charge"} and
                        params["category"] == pickup.CATEGORIES.get(provider)):
                    rows = [{"item_ref": char * 64, "ready": True, "next": "accept_pickup", "ticket_ref": char * 64,
                             "review_ref": "2" * 64, "risk": "money" if self.fault == "pickup_charge" else "ordinary"}
                            for char in "ab"]
                if params["category"] == "arbitrations":
                    rows = [{"item_ref": "2" * 64, "ready": False, "risk": "money", "next": "human_funds"}]
                return {**target, "items": rows, "source_total": len(rows), "returned": len(rows),
                        "has_more_source_pages": False, "status": "read", "complete": True, "page": page,
                        "executed": False}
            if provider == "yunda":
                rows = []
            elif provider == "best" and name == orders.DAY:
                rows = [{"waybill_no":BEST,"parcel_count":12,"next":"verify_funds","receipt":"unknown",
                         "funds":"unknown","shipment":"in_transit","platform":provider}]
            elif name == delivery.DAY:
                rows = [{"waybill_no": BILL, "case_ref": "f" * 64, "next": "inspect_delivery", "driver_print_state": "none",
                         "funds": "due" if self.fault == "unsafe" else "zero"}]
            elif name == orders.LIST:
                rows = [_watch({"platform": provider, "order_id": self.order_id}, "waiting")]
                if self.fault == "unknown":
                    rows *= 2
                    rows[0] = {**rows[0], "order_id": str(uuid4())}
            else:
                rows = [{"waybill_no": BILL, "next": "review_receipt", "receipt": "yes",
                         "funds": "unknown" if self.fault == "unsafe" else "zero", "shipment": "signed", "platform": provider}]
                if self.fault == "duplicate":
                    rows *= 2
            return {**target, "status": "read" if rows else "no_data", "items": rows, "page": page,
                    "snapshot": "c" * 64, "has_more": False, "total": len(rows), "returned": len(rows), "executed": False}
        if name == "query_tracking":
            return {**target, "scan_count": 1, "scans": [{}], "data_status": "ok", "latest_status": "签收"}
        if name == "query_receipts":
            return {**target, "complete": True, "has_next": False, "total": 1,
                    "rows": [{"waybill_no": BILL, "receipt_no": "D-12345", "photo_count": 1,
                              "audit_status": "审核通过", "platform": provider, "direction": "send"}]}
        if name == receipt_review.NAME:
            return {**target, "status": "cross_checked", "missing": [], "photo_counts_match": True, "blockers": [],
                    "record_count": 1, "record_photo_count": 1, "visible_receipt_photo_count": 1, "audit_status": "审核通过",
                    "executed": False, "approval_submitted": False, "audit_state": "approved"}
        if name == orders.FOLLOW:
            if self.fault == "unknown":
                raise TimeoutError("do not retry")
            return _watch(target, "linked", next="first_copy")
        if name == orders.PRINT:
            return _watch(target, "queued", print_executed=True, revision=4)
        if name == delivery.INSPECT:
            return {**target, "executed": False, "status": "read", "next": "sign_and_archive",
                    "funds": "due" if self.fault == "changed_funds" else "zero", "proof": "ready",
                    "complete": True, "released": True, "receipt": "yes", "original": self.fault != "changed_proof"}
        if name == delivery.PROCESS:
            return {**target, "executed": True, "status": "verified", "proof": "signed", "archive": "archived",
                    "next": "verified", "retry_allowed": False, "funds": "zero", "receipt": "yes", "original": True,
                    "complete": True, "released": True}
        if name == pickup.STATUS:
            return {**target, **pickup.ACTION.outcome("not_requested")}
        if name == pickup.ACCEPT:
            if self.fault == "pickup_lost":
                raise TimeoutError("lost outcome")
            return {**target, **pickup.ACTION.outcome("verified")}
        if name == service_ack.STATUS:
            return {**target, **service_ack.ACTION.outcome("not_requested")}
        if name == service_ack.ACK:
            return {**target, **service_ack.ACTION.outcome("verified")}
        if name == scan.PREVIEW:
            return {**target, "status": "preview", "executed": False, "target_date": DAY,
                    "retry_allowed": False, "preview_id": self.preview_id, "omitted": 0, "candidates": 5}
        if name == scan.WRITE:
            if self.fault == "lost_scan":
                raise TimeoutError
            assert params["preview_id"] == self.preview_id
            return {**target, "status": "verified", "executed": True, "verified": True, "target_date": DAY,
                    "retry_allowed": False, "omitted": 0, "candidates": 5, "scanned": 4, "skipped_signed_count": 1,
                    "station_error_count": 0, "station_exceptions": [], "more_exceptions": False}
        raise AssertionError(name)


@pytest.fixture(autouse=True)
def fixed_date(monkeypatch):
    monkeypatch.setattr(daily, "_today", lambda: date.fromisoformat(DAY))
    monkeypatch.setattr(sources, "monotonic", lambda counter=iter(range(1, 10000)): next(counter))


@pytest.mark.parametrize(("fault", "actions", "expected"), [
    ("pickup", ["pickups"], 4), ("pickup", ["service"], 0),
    ("pickup_lost", ["pickups"], 1), ("pickup_charge", ["pickups"], 0),
])
def test_pickup_is_independent_from_registered_orders_and_responses(fault, actions, expected):
    source = Private(fault=fault)
    result = asyncio.run(daily.run_day(source, day=DAY, platforms=["ronghui", "yunda"], actions=actions))
    assert source.writes.count(pickup.ACCEPT) == expected
    assert source.writes.count(service_ack.ACK) == int(actions == ["service"])
    assert orders.FOLLOW not in source.writes and orders.PRINT not in source.writes
    assert ("pickups" in result["stopped"]) is (fault == "pickup_lost")
    assert len({(v["platform"], v["scope"]) for v in result["coverage"]}) == len(result["coverage"])
    items = [r for r in result["operations"] if r["kind"] == "pickups"]
    assert len(items) == 4
    if fault == "pickup_charge":
        assert all(v.get("next") == "human_funds" for v in items)
    if fault == "pickup_lost":
        assert [v["status"] for v in items] == ["unknown", "not_started", "not_started", "not_started"]
        assert all(v["stop_reason"] == "earlier_result_unverified" and v["executed"] is False for v in items[1:])
        assert all(result["operations"].index(v) in result["todo_indices"] for v in items[1:])


def test_untrusted_recommendations_cannot_hide_money_or_start_automatic_operations():
    source = Private(fault="unsafe")
    result = asyncio.run(daily.run_day(source, day=DAY, platforms=["ronghui"], actions=["delivery", "service"]))
    assert not source.writes
    review = {result["operations"][n]["kind"]: result["operations"][n] for n in result["manual_indices"]}
    assert review["delivery"]["next"] == review["service"]["next"] == "human_funds"
    assert review["shipping"]["next"] == "verify_funds"


@pytest.mark.parametrize(("fault", "next_action"), [("changed_funds", "human_funds"), ("changed_proof", "human_exception")])
def test_new_details_invalidate_earlier_recommendation(fault, next_action):
    source = Private(fault=fault)
    result = asyncio.run(daily.run_day(source, day=DAY, platforms=["ronghui"], actions=["delivery"]))
    assert not source.writes and any(n == delivery.INSPECT for n, _ in source.events)
    assert any(result["operations"][n].get("next") == next_action for n in result["manual_indices"])


def test_best_shipping_does_not_need_explicit_numbers_or_double_track():
    for numbers in ([], [BEST]):
        source = Private()
        result = asyncio.run(daily.run_day(source, day=DAY, platforms=["best"], best_numbers=numbers))
        assert not source.writes and result["coverage"][0]["source_total"] == 1
        assert [n for n, _ in source.events].count("query_tracking") == 1
        shipping, = [row for row in result["operations"] if row["kind"] == "shipping"]
        assert shipping["waybill_no"] == BEST and shipping["parcel_count"] == 12


def test_day_read_only_keeps_coverage_and_never_hides_unsupported_platform():
    source = Private()
    from copy import deepcopy
    spec = source.names[orders.DAY]
    spec.inputSchema = deepcopy(spec.inputSchema)
    spec.inputSchema["properties"]["platform"]["enum"].remove("best")
    callback = AsyncMock()
    result = asyncio.run(daily.run_day(source, day=DAY, best_numbers=[BEST], progress=callback))
    assert result["status"] == "partial" and not source.writes
    assert {row["scope"] for row in result["coverage"] if row["platform"] == "ronghui"} == ALL
    assert result["coverage"][-1] == {"platform": "best", "scope": "shipping", "source_total": None,
                                      "status": "explicit_numbers_only", "selected": 1}
    events = result["operations"]
    assert any(row["kind"] == "receipt" and row["status"] == "cross_checked" for row in events)
    assert any(row.get("waybill_no") == BEST and row["status"] == "ok" for row in events)
    assert any(events[n].get("next") == "human_funds" for n in result["manual_indices"])
    assert callback.await_count == len(events) + len(result["coverage"])
    assert [call.args[0] for call in callback.await_args_list if call.args[0]["kind"] == "coverage"] == [
        {"kind": "coverage", **row} for row in result["coverage"]]
    assert sum(result["operation_counts"].values()) == len(events)


@pytest.mark.parametrize("fault", [None, "unstable", "two_pages", "auth", "duplicate", "unknown",
                                   "lost_scan", "withheld", "grant_missing"])
def test_all_granted_scopes_with_failure_isolation(fault):
    source = Private(fault=fault)
    if fault == "withheld":
        del source.names[service_ack.ACK]
    if fault == "grant_missing":
        del source.names[orders.DAY]
    result = asyncio.run(daily.run_day(source, day=DAY, platforms=["ronghui"], actions=list(daily._WRITES)))
    assert source.writes.count(scan.WRITE) == 1
    assert source.writes.count(delivery.PROCESS) == 1
    assert source.writes.count(orders.PRINT) == int(fault != "unknown")
    assert source.writes.count(orders.FOLLOW) == 1
    assert source.writes.count(service_ack.ACK) == int(fault not in {"unstable", "withheld"})
    assert not result["price_accepted"] and not result["issued_by_agent"] and not result["retry_allowed"]
    if fault == "two_pages":
        assert next(args["page"] for name, args in source.events if name == service_ack.ACK) == 2
    if fault == "unknown":
        assert result["stopped"] == ["orders"]
        pair = [v for v in result["operations"] if v["kind"] == "orders"]
        assert [v["status"] for v in pair] == ["unknown", "not_started"]
        assert pair[-1]["observed_status"] == "waiting" and pair[-1]["executed"] is False
    if fault == "lost_scan":
        assert result["stopped"] == ["dispatch"]
        assert result["operations"][-1]["preview_id"] == source.preview_id
    if fault not in {None, "two_pages"}:
        assert result["status"] == "partial"
    if fault in {"duplicate", "auth", "unstable", "grant_missing"}:
        problem = next(row for row in result["coverage"] if row["status"] in {"failed", "changed", "not_granted"})
        assert problem["selected"] is None and problem["source_total"] is None


@pytest.mark.parametrize("update", [
    {"day": "2026-12-22"}, {"day": "2026-12-26"}, {"day": "2026-12-24", "actions": ["orders"]},
    {"actions": ["confirm_price"]}, {"actions": ["service", "service"]}, {"platforms": ["missing"]},
    {"best_numbers": [BEST, BEST]}, {"best_numbers": [BILL]}, {"platforms": ["best"], "actions": ["delivery"]},
])
def test_bad_scope_before_first_call(update):
    source = Private()
    with pytest.raises(ToolProblem):
        asyncio.run(daily.run_day(source, **{"day": DAY, **update}))
    assert not source.events


class DriverRequests(Private):
    def dispatch(self, name, params):
        if name == fulfillment.INSPECT:
            return {**params, "status": "read", "executed": False, "print_state": "waiting", "retry_allowed": False,
                    "reprint": self.fault == "reprint", "print_ref": "c" * 64, "paper_confirmed": None}
        if name == fulfillment.PROCESS:
            assert params["print_ref"] == "c" * 64
            if self.fault == "timeout":
                raise TimeoutError
            return {"platform": params["platform"], "waybill_no": params["waybill_no"], "executed": True,
                    "status": "queued", "retry_allowed": False, "paper_confirmed": None,
                    "spooler_accepted": True, "platform_log_verified": self.fault != "log_missing"}
        data = super().dispatch(name, params)
        if name == delivery.DAY:
            data.update(total=2, returned=2, items=[
                {"waybill_no": BILL[:-1] + digit, "case_ref": digit * 64, "next": "await_proof",
                 "proof": "no_linked_proof", "assigned": True, "complete": True,
                 "funds": "unknown" if self.fault == "amount_unknown" else "zero",
                 **({} if self.fault == "old" else {"driver_print_state": "waiting"})}
                for digit in "12"])
        return data


@pytest.mark.parametrize(("case", "actions", "expected"), [
    (None, [], ["read", "read"]), (None, ["delivery"], ["read", "read"]),
    (None, ["driver_print"], ["queued", "queued"]),
    ("old", ["driver_print"], ["incomplete", "incomplete"]),
    ("midnight", ["driver_print"], ["blocked", "not_started"]),
    ("amount_unknown", ["driver_print"], ["blocked", "blocked"]),
    ("reprint", ["driver_print"], ["blocked", "blocked"]),
    ("timeout", ["driver_print"], ["unknown", "not_started"]),
    ("log_missing", ["driver_print"], ["unknown", "not_started"]),
])
def test_independent_copy_scope_and_ambiguous_result_stop(monkeypatch, case, actions, expected):
    private = DriverRequests(fault=case)
    if case == "midnight":
        monkeypatch.setattr(daily, "_today", lambda: date(2026, 12, 26) if any(
            name == fulfillment.INSPECT for name, _ in private.events) else date.fromisoformat(DAY))
    result = asyncio.run(daily.run_day(private, day=DAY, platforms=["ronghui"], actions=actions))
    copies = [r for r in result["operations"] if r["kind"] == "driver_print"]
    assert [r["status"] for r in copies] == expected
    assert all("print_ref" not in row and row["paper_confirmed"] is None and not row["retry_allowed"] for row in copies)
    assert private.writes == [fulfillment.PROCESS] * (expected.count("queued") + expected.count("unknown"))
    if "unknown" in expected:
        assert result["stopped"] == ["driver_print"] and result["status"] == "partial"
    if case == "old":
        assert result["status"] == "partial"


@pytest.mark.parametrize("missing", [delivery.DAY, fulfillment.INSPECT, fulfillment.PROCESS])
def test_no_day_mutations_with_missing_copy_grant(missing):
    private = DriverRequests()
    del private.names[missing]
    with pytest.raises(ToolProblem):
        asyncio.run(daily.run_day(private, day=DAY, platforms=["ronghui"], actions=["orders", "driver_print"]))
    assert not private.events


@pytest.mark.parametrize(("overrides", "expected"), [
    ({}, "cross_checked"), ({"status": "count_mismatch", "photo_counts_match": False}, "count_mismatch"),
    ({"audit_status": "待审核"}, "failed"), ({"direction": "receive"}, "failed"),
    ({"date_from": "2026-12-24"}, "failed"), ({"missing": ["record_photos"]}, "failed"),
    ({"blockers": ["待处理"]}, "failed"), ({"audit_state": "unknown"}, "failed"),
    ({"record_count": True}, "failed"), ({"record_photo_count": 0}, "failed"),
    ({"visible_receipt_photo_count": 2}, "failed"), ({"photo_counts_match": False}, "failed"),
])
def test_day_reports_each_receipt_once_and_checks_both_reads(overrides, expected):
    class Review(Private):
        def dispatch(self, name, params):
            data = super().dispatch(name, params)
            return {**data, **overrides} if name == receipt_review.NAME else data

    private = Review()
    result = asyncio.run(daily.run_day(private, day=DAY, platforms=["ronghui"]))
    events = result["operations"]
    items = [e for e in events if e["kind"] == "receipt"]
    assert len(items) == 1 and items[0]["status"] == expected and not private.writes
    affected = [events[i]["kind"] for i in result["manual_indices"] if events[i]["kind"] in {"receipt", "shipping"}]
    assert affected == ([] if expected == "cross_checked" else ["receipt"])


def test_day_observed_pending_receipt_is_never_equivalent_to_approval():
    class Pending(Private):
        def dispatch(self, name, params):
            data = super().dispatch(name, params)
            if name == "query_receipts":
                data["rows"][0]["audit_status"] = "待审核"
            if name == receipt_review.NAME:
                data.update(audit_status="待审核", audit_state="pending")
            return data

    private = Pending()
    result = asyncio.run(daily.run_day(private, day=DAY, platforms=["ronghui"]))
    events = result["operations"]
    pending = [events[i] for i in result["manual_indices"] if events[i]["kind"] in {"receipt", "shipping"}]
    assert len(pending) == 1 and pending[0]["audit_state"] == "pending" and not private.writes


@pytest.mark.parametrize(("action", "last_read"), [
    ("delivery", delivery.INSPECT), ("service", service_ack.STATUS), ("pickups", pickup.STATUS),
    ("dispatch", scan.PREVIEW),
])
def test_date_changed_after_live_read_cannot_start_work(monkeypatch, action, last_read):
    private = Private(fault="pickup")
    monkeypatch.setattr(daily, "_today", lambda: date(2026, 12, 26) if any(
        name == last_read for name, _ in private.events) else date.fromisoformat(DAY))
    result = asyncio.run(daily.run_day(private, day=DAY, platforms=["ronghui"], actions=[action]))
    entries = [result["operations"][i] for i in result["todo_indices"]]
    skipped = [v for v in entries if v["kind"] == action and v["status"] == "not_started"]
    assert not private.writes and skipped and result["status"] == "partial"
    assert all(v["stop_reason"] == "date_changed" and not v["executed"] for v in skipped)


def test_second_delivery_does_not_disappear_after_lost_acknowledgement():
    class Lost(Private):
        def dispatch(self, name, params):
            if name == delivery.PROCESS:
                raise TimeoutError
            data = super().dispatch(name, params)
            if name == delivery.DAY:
                data.update(total=2, returned=2)
                data["items"].append({**data["items"][0], "case_ref": "2" * 64, "waybill_no": BILL[:-1] + "2"})
            return data

    private = Lost()
    result = asyncio.run(daily.run_day(private, day=DAY, platforms=["ronghui"], actions=["delivery"]))
    records = [v for v in result["operations"] if v["kind"] == "delivery"]
    assert private.writes == [delivery.PROCESS] and [r["status"] for r in records] == ["unknown", "not_started"]
    assert records[-1]["stop_reason"] == "earlier_result_unverified" and not records[-1]["executed"]
    assert result["operations"].index(records[-1]) in result["todo_indices"]
