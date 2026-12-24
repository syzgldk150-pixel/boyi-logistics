"""Explicit multi-carrier verification. No model, implicit platform fallback or write tools."""
from __future__ import annotations

import asyncio
from time import monotonic

from jsonschema import Draft202012Validator

from agent.boyi_mcp import ToolProblem, queries

NAME = "run_transport_checks"
TRACK = "query_tracking"
RECEIPT = "query_receipts"
OPTIONAL = ("query_delivery_photos", RECEIPT, "inspect_print_label", "inspect_delivery_scans", "verify_delivery_evidence")
_MAX_SECONDS = 70
_MAX_STEPS = 15


def declaration(catalog: dict) -> dict:
    """Render only the platform/action pairs visible to this particular client."""
    choices = []
    for platform in catalog[TRACK].inputSchema["properties"]["platform"]["enum"]:
        options = [name for name in OPTIONAL if name in catalog
                   and platform in catalog[name].inputSchema["properties"]["platform"]["enum"]]
        fields = {"platform": {"type": "string", "const": platform},
                  "waybill_no": catalog[TRACK].inputSchema["properties"]["waybill_no"]}
        if options:
            fields["checks"] = {"type": "array", "uniqueItems": True, "minItems": 1,
                                "maxItems": len(options), "items": {"type": "string", "enum": options}}
        if RECEIPT in options:
            schema = catalog[RECEIPT].inputSchema["properties"]
            fields["receipt"] = {"type": "object", "additionalProperties": False,
                                 "required": ["direction", "date_from", "date_to"],
                                 "properties": {key: schema[key] for key in ("date_from", "date_to", "direction")}}
        choices.append({"type": "object", "additionalProperties": False,
                        "properties": fields, "required": ["platform", "waybill_no"]})
    return {"name": NAME, "description": (
        "跨平台逐票查验，最多 8 票、共 15 步。每票必查指定平台轨迹。checks 可追加授权的只读核验，"
        "query_receipts 必须同时给 receipt 方向及日期（最多 7 天）。单票失败停止该票，撤权或预算耗尽停止整批。"
        "不跨平台猜查，不打印、不签收、不修改。逐步核对 status，completed 仅表示查询结束。"),
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["items"],
                        "properties": {"items": {"type": "array", "minItems": 1, "maxItems": 8,
                                                 "items": {"oneOf": choices}}}}}


def _prepare(items, catalog):
    # Validate the whole plan before spending even one upstream request.
    plans, seen = [], set()
    for item in items:
        platform, number = item["platform"], item["waybill_no"].upper()
        key = (platform, number)
        if key in seen:
            raise ToolProblem("同平台有重复单号，请合并该票的核验项。")
        seen.add(key)
        checks = item.get("checks", [])
        if (RECEIPT in checks) != ("receipt" in item):
            raise ToolProblem("回单检查和对应方向、日期必须一起提供。")
        steps = []
        for name in (TRACK, *checks):
            args = {"platform": platform, "waybill_no": number}
            if name == RECEIPT:
                args.update(item["receipt"])
            if (name not in (TRACK, *OPTIONAL) or name not in catalog
                    or not Draft202012Validator(catalog[name].inputSchema).is_valid(args)):
                raise ToolProblem("存在未授权或参数无效的步骤。")
            if name in (TRACK, RECEIPT, "query_delivery_photos", "inspect_print_label"):
                queries._params(name, args)
            steps.append((name, args))
        plans.append((platform, number, steps))
    if sum(len(steps) for _, _, steps in plans) > _MAX_STEPS:
        raise ToolProblem("核验合计超过 15 步，请拆分后查询。")
    return plans


async def execute(arguments, catalog, *, authorize, invoke):
    plans = _prepare(arguments["items"], catalog)
    deadline = monotonic() + _MAX_SECONDS
    results = []
    stopped = None
    attempted = failed = 0
    for platform, number, steps in plans:
        blocked = None
        rows = []
        for name, args in steps:
            row = {"tool": name, "status": "not_started"}
            rows.append(row)
            if not stopped and not blocked:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    stopped = "budget"
                else:
                    try:
                        authorized = await asyncio.wait_for(authorize(name), timeout=min(remaining, 5))
                    except Exception:
                        authorized = False
                    if not authorized:
                        stopped = "authorization_unavailable"
                    elif monotonic() >= deadline:
                        stopped = "budget"
            if stopped or blocked:
                row["reason"] = stopped or blocked
                continue
            attempted += 1
            try:
                payload = await asyncio.wait_for(invoke(name, args), timeout=min(deadline - monotonic(), 15))
                if (payload.get("platform"), payload.get("waybill_no")) != (platform, number):
                    raise ToolProblem("平台或单号不匹配，未采用该结果。")
                if (name in {"inspect_delivery_scans", "verify_delivery_evidence"}
                        and (payload.get("status") not in {"read", "no_linked_proof"}
                             or payload.get("executed") is not False)):
                    raise ToolProblem("门店核验未返回可确认的只读状态。")
                row.update(status="read", data=payload)
                absent = payload.get("data_status") == "no_data" or payload.get("status") == "no_linked_proof"
                if absent or payload.get("data_status") == "partial" or payload.get("complete") is False:
                    blocked = "no_data" if absent else "incomplete"
                    row["status"] = blocked
            except ToolProblem as exc:
                blocked = "read_failed"
                row.update(status=blocked, message=str(exc)[:160])
            except Exception:
                blocked = "read_failed"
                row.update(status=blocked, message="查询失败或超时，未取得可核实的结果。")
            if blocked:
                failed += 1
        results.append({"platform": platform, "waybill_no": number, "steps": rows})
    return {"status": "stopped" if stopped else "partial" if failed else "completed",
            "stop_reason": stopped, "total": len(plans), "attempted_steps": attempted,
            "results": results, "writes": 0}
