"""Read-only warehouse evidence and review entrypoint."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from datetime import datetime, timezone


PLUGIN_ID = 'warehouse_tracking_v2'
PLUGIN_VERSION = '1.0.0'
SERVICE_NAME = 'plugin.warehouse_tracking_v2.tracking@1'
_REQUEST_FIELDS = {
    "schema_version",
    "runtime_model",
    "automation_id",
    "plugin_id",
    "plugin_version",
    "entrypoint",
    "target",
    "governance",
    "arguments",
}
_EXPECTED_GOVERNANCE = {
    "effect": "read",
    "operation_type": "read",
    "risk_level": "low",
    "lock_class": "none",
    "evidence": {"required": False, "required_fields": []},
    "postconditions": [],
    "retry": {"safe": True, "max_attempts": 3},
    "harness_allowed": True,
    "broker_effect": "read",
    "approval": {"mode": "project_policy"},
    "idempotency": {"mode": "parameters", "key_fields": []},
    "project_full_auto_allowed": True,
}


def _observed_at() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _meta(*, record_count: int) -> dict[str, object]:
    return {
        "source_system": "warehouse",
        "observed_at": _observed_at(),
        "record_count": record_count,
        "pagination_complete": True,
        "evidence_refs": [],
    }


def _read_request() -> dict[str, object]:
    request = json.load(sys.stdin)
    if not isinstance(request, dict) or set(request) != _REQUEST_FIELDS:
        raise ValueError("service request schema is invalid")
    automation_id = os.environ.get("BOYI_AUTOMATION_ID", "")
    if (
        request.get("schema_version") != 2
        or request.get("runtime_model") != "SERVICE_V2"
        or not automation_id
        or request.get("automation_id") != automation_id
        or request.get("plugin_id") != PLUGIN_ID
        or request.get("plugin_id") != os.environ.get("BOYI_PLUGIN_ID", "")
        or request.get("plugin_version") != PLUGIN_VERSION
        or request.get("plugin_version") != os.environ.get("BOYI_PLUGIN_VERSION", "")
        or request.get("entrypoint") != "console"
        or not isinstance(request.get("arguments"), dict)
    ):
        raise ValueError("service request identity is invalid")
    contribution_id = "inspect"
    expected_target = {
        "service": SERVICE_NAME,
        "operation": "inspect",
        "contribution_id": contribution_id,
        "contribution_kind": str(request.get("entrypoint")),
    }
    target = request.get("target")
    governance = request.get("governance")
    if not isinstance(target, Mapping) or dict(target) != expected_target:
        raise ValueError("service target is invalid")
    if not isinstance(governance, Mapping) or dict(governance) != _EXPECTED_GOVERNANCE:
        raise ValueError("service governance is invalid")
    return request


def main() -> int:
    try:
        request = _read_request()
        from boyi_plugin_sdk import broker_call
        from review import review
        references = []

        def call_tool(name, arguments):
            result = broker_call("tools/call", action=name, role="__system__", arguments=arguments)
            ref = getattr(result, "host_evidence_ref", None)
            if not ref or not isinstance(result, dict):
                raise RuntimeError("MISSING_EVIDENCE")
            references.append(ref)
            return result

        report = review(call_tool, request["arguments"])
        result = {
            "status": "SUCCESS", "data": report, "warnings": [], "error": None,
            "meta": {**_meta(record_count=report["total"]), "evidence_refs": references},
        }
    except (TypeError, ValueError, KeyError, RuntimeError, OSError):
        result = {
            "status": "FAILED", "data": {}, "warnings": [],
            "meta": {**_meta(record_count=0), "pagination_complete": False},
            "error": {"code": "WAREHOUSE_QUERY_INCOMPLETE",
                      "message": "扫码或搬运证据不完整，请检查同步状态、日期与单号，不能据此判断当前位置。"},
        }
    json.dump(result, sys.stdout, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
