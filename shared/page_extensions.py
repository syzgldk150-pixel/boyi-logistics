"""Approved page identities shared by Console/Agent and the V2 manifest compiler."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date
import re
from types import MappingProxyType

# Only existing business surfaces. No paths, scripts or HTML from a plugin.
PAGE_PATHS = MappingProxyType({
    "overview": "/", "waybill_entry": "/ocr", "waybill_query": "/waybills",
    "line_waybills": "/line-waybills", "tracking": "/tracking", "receipts": "/receipts",
    "driver_delivery": "/dispatch/drivers", "ai_service": "/modules/ai-service",
    "customer_service": "/modules/customer-service", "complaints": "/modules/customer-service/complaints",
    "finance_books": "/modules/finance/books", "finance": "/modules/finance",
    "finance_orders": "/modules/finance/orders", "finance_cashier": "/modules/finance/cashier",
    "finance_funds": "/modules/finance/funds", "finance_payroll": "/modules/finance/payroll",
    "finance_assets": "/modules/finance/assets", "finance_ronghui_bills": "/modules/finance/ronghui-bills",
    "finance_yunda_bills": "/modules/finance/yunda-bills", "finance_xinxiang": "/modules/finance/xinxiang",
    "finance_best_bills": "/modules/finance/best-bills", "finance_delivery_bills": "/modules/finance/delivery-bills",
    "dispatch": "/dispatch", "line_haul": "/line-haul-contacts", "automations": "/automations",
    "warehouse_monitor": "/warehouse-monitor", "harness": "/harness", "handbook": "/handbook",
})
HANDLE = re.compile(r"[a-f0-9]{64}")
_PATH_OPERATION = re.compile(r"page-(list|open)-([a-z_]+)")
_ENDPOINT = re.compile(r"/page-extensions/([a-z_]+)(/open)?")
WAREHOUSE_INPUT = {
    "type": "object", "additionalProperties": False,
    "properties": {"code": {"type": "string", "maxLength": 32}, "day": {"type": "string", "maxLength": 10}},
    "required": ["code", "day"],
}


def page_for_operation(operation: str) -> str | None:
    match = _PATH_OPERATION.fullmatch(operation)
    return match[2] if match and match[2] in PAGE_PATHS else None


def page_for_path(method: str, path: str) -> str | None:
    match = _ENDPOINT.fullmatch(path)
    if not match or match[1] not in PAGE_PATHS:
        return None
    return match[1] if method.upper() == ("POST" if match[2] else "GET") else None


def checked_mount(value, *, effect: str, inputs: dict | None, preview: bool) -> dict[str, str]:
    if (not isinstance(value, Mapping) or set(value) != {"page", "kind", "view"}
            or not all(isinstance(item, str) for item in value.values())
            or value["page"] not in PAGE_PATHS or value["kind"] not in {"button", "tab"}
            or value["view"] not in {"summary", "warehouse", "automation"}):
        raise ValueError("invalid page mount")
    if value["view"] == "automation":
        if value["kind"] != "button":
            raise ValueError("automation confirmation must open from a button")
    else:
        if effect not in {"read", "compute"} or preview:
            raise ValueError("a page mount cannot bypass a preview or write confirmation")
        if value["view"] == "warehouse":
            if value["page"] != "warehouse_monitor" or inputs != WAREHOUSE_INPUT:
                raise ValueError("invalid warehouse input fields")
        elif inputs is not None and inputs["properties"]:
            raise ValueError("open input forms through automation")
    return dict(value)


def checked_inputs(view: str, raw: object) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ValueError("invalid page input")
    if view != "warehouse":
        if raw:
            raise ValueError("this page tool takes no arguments")
        return {}
    if set(raw) != {"code", "day"} or not all(isinstance(i, str) for i in raw.values()):
        raise ValueError("invalid tracking input")
    code, day = raw["code"].strip().upper(), raw["day"]
    if code and not re.fullmatch("[A-Z0-9]{6,32}", code):
        raise ValueError("invalid tracking number")
    if day and (len(day) != 10 or date.fromisoformat(day).isoformat() != day):
        raise ValueError("invalid tracking date")
    if not code and not day:
        raise ValueError("tracking date or number required")
    return {"code": code, "day": day}
