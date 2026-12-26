"""Public argument and result schemas for the two internal warehouse reads."""
from __future__ import annotations

from shared.warehouse_store import PAGE_SIZE

WAREHOUSE_SERVICE = "connector.boyi.warehouse@1"
OPERATIONS = {"scan_times": "warehouse-scan-times", "events": "warehouse-events"}
_TEXT = {"type": "string", "maxLength": 191}
_CODE = {"type": "string", "pattern": "^[A-Za-z0-9]{6,32}$"}
_COUNT = {"type": "integer", "minimum": 0, "maximum": 9223372036854775807}
_NULLABLE = {"oneOf": [_TEXT, {"type": "null"}]}


def _object(properties, *, optional=()):
    return {"type": "object", "additionalProperties": False, "properties": properties,
            "required": [key for key in properties if key not in optional]}


def _array(items, maximum):
    return {"type": "array", "maxItems": maximum, "items": items}


_SCAN = _object({key: _TEXT for key in ("snapshot_date", "raw_code", "code_type", "main_tracking", "destination", "scanned_at")})
_EVENT = _object({
    "event_id": _TEXT, "track_id": _TEXT, "observed_at": _TEXT, "camera": {"type": "integer", "minimum": 1, "maximum": 7},
    "kind": _TEXT, "zone_candidates": _array(_TEXT, 8), "link_type": _TEXT, "code": _NULLABLE,
    "pallet_id": _NULLABLE, "evidence_ref": _TEXT,
}, optional=("evidence_ref",))
INPUTS = {
    "warehouse-scan-times": _object({"code": _CODE}),
    "warehouse-events": _object({
        "day": {"type": "string", "maxLength": 10}, "codes": _array(_CODE, 501),
        "after": _COUNT, "revision": _COUNT, "as_of": {"type": "string", "maxLength": 32},
    }, optional=("as_of",)),
}
OUTPUTS = {
    "warehouse-scan-times": _object({"code": _TEXT, "main_tracking": _TEXT, "lookback_days": _COUNT, "rows": _array(_SCAN, 500)}),
    "warehouse-events": _object({
        "events": _array(_EVENT, PAGE_SIZE), "scans": _array(_SCAN, 2000),
        "as_of": _TEXT, "last_contact": _NULLABLE, "next_cursor": _COUNT,
        "revision": _COUNT, "has_more": {"type": "boolean"},
    }),
}
