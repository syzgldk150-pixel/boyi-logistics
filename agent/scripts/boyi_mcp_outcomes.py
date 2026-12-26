"""Recover a receipt from its original reference, never from a second submission."""
from __future__ import annotations

import re

from jsonschema import Draft202012Validator

from scripts.boyi_mcp_orders import _require, _watch

# Closed list of history reads. Never take an MCP method or projection from the caller.
LOOKUP = {
    "orders": ("inspect_transport_order", "order_id"),
    "dispatch": ("inspect_dispatch_scan", "preview_id"),
    "service": ("inspect_service_acknowledgement", "ticket_ref"),
    "pickups": ("inspect_pickup_acceptance", "ticket_ref"),
    "customer_print": ("query_waybill_print_status", "waybill_no"),
    "driver_print": ("inspect_driver_print_job", "waybill_no"),
    "delivery": ("verify_delivery_evidence", "waybill_no"),
    "archive": ("inspect_receipt_archive", "waybill_no"),
}
_NOTICE = {
    "orders": "仅查原登记进度。打印另按主单号查客户联记录。",
    "dispatch": "只查原预览及批次回执，不生成新预览。跳站等异常须人工核对。",
    "service": "仅查本客户端原催派响应记录，不能据此认定工单完结。",
    "pickups": "仅查本客户端接单记录，不能据此认定已开运单。",
    "customer_print": "只查门店 MCP 客户联记录。入队和平台登记均不能证明出纸。",
    "driver_print": "只查司机申请的签收联队列。入队不能证明出纸。",
    "delivery": "核对关联原图、条码和平台登记。签收、回单登记与归档分开核对。",
    "archive": "仅 archived 表示归档记录与私有存储的原件已回读一致。",
}


def available(client):
    return {kind: carriers for kind, (name, _) in LOOKUP.items()
            if (carriers := [p for p in ("ronghui", "yunda") if client.supports(name, p)])}


def hint(item, permitted):
    kind, platform = item.get("kind"), item.get("platform")
    if kind == "delivery" and item.get("proof") == "signed" and item.get("receipt") == "yes":
        kind = "archive"
    if platform in permitted.get(kind, ()):
        field = LOOKUP[kind][1]
        if item.get(field):
            return {"kind": kind, "platform": platform, field: item[field]}
    return None


def service_result(data, flag):
    expected = {"verified": True, "blocked": False, "not_requested": False, "pending": None, "unknown": None}
    state = data["status"]
    _require(state in expected and data["executed"] is expected[state] and data[flag] is (state == "verified")
             and data["retry_allowed"] is False)
    return {"status": state, flag: data[flag]}


def scan_result(data):
    status = data["status"]
    confirmed = status in {"partial", "verified"}
    _require(status in {"preview", "no_data", "blocked", "pending", "unknown", "verified", "partial"}
             and data["retry_allowed"] is False and data["verified"] is confirmed
             and data["executed"] is (True if confirmed else None if status in {"pending", "unknown"} else False))
    fields = ("target_date", "candidates", "omitted", "verified")
    _require(all(type(data[k]) is int and data[k] >= 0 for k in ("candidates", "omitted")))
    if confirmed:
        counts = ("scanned", "skipped_signed_count", "station_error_count")
        exceptions = data["station_exceptions"]
        _require(all(type(data[k]) is int and data[k] >= 0 for k in counts)
                 and data["candidates"] == sum(data[k] for k in counts) > 0
                 and (status == "partial") == bool(data["station_error_count"] or data["omitted"])
                 and isinstance(exceptions, list) and len(exceptions) == min(50, data["station_error_count"])
                 and all(isinstance(v, str) and re.fullmatch(r"[a-zA-Z0-9]{4,40}", v) for v in exceptions)
                 and data["more_exceptions"] is (data["station_error_count"] > 50))
        fields += counts + ("station_exceptions", "more_exceptions")
    return {"status": status, **{k: data[k] for k in fields}}


def _paper(kind, data):
    status = data["status"]
    _require(data["retry_allowed"] is False and data.get("paper_confirmed") is None)
    if kind == "driver_print":
        _require(data["executed"] is False and status in {"no_linked_job", "read"})
        if status == "no_linked_job":
            return {"status": status, "paper_confirmed": None}
        _require(type(data["reprint"]) is bool and data["print_state"] in {"waiting", "queued", "sending", "failed", "unknown"})
        return {"status": data["print_state"], "reprint": data["reprint"], "paper_confirmed": None}
    _require(status in {"queued", "not_requested", "blocked", "pending", "unknown"}
             and data["platform_log_verified"] is (status == "queued")
             and data["executed"] is (True if status == "queued" else None if status in {"unknown", "pending"} else False)
             and (data["spooler_accepted"] is None or type(data["spooler_accepted"]) is bool)
             and (status != "queued" or data["spooler_accepted"] is True))
    return {k: data[k] for k in ("status", "spooler_accepted", "platform_log_verified", "paper_confirmed")}


def _delivery(data):
    _require(data["executed"] is False and data["status"] in {"read", "no_linked_proof"})
    if data["status"] == "no_linked_proof":
        return {"status": "no_linked_proof"}
    fields = ("proof_state", "platform_signed_scan", "platform_sign_photo_confirmed",
              "platform_delivery_receipt_confirmed", "receipt_required", "uploaded_bytes_match")
    _require(data["original_digests_and_barcodes_checked"] is True and data["uploaded_bytes_match"] is None
             and data["proof_state"] in {"ready", "pilot", "sending", "verify", "review", "checked", "signed", "unknown"}
             and all(type(data[k]) is bool for k in ("platform_signed_scan", "platform_sign_photo_confirmed", "receipt_required"))
             and (type(data["platform_delivery_receipt_confirmed"]) is bool if data["receipt_required"]
                  else data["platform_delivery_receipt_confirmed"] is None))
    return {"status": "read", **{k: data[k] for k in fields}}


def _project(kind, target, data):
    if kind == "orders":
        watch = _watch(data, target)
        return {k: watch[k] for k in ("status", "revision", "waybill_no", "print_executed")}
    if kind in {"service", "pickups"}:
        return service_result(data, "acceptance_verified" if kind == "pickups" else "response_verified")
    if kind == "dispatch":
        return scan_result(data)
    if kind in {"customer_print", "driver_print"}:
        return _paper(kind, data)
    if kind == "delivery":
        return _delivery(data)
    _require(kind == "archive" and data["status"] in {"archived", "incomplete", "ready", "blocked", "unknown"}
             and data["retry_allowed"] is False and (data.get("archive_confirmed") is True) == (data["status"] == "archived")
             and data["executed"] is (True if data["status"] == "archived" else None if data["status"] == "unknown" else False))
    return {"status": data["status"], "archive_confirmed": data.get("archive_confirmed")}


async def check(client, *, kind, platform, **identity):
    name, field = LOOKUP[kind]
    params = {"platform": platform, **identity}
    _require(set(identity) == {field} and platform in available(client).get(kind, ())
             and Draft202012Validator(client.tools[name].inputSchema).is_valid(params))
    output = {**params, "kind": kind, "lookup_only": True, "retry_allowed": False}
    try:
        data = await client.request(name, params, timeout=210)
        return {**output, **_project(kind, params, data), "notice": _NOTICE[kind]}
    except Exception:
        return {**output, "status": "unknown", "notice": "未核实原记录，保留原编号交人工检查，禁止重提。"}
