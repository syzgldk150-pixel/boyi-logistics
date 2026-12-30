"""Host input contracts for business adapters without a registered ToolRegistry schema.

These are the JSON shapes at the signed call boundary. Each platform adapter
still checks its own supported combinations, date windows and account scope.
"""
from __future__ import annotations

from collections.abc import Mapping

from shared.platform_reports import INPUT as REPORT_INPUT, OPERATION as REPORT_OPERATION

_TEXT = {"type": "string"}
_NUMBER_OR_TEXT = {"type": ["integer", "string"]}
_CODES = {"type": "array", "items": _TEXT}
_BOOLEAN = {"type": "boolean"}


def _shape(fields, required=(), **specific):
    return {
        "type": "object", "additionalProperties": False,
        "properties": {name: specific.get(name, _TEXT) for name in sorted(fields)},
        "required": list(required),
    }


RECEIPT_KEYS = frozenset({
    "platform", "direction", "date_from", "date_to", "q", "receipt_status", "date_type",
    "code_type", "page", "page_size", "audit_status", "photo_status", "exact_waybill_no",
})
_COMMON_BILL_KEYS = frozenset({"platform", "account_id", "action", "start", "end", "page", "page_size"})
BEST_BILL_KEYS = _COMMON_BILL_KEYS
RONGHUI_BILL_KEYS = _COMMON_BILL_KEYS | {"date_type", "center_code", "site_code", "balance_type"}
YUNDA_BILL_KEYS = _COMMON_BILL_KEYS | {"filters", "waybills"}
WAYBILL_QUERY_KEYS = frozenset({"source", "date_from", "date_to", "waybill_no", "force_refresh"})
_PRINT = ("platform", "waybill_no", "account_id", "open_date")
_PHOTOS = ("platform", "waybill_no")
_BILL_KEYS = RONGHUI_BILL_KEYS | YUNDA_BILL_KEYS
_INPUTS = {
    REPORT_OPERATION: REPORT_INPUT,
    "receipts-query": _shape(RECEIPT_KEYS, ("date_from", "date_to"), page=_NUMBER_OR_TEXT, page_size=_NUMBER_OR_TEXT),
    "receipt-attachment-image": _shape(("source_url",), ("source_url",)),
    "waybill-photos": _shape(_PHOTOS, _PHOTOS),
    "platform-waybill-print": _shape(_PRINT, _PRINT),
    "platform-waybill-print-log": _shape(_PRINT, _PRINT),
    "platform-prepay-bills": _shape(
        _BILL_KEYS, ("platform", "account_id", "action"), filters={"type": "object"}, waybills=_CODES,
        **{key: _NUMBER_OR_TEXT for key in _BILL_KEYS - {"filters", "waybills"}},
    ),
    "xinxiang-reconciliation": _shape(("target_date",), ("target_date",)),
    "delivery-bill-settlements": _shape(
        ("account_id", "codes", "method_check_codes"), ("account_id", "codes"),
        codes=_CODES, method_check_codes=_CODES,
    ),
    "delivery-bill-balance-types": _shape(("account_id",), ("account_id",)),
    "finance-paper-read": _shape(("engine", "image"), engine={"enum":["qwen","paddle"]},
                                 image={"type":"string","maxLength":11184812}),
    "finance-shipping-day": _shape(
        ("source", "day", "account"), ("source",), source={"enum": ["ronghui", "yunda", "best"]}),
    "send-waybills-query": _shape(WAYBILL_QUERY_KEYS, force_refresh=_BOOLEAN),
}


def inputs_for(registry, operation: str, *, is_tms_read: bool = False):
    if operation in _INPUTS:
        return _INPUTS[operation]
    if is_tms_read:
        key = "tms_query"
    elif operation == "receipts-audit":
        key = "receipts_audit"
    elif operation.startswith("customer-service-"):
        key = "customer_service_problem_" + operation.removeprefix("customer-service-").replace("-", "_")
    else:
        return None
    # A registry can be absent in an offline fixture. Actual dispatch still
    # requires the registry and checks its live role and enabled state.
    lookup = getattr(registry, "get_tool", None)
    registered = lookup(key) if callable(lookup) else None
    schema = registered.get("input_schema") if isinstance(registered, Mapping) else None
    if not isinstance(schema, dict):
        return None
    if is_tms_read:
        # The endpoint is chosen by the host. Only its params belong to the caller.
        return schema["properties"]["params"]
    return schema
