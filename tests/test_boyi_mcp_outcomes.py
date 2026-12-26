"""Receipt lookup through the actual host catalog. A history request can never call a write."""
from __future__ import annotations

import asyncio
from datetime import date
from types import SimpleNamespace

from mcp.shared.memory import create_connected_server_and_client_session as connect
import pytest

from agent.boyi_mcp import fulfillment, order_watch as orders, printing, service_ack, service_pickup as pickup
from scripts import boyi_mcp_assistant as ui, boyi_mcp_daily as daily, boyi_mcp_day_sources as sources
from scripts import boyi_mcp_outcomes as results
from tests.test_boyi_mcp_daily import BILL, DAY, Private, _watch


class History(Private):
    def __init__(self, **options):
        super().__init__(**options)
        query = next(spec for spec in printing.TOOLS if spec["name"] == printing.READ)
        self.names[printing.READ] = SimpleNamespace(name=printing.READ, inputSchema=query["inputSchema"],
                                                   annotations=SimpleNamespace(readOnlyHint=True))

    def dispatch(self, name, params):
        target = {**params, "internal_note": "不可返回"}
        if name == orders.STATUS:
            return _watch(target, "linked")
        if name == printing.READ:
            return {**target, **printing._verified()}
        if name == fulfillment.INSPECT:
            return {**target, "status": "read", "executed": False, "print_state": "waiting", "reprint": False,
                    "print_ref": "c" * 64, "retry_allowed": False, "paper_confirmed": None}
        if name == fulfillment.ARCHIVE_INSPECT:
            return {**target, "status": "archived", "archive_confirmed": True, "executed": True, "retry_allowed": False}
        if name == fulfillment.EVIDENCE:
            return {**target, "status": "read", "executed": False, "proof_state": "signed",
                    "original_digests_and_barcodes_checked": True, "platform_signed_scan": True,
                    "platform_sign_photo_confirmed": True, "receipt_required": False, "uploaded_bytes_match": None,
                    "platform_delivery_receipt_confirmed": None}
        if name == service_ack.STATUS:
            return {**target, **service_ack.ACTION.outcome("unknown")}
        if name == pickup.STATUS:
            return {**target, **pickup.ACTION.outcome("verified")}
        if name == "inspect_dispatch_scan":
            return {**target, "status": "partial", "verified": True, "executed": True, "target_date": DAY,
                    "scanned": 3, "candidates": 5, "retry_allowed": False, "station_error_count": 1, "omitted": 0,
                    "station_exceptions": [BILL], "more_exceptions": False, "skipped_signed_count": 1}
        return super().dispatch(name, params)


def _lookup(private, kind):
    field = results.LOOKUP[kind][1]
    ref = {"order_id": private.order_id, "preview_id": private.preview_id, "ticket_ref": "a" * 64,
           "waybill_no": BILL}[field]
    return {"kind": kind, "platform": "yunda" if kind == "pickups" else "ronghui", field: ref}


def test_closed_history_catalog_and_revoke():
    async def run():
        private = History()
        cases = {"orders": "linked", "customer_print": "queued", "driver_print": "waiting", "delivery": "read",
                 "archive": "archived", "service": "unknown", "pickups": "verified", "dispatch": "partial"}
        async with ui.assistant(private) as server, connect(server) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert tools[ui.CHECK].annotations.readOnlyHint
            assert set(tools[ui.CHECK].inputSchema["properties"]["kind"]["enum"]) == set(cases) == set(results.LOOKUP)
            for kind, status in cases.items():
                target = _lookup(private, kind)
                reply = await client.call_tool(ui.CHECK, target)
                assert not reply.isError, kind
                data = reply.structuredContent
                assert data["status"] == status and data["lookup_only"] and not data["retry_allowed"]
                assert all(data[k] == v for k, v in target.items())
                assert "不可返回" not in str(reply) and "print_ref" not in str(reply)
                assert "executed" not in data and data.get("paper_confirmed") is None
                assert private.events[-1][0] == results.LOOKUP[kind][0]
            target = _lookup(private, "driver_print")
            for patch in ({"kind": "process_driver_print_job"}, {"kind": "orders"}, {"platform": "yunda"},
                          {"print_ref": "a" * 64}, {"ticket_ref": "f" * 64}, {"waybill_no": ""}):
                assert (await client.call_tool(ui.CHECK, {**target, **patch})).isError
            del private.names[fulfillment.INSPECT]
            assert (await client.call_tool(ui.CHECK, target)).isError
            assert len(private.events) == len(cases) and not private.writes
    asyncio.run(run())


@pytest.mark.parametrize(("kind", "tamper"), [
    ("driver_print", {"executed": True}), ("orders", {"order_id": "wrong"}),
    ("customer_print", {"spooler_accepted": False}), ("customer_print", {"paper_confirmed": True}),
    ("delivery", {"uploaded_bytes_match": True}), ("archive", {"archive_confirmed": False}),
    ("service", {"response_verified": True}), ("pickups", {"executed": False}),
    ("dispatch", {"scanned": 5}), ("dispatch", {"station_exceptions": []}),
    ("driver_print", {"waybill_no": "R12345678901"}), ("orders", None),
])
def test_inconsistent_or_missing_response_is_never_confirmation(kind, tamper):
    async def run():
        private = History()
        saved = private.dispatch

        def dispatch(name, args):
            if tamper is None:
                raise TimeoutError("不可返回")
            return {**saved(name, args), **tamper}

        private.dispatch = dispatch
        client = sources.Client(private)
        await client.load()
        data = await results.check(client, **_lookup(private, kind))
        assert data["status"] == "unknown" and data["lookup_only"] and not data["retry_allowed"]
        assert "不可返回" not in str(data) and len(private.events) == 1 and not private.writes
    asyncio.run(run())


def test_lost_scan_report_maps_to_original_receipt_without_resubmission(monkeypatch):
    monkeypatch.setattr(daily, "_today", lambda: date.fromisoformat(DAY))
    monkeypatch.setattr(sources, "monotonic", lambda counter=iter(range(1, 10000)): next(counter))

    async def run():
        private = History(fault="lost_scan")
        async with ui.assistant(private) as server, connect(server) as client:
            result = await client.call_tool(ui.PROCESS, {"platforms": ["ronghui"], "day": DAY, "actions": ["dispatch"]})
            assert not result.isError
            report = result.structuredContent
            assert report["stopped"] == ["dispatch"] and report["verification_total"] == 1
            page = await client.call_tool(ui.REPORT, {"section": "verification", "report_id": report["report_id"]})
            [item] = page.structuredContent["items"]
            assert item["recheck"] == _lookup(private, "dispatch")
            previous = len(private.events)
            receipt = await client.call_tool(ui.CHECK, item["recheck"])
            assert receipt.structuredContent["station_exceptions"] == [BILL]
            assert len(private.events) == previous + 1 and private.writes == ["process_dispatch_scan"]
    asyncio.run(run())
