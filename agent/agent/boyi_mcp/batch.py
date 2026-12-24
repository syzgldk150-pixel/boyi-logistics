"""Bounded private MCP calls. Every item uses an existing single-bill adapter."""
from __future__ import annotations

import asyncio
import re
from time import monotonic

from agent.boyi_mcp import ToolProblem
from shared.async_work import drain_future
from shared.redaction import redact_text

# Keep the surface closed even when new single-bill tools are added.
WRITE_STATUS = {"print_waybill_once": "query_waybill_print_status",
                "process_delivery_proof": "inspect_delivery_proof"}
SINGLE = {f"batch_{tool}": tool for tool in ("query_tracking", *WRITE_STATUS.values(), *WRITE_STATUS)}
NAMES = frozenset(SINGLE)
WRITES = frozenset(name for name, single in SINGLE.items() if single in WRITE_STATUS)
_BATCH_SECONDS = 70
_READ_SECONDS = 15
_WRITE_SECONDS = 60
_WRITE_RESERVE = 15


def requires(name):
    single = SINGLE[name]
    return {single, WRITE_STATUS[single]} if single in WRITE_STATUS else {single}


def declarations(singles, enabled, grants):
    """Only derive schemas from single tools already available to this identity."""
    specs = {spec["name"]: spec for spec in singles if spec["name"] in enabled}
    for name, single in SINGLE.items():
        if name not in grants or not requires(name) <= specs.keys():
            continue
        spec = specs[single]
        fields = spec["inputSchema"]["properties"]
        item = {key: value for key, value in fields.items() if key != "platform"}
        limit = 5 if name in WRITES else 10
        yield {"name": name, "description": (
            f"同一平台最多 {limit} 票，单号不得重复。逐票执行，结果不明即停，禁止重放整批。"
            + spec["description"]
        ), "inputSchema": {
            "type": "object", "additionalProperties": False, "required": ["platform", "items"],
            "properties": {"platform": fields["platform"], "items": {
                "type": "array", "minItems": 1, "maxItems": limit,
                "items": {"type": "object", "additionalProperties": False,
                          "required": list(item), "properties": item},
            }},
        }}


def _prepare(single, arguments):
    # The full closed JSON schema was checked by the server. Check the adapter's
    # stricter provider/child rules for *all* rows before any external operation.
    from agent.boyi_mcp import queries

    platform = arguments["platform"]
    jobs, numbers, refs = [], set(), set()
    for item in arguments["items"]:
        ticket = {"platform": platform, "waybill_no": item["waybill_no"]}
        if single == "query_tracking":
            number = queries._params(single, ticket)["tracking_number"]
        else:
            number = queries._params("inspect_print_label", ticket)["waybill_no"]
        if number in numbers:
            raise ToolProblem("同批运单号不能重复。")
        numbers.add(number)
        if single == "process_delivery_proof":
            from agent.boyi_mcp import delivery

            ref = item["proof_ref"]
            if not re.fullmatch(delivery._REF, ref) or ref in refs:
                raise ToolProblem("每票都需要独立有效的司机凭证引用。")
            refs.add(ref)
            ticket["proof_ref"] = ref
        jobs.append({**ticket, "waybill_no": number})
    return jobs


def _failed(write):
    if write:
        return {"status": "unknown", "executed": None, "retry_allowed": False,
                "message": "结果不明，只能按单号查状态并人工核实，禁止重提。"}
    return {"status": "read_failed", "executed": False, "message": "查询失败，未取得可信结果。"}


async def execute(name, arguments, *, authorize, invoke):
    single = SINGLE[name]
    jobs = _prepare(single, arguments)
    write = name in WRITES
    reserve = _WRITE_RESERVE if write else 0
    deadline = monotonic() + _BATCH_SECONDS
    results, stop = [], None
    for job in jobs:
        remaining = deadline - monotonic()
        if remaining <= reserve:
            stop = "budget"
            break
        try:
            authorized = await asyncio.wait_for(authorize(), timeout=min(5, remaining))
        except Exception:
            authorized = False
        if not authorized:
            stop = "authorization_unavailable"
            break
        remaining = deadline - monotonic()
        if remaining <= reserve:
            stop = "budget"
            break
        timeout = min(_WRITE_SECONDS if write else _READ_SECONDS, remaining)
        try:
            operation = invoke(single, job)
            if write:
                # Deadline and client cancellation stop the batch, but never
                # detach a write from its locks, verification or slot admission.
                operation = drain_future(asyncio.create_task(operation))
            row = await asyncio.wait_for(operation, timeout=timeout)
            if any(row.get(key, job[key]) != job[key] for key in ("platform", "waybill_no")):
                row = _failed(write)
            elif single == "query_tracking":
                row = {**row, "status": "read"}
            elif write and row.get("status") not in ("queued", "verified", "blocked", "pending", "unknown"):
                row = _failed(True)
        except ToolProblem as exc:
            row = {"status": "blocked" if write else "read_failed", "executed": False,
                   "message": redact_text(str(exc))[:180]}
        except Exception:
            row = _failed(write)
        results.append({**row, "waybill_no": job["waybill_no"]})
        if row["status"] in ("unknown", "pending") or row.get("proof_state") in ("unknown", "sending", "verify"):
            stop = "outcome_unknown"
            break
    attempted = len(results)
    partial = any(row["status"] in ("blocked", "read_failed") for row in results)
    results.extend({"waybill_no": job["waybill_no"], "status": "not_started", "executed": False}
                   for job in jobs[attempted:])
    return {"platform": arguments["platform"], "operation": single,
            "status": "stopped" if stop else "partial" if partial else "completed",
            "total": len(jobs), "attempted": attempted, "stop_reason": stop,
            "retry_allowed": False, "results": results}
