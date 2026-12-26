"""Ronghui send scans. Each formal run consumes exactly one bound preview."""
from __future__ import annotations

from datetime import datetime, timezone
import re
from zoneinfo import ZoneInfo

from agent.boyi_mcp import ToolProblem, plugin_gate, queries
from agent.orchestration.scan_preview_binding import SCAN_PREVIEW_TTL, _validate_preview_evidence
from shared.automation_project_authorization import canonical_sha256
from shared.plugin_invocation_repository import ACTIVE_INVOCATION_STATUSES

PREVIEW = "preview_dispatch_scan"
STATUS = "inspect_dispatch_scan"
WRITE = "process_dispatch_scan"
NAMES = frozenset({PREVIEW, STATUS, WRITE})
_REFERENCE = {"type": "string", "pattern": "^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
              "minLength": 36, "maxLength": 36}
TOOL_ROUTES = {PREVIEW: plugin_gate.PREVIEW, STATUS: plugin_gate.PREVIEW, WRITE: plugin_gate.DISPATCH}
TOOLS = [
    queries._tool(PREVIEW, "只读预览当前已授权融辉扫描实例的发件批次。不接受指定账号或替换条码。"),
    queries._tool(STATUS, "按同一客户端的预览编号查询发件扫描执行及原站回读状态。不会提交。",
                  preview_id=_REFERENCE),
    queries._tool(WRITE, "执行已授权实例本日发件扫描。仅限直接执行权限与全自动实例，整批按本次预览提交，"
                  "重新核对来源并逐单回读。仅使用本客户端的有效 preview_id，跳站异常交人工，结果不明只查状态。",
                  preview_id=_REFERENCE),
]
for spec in TOOLS:
    spec["inputSchema"]["properties"]["platform"]["enum"] = ["ronghui"]


def _today():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()


def _require(test):
    if not test:
        raise ToolProblem("未能核实扫描预览、来源或批次，请在原执行记录中检查。")


def _data(row, preview):
    result = row.get("result_json")
    _require(row.get("status") == "COMPLETED" and not row.get("error_code")
             and isinstance(result, dict) and result.get("status") == "SUCCESS" and not result.get("error")
             and row["arguments_json"].get("dry_run") is preview)
    data, meta = result["data"], result["meta"]
    _require(data["dry_run"] is preview and data["phase"] == ("preview" if preview else "formal")
             and meta["write_outcome"] == ("NOT_APPLIED" if preview else "WRITE_VERIFIED")
             and meta["pagination_complete"] is True and meta["evidence_refs"] and meta["postconditions"]["0"] is True
             and data["evidence"]["outcome"] == ("READ_ONLY" if preview else "WRITE_VERIFIED")
             and data["evidence"]["pagination_complete"] is True)
    return data


def _project(preview):
    data = _data(preview, True)
    evidence = _validate_preview_evidence(data["preview_evidence"])
    _require(not preview.get("preview_invocation_id") and data["target_date"] == evidence["target_date"]
             and type(data["omitted_items"]) is int and data["omitted_items"] >= 0
             and data["truncated"] is (data["omitted_items"] != 0)
             and data["scheduled_items"] == evidence["selection_count"]
             and data["batches"] == evidence["batch_count"])
    observed = datetime.fromisoformat(evidence["observed_at"].replace("Z", "+00:00"))
    _require(observed.tzinfo and observed == datetime.fromisoformat(
        preview["result_json"]["meta"]["observed_at"].replace("Z", "+00:00")))
    return {"platform": "ronghui", "preview_id": preview["invocation_id"], "target_date": evidence["target_date"],
            "expires_at": (observed + SCAN_PREVIEW_TTL).isoformat(),
            "candidates": evidence["selection_count"], "batches": evidence["batch_count"],
            "omitted": data["omitted_items"], "retry_allowed": False}


def _outcome(summary, row):
    unknown = {**summary, "status": "unknown", "executed": None, "verified": False}
    if row.get("status") in ACTIVE_INVOCATION_STATUSES:
        return {**unknown, "status": "pending"}
    try:
        data = _data(row, False)
        binding = row["arguments_json"]["_scan_preview_binding"]
        counts = {k: data[k] for k in ("scanned", "skipped_signed_count", "station_error_count")}
        _require(binding["preview_invocation_id"] == summary["preview_id"] == row.get("preview_invocation_id")
                 and summary["target_date"] == data["target_date"]
                 and summary["batches"] == data["batches"] and summary["omitted"] == data["omitted_items"]
                 and all(type(v) is int and v >= 0 for v in counts.values())
                 and summary["candidates"] == sum(counts.values()) == data["scheduled_items"]
                 and len(data["skipped_signed_codes"]) == counts["skipped_signed_count"]
                 and len(data["station_errors"]) == counts["station_error_count"]
                 and data["evidence"]["execution_result"] == "snapshot_and_batches_verified")
        failed = [item["bill_code"] for item in data["station_errors"]]
        _require(all(isinstance(code, str) and re.fullmatch(r"[a-zA-Z0-9]{4,40}", code) for code in failed))
        return {**summary, **counts, "status": "partial" if failed or summary["omitted"] else "verified",
                "station_exceptions": failed[:50], "more_exceptions": len(failed) > 50,
                "verified": True, "executed": True}
    except (KeyError, TypeError, ValueError):
        return unknown


async def execute(name, args, bridge):
    if args["platform"] != "ronghui" or name not in NAMES:
        raise ToolProblem("仅支持融辉已授权发件扫描。")
    if name == PREVIEW:
        receipt = await bridge.invoke(plugin_gate.PREVIEW)
        if receipt.get("running"):
            raise ToolProblem("扫描预览尚未生成，请稍后查看原记录。")
        preview_id = receipt["invocation_id"]
    else:
        preview_id = args["preview_id"]
    preview = await bridge.record(plugin_gate.PREVIEW, preview_id)
    summary = _project(preview)
    consumed = preview.get("preview_consumed_by")
    if consumed:
        # Never re-submit on a lost response, an expired preview, or a second client call.
        formal = await bridge.record(plugin_gate.PREVIEW, consumed)
        return _outcome(summary, formal)
    ready = bool(summary["candidates"] and summary["target_date"] == _today() and not summary["omitted"]
                 and datetime.now(timezone.utc) < datetime.fromisoformat(summary["expires_at"]))
    if name != WRITE or not ready:
        return {**summary, "status": "preview" if ready else "blocked" if summary["candidates"] else "no_data",
                "executed": False, "verified": False}
    try:
        await bridge.invoke(plugin_gate.DISPATCH, preview=preview_id,
                            request_id=canonical_sha256([WRITE, preview_id]), timeout=115)
        current = await bridge.record(plugin_gate.PREVIEW, preview_id)
        _require(current.get("preview_consumed_by"))
        formal = await bridge.record(plugin_gate.PREVIEW, current["preview_consumed_by"])
        return _outcome(summary, formal)
    except ToolProblem:
        # An admitted request can lose its acknowledgement. Inspect the
        # original preview before distinguishing a denial from an unknown write.
        try:
            current = await bridge.record(plugin_gate.PREVIEW, preview_id)
            if not current.get("preview_consumed_by"):
                return {**summary, "status": "blocked", "executed": False, "verified": False}
        except Exception:
            pass
        return {**summary, "status": "unknown", "executed": None, "verified": False}
    except Exception:
        return {**summary, "status": "unknown", "executed": None, "verified": False}
