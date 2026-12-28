"""Trusted day coordinator. The MCP server alone authorizes and durably reserves each write."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta
import re
from zoneinfo import ZoneInfo

from agent.boyi_mcp import ToolProblem, transport
from scripts import boyi_mcp_day_sources as sources, boyi_mcp_outcomes as outcomes
from scripts.boyi_mcp_orders import PLATFORMS, _require, follow_order
from scripts.boyi_mcp_reports import MAX_ROWS
from shared.transport_review import restrict_next

_IN_DOUBT = frozenset({"pending", "unknown", "printing", "verify_print", "partial"})
_WRITES = frozenset({"orders", "delivery", "service", "dispatch", "pickups", "driver_print"})
_VERIFIED = frozenset({"verified", "queued"})


def _today():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


def _not_started(item, day):
    """Keep the observed state separate from the operation we deliberately did not start."""
    reason = "date_changed" if _today().isoformat() != day else "earlier_result_unverified"
    return {**item, "observed_status": item.get("status"), "status": "not_started",
            "stop_reason": reason, "executed": False, "retry_allowed": False}


def _outstanding(kind, item):
    if item["status"] == "not_started" or (kind == "dispatch" and item["status"] == "preview"):
        return True
    if item["status"] != "read":
        return False
    return item.get("next") in {"sign", "sign_and_archive", "archive", "await_proof", "await_driver_print",
                                "acknowledge", "accept_pickup", "first_copy"}


async def _tracking(client, platform, number):
    target = {"platform": platform, "waybill_no": number}
    if not client.supports("query_tracking", platform):
        return {**target, "status": "not_granted"}
    try:
        result = await client.request("query_tracking", target)
        status, count = result["data_status"], result["scan_count"]
        _require(status in {"ok", "no_data", "no_scans"} and type(count) is int and count == len(result["scans"])
                 and (status == "ok") == (count > 0))
        return {**target, "status": status, "latest_status": result["latest_status"], "scan_count": count}
    except Exception:
        return {**target, "status": "failed"}


def _include_copy(row, actions):
    return (row.get("driver_print_state") not in (None, "none", "queued")
            or "driver_print" in actions and row.get("driver_print_state") is None)


async def _driver_copy(client, row, *, execute, day, stopped=False):
    """An existing driver request is mandatory. Job inspection alone cannot create a print."""
    target = {"platform": "ronghui", "waybill_no": row["waybill_no"]}
    status = row.get("driver_print_state")
    read, write = "inspect_driver_print_job", "process_driver_print_job"
    manual = {**target, "status": "blocked", "executed": False, "next": "check_print",
              "paper_confirmed": None, "retry_allowed": False}
    uncertain = {**manual, "status": "unknown", "executed": None, "next": read}
    if status is None:
        return {**manual, "status": "incomplete"}
    if status in {"sending", "unknown"}:
        return uncertain
    if stopped:
        return _not_started(manual, day)
    if (status != "waiting" or row.get("next") != "await_proof" or row.get("funds") != "zero"
            or row.get("assigned") is not True or row.get("proof") != "no_linked_proof"
            or row.get("complete") is not True):
        return manual
    if not client.supports(read, "ronghui") or (execute and not client.supports(write, "ronghui", write=True)):
        return {**manual, "status": "not_granted"}
    job = await client.request(read, target)
    if job.get("print_state") in {"unknown", "sending"}:
        return uncertain
    ref = job.get("print_ref")
    if (job["status"] != "read" or job.get("print_state") != "waiting" or job.get("executed") is not False
            or job.get("reprint") is not False or not isinstance(ref, str) or not re.fullmatch("[0-9a-f]{64}", ref)
            or job.get("retry_allowed") is not False):
        return manual
    if not execute:
        return {**manual, "status": "read", "next": "await_driver_print"}
    if _today().isoformat() != day:
        return manual
    try:
        result = await client.request(write, {**target, "print_ref": ref}, write=True, timeout=155)
        if result["status"] == "blocked" and result["executed"] is False:
            return manual
        _require(result["status"] == "queued" and result["executed"] is True
                 and result["platform_log_verified"] is True and result["spooler_accepted"] is True
                 and result["paper_confirmed"] is None and result["retry_allowed"] is False)
        return {**target, "status": "queued", "executed": True, "paper_confirmed": None,
                "spooler_accepted": True, "platform_log_verified": True, "retry_allowed": False}
    except Exception:
        return uncertain


async def _driver(client, row, execute, day, stopped):
    target = {"platform": "ronghui", "case_ref": row["case_ref"], "waybill_no": row["waybill_no"]}
    read, write = "inspect_delivery_case", "process_delivery_case"
    if not client.supports(read, "ronghui"):
        return {**target, "status": "not_granted", "executed": False}
    checked = await client.request(read, target, timeout=210)
    _require(checked["executed"] is False)
    checked = {**checked, "next": restrict_next("delivery", checked, checked.get("next"))}
    if not execute or checked["status"] != "read" or checked["next"] not in {"sign", "sign_and_archive", "archive"}:
        return checked
    if stopped or _today().isoformat() != day:
        return _not_started(checked, day)
    if not client.supports(write, "ronghui", write=True):
        return {**checked, "status": "not_granted", "executed": False}
    try:
        result = await client.request(write, target, write=True, timeout=360)
        state = result["status"]
        _require(result["retry_allowed"] is False and state in {"verified", "partial", "unknown", "blocked"}
                 and result["executed"] is (None if state == "unknown" else state != "blocked"))
        if state == "verified":
            _require(result.get("next") == "verified" and result.get("receipt") == checked["receipt"]
                     and restrict_next("delivery", result, "verified") == "verified")
        if state == "partial":
            _require(result["proof"] == "signed" and result["receipt"] == "yes" and result["archive"] == "unknown")
        return result
    except Exception:
        return {**target, "status": "unknown", "executed": None, "next": "inspect_delivery_proof"}


async def _service_action(client, day, row, *, platform, pickup):
    target = {"platform": platform, "ticket_ref": row["ticket_ref"]}
    if pickup:
        read, write, verified = "inspect_pickup_acceptance", "accept_pickup_order", "acceptance_verified"
    else:
        read, write, verified = "inspect_service_acknowledgement", "acknowledge_service_work_order", "response_verified"
    if not (client.supports(read, platform) and client.supports(write, platform, write=True)):
        return {**target, "status": "not_granted", "executed": False}
    previous = await client.request(read, target)
    outcomes.service_result(previous, verified)
    if previous["status"] != "not_requested":
        return previous
    if _today().isoformat() != day:
        return _not_started(previous, day)
    try:
        data = await client.request(write, {**target, "review_ref": row["review_ref"], "day": day,
                                            "page": row["source_page"]}, write=True, timeout=260)
        outcomes.service_result(data, verified)
        _require(data["status"] != "not_requested")
        return data
    except Exception:
        return {**target, "status": "unknown", "executed": None, "next": read}


async def _scan(client, day, execute):
    target = {"platform": "ronghui"}
    preview, inspect, write = "preview_dispatch_scan", "inspect_dispatch_scan", "process_dispatch_scan"
    if not client.supports(preview, "ronghui"):
        return {**target, "status": "not_granted", "executed": False}
    result = await client.request(preview, target)
    _require(result["target_date"] == day and result["executed"] is False and result["retry_allowed"] is False)
    if not execute or result["status"] != "preview":
        return result
    if _today().isoformat() != day:
        return _not_started(result, day)
    if not (client.supports(inspect, "ronghui") and client.supports(write, "ronghui", write=True)):
        return {**result, "status": "not_granted"}
    _require(result["candidates"] > 0 and not result["omitted"])
    target["preview_id"] = result["preview_id"]
    try:
        applied = await client.request(write, target, write=True, timeout=150)
        outcomes.scan_result(applied)
        _require(applied["target_date"] == day and applied["candidates"] == result["candidates"]
                 and applied["status"] not in {"preview", "no_data"})
        return applied
    except Exception:
        return {**target, "status": "unknown", "executed": None, "next": inspect}


async def run_day(private, *, day, platforms=("ronghui", "yunda", "best"), best_numbers=(),
                  actions=(), progress=None):
    """Read today's current units. To perform work, explicitly name the business scopes.

    State is recovered from the server's original reservations on each call. A
    caller may persist the safe progress records as they arrive. An interruption
    or an uncertain result never causes an automatic resubmission.
    """
    try:
        start = date.fromisoformat(day)
        today = _today()
        _require(start.isoformat() == day and timedelta(0) <= today - start <= timedelta(days=2)
                 and isinstance(platforms, (list, tuple)) and platforms
                 and len(set(platforms)) == len(platforms) and set(platforms) <= PLATFORMS
                 and isinstance(actions, (list, tuple)) and set(actions) <= _WRITES
                 and len(set(actions)) == len(actions) and (not actions or today == start)
                 and (not {"delivery", "dispatch", "service", "driver_print"} & set(actions) or "ronghui" in platforms)
                 and (not {"orders", "pickups"}.intersection(actions) or {"ronghui", "yunda"}.intersection(platforms))
                 and isinstance(best_numbers, (tuple, list)) and len(best_numbers) <= 200
                 and (not best_numbers or "best" in platforms))
        explicit = [transport._main_bill("best", number) for number in best_numbers]
        _require(len(set(explicit)) == len(explicit))
    except Exception:
        raise ToolProblem("需要明确且不重复的平台、主单号和操作范围。只处理今日，近三天可查。") from None
    client = sources.Client(private)
    try:
        await client.load()
    except Exception:
        raise ToolProblem("无法取得当前 MCP 授权清单，未发起任何业务操作。") from None

    if "driver_print" in actions and not (client.supports("review_delivery_day", "ronghui")
            and client.supports("inspect_driver_print_job", "ronghui")
            and client.supports("process_driver_print_job", "ronghui", write=True)):
        raise ToolProblem("缺少当日应签清单或签收联首打授权，未发起操作。")

    coverage, events, manual, todo, stopped = [], [], [], [], set()
    history = outcomes.available(client)

    async def record(kind, result):
        item = {**result, "kind": kind}
        lookup = outcomes.hint(item, history)
        if lookup:
            item["recheck"] = lookup
        events.append(item)
        if result.get("status") in _IN_DOUBT or result.get("stop_reason") == "date_changed":
            stopped.add(kind)
        if _outstanding(kind, result):
            todo.append(len(events) - 1)
        elif (result.get("status") not in _VERIFIED | {"ok", "read", "no_scans", "no_data", "preview",
                                                     "cancelled", "cross_checked"}
                or result.get("status") == "no_data" and kind in {"tracking", "receipt"}
                or kind == "receipt" and result.get("audit_state") != "approved"
                or result.get("next") == "review_receipt" and not (
                    kind == "shipping" and result.get("shipment") == "signed" and result.get("receipt") == "yes")
                or result.get("next") in {"human_funds", "human_exception", "human_print",
                                          "verify_funds", "human_service", "verify_delivery", "check_print"}):
            manual.append(len(events) - 1)
        if progress is not None:
            await progress(dict(item))

    async def run(kind, scope, method):
        try:
            result = await method()
        except Exception:
            result = {**scope, "status": "failed", "executed": False}
        await record(kind, result)
        return result

    collected = []
    for platform, category, tool in sources.scopes(platforms):
        if platform == "best" and not client.supports(tool, platform) and explicit:
            continue
        if category == "delivery" and start != today:
            continue
        result = await sources.read_scope(client, platform, day, category, tool)
        coverage.append({k: v for k, v in result.items() if k != "items"})
        collected.append(result)
        if progress is not None:
            await progress({"kind": "coverage", **coverage[-1]})

    # Check the worst-case report size before attempting any writes. Shipping
    # can add both tracking and receipt observations for a single waybill.
    maximum = sum(len(s["items"]) * (3 if s["scope"] == "shipping" else 1) for s in collected)
    maximum += sum(_include_copy(row, actions) for s in collected if s["scope"] == "delivery" for row in s["items"])
    if maximum + len(explicit) + 1 > MAX_ROWS:
        raise ToolProblem("本次清单过大，请按平台分批核对，尚未发起写入。")

    # First observe complete sources. A mutation must never shift a page that
    # still needs reading. Every eventual write is revalidated by the server.
    for source in collected:
        platform, category = source["platform"], source["scope"]
        if source["status"] != "read":
            continue
        for row in reversed(source["items"]):
            if actions and _today() != today:
                stopped.update(actions)
            if category != "registered_orders":
                kind = category if category in {"shipping", "delivery"} else "service"
                row = {**row, "next": restrict_next(kind, row, row.get("next"))}
            if category == "shipping":
                number = row["waybill_no"]
                target = {"platform": platform, "waybill_no": number}
                if platform == "best" and type(row.get("parcel_count")) is int:
                    target["parcel_count"] = row["parcel_count"]
                await record("shipping", {**target, "status": "read", "next": row["next"],
                                          "funds": row.get("funds", "unknown"), "shipment": row["shipment"],
                                          "receipt": row["receipt"]})
                if row["shipment"] in {"pending", "in_transit", "signed"}:
                    await record("tracking", await _tracking(client, platform, number))
                if row["shipment"] == "signed" and row["receipt"] == "yes":
                    checked = await sources.receipt(client, platform, number, day, today.isoformat())
                    await record("receipt", {**target, **checked})
            elif category == "registered_orders":
                if ("orders" not in actions or "orders" in stopped
                        or row["status"] not in {"waiting", "linked", "printing", "verify_print"}):
                    observed = {**row, "observed_only": True}
                    if "orders" in actions and "orders" in stopped and row["status"] in {"waiting", "linked"}:
                        observed = _not_started(observed, day)
                    await record("orders", observed)
                    continue
                target = {"platform": platform, "order_id": row["order_id"]}
                if not client.supports("follow_transport_order", platform, write=True):
                    await record("orders", {**target, "status": "not_granted"})
                else:
                    await run("orders", target, lambda: follow_order(
                        client, **target, first_copy=client.supports("resume_order_print", platform, write=True)))
            elif category == "delivery":
                if _include_copy(row, actions):
                    await run("driver_print", {"platform": platform, "waybill_no": row["waybill_no"]},
                              lambda: _driver_copy(client, row, day=day,
                                                   execute="driver_print" in actions, stopped="driver_print" in stopped))
                if row["next"] == "inspect_delivery":
                    await run(category, row, lambda: _driver(client, row, category in actions, day, category in stopped))
                else:
                    await record(category, {**row, "status": "read"})
            else:
                pickup = (platform, category) in {("ronghui", "orders"), ("yunda", "transfers")}
                group = "pickups" if pickup else "service"
                candidate = pickup or (category == "work_response" and platform == "ronghui")
                action = "accept_pickup" if pickup else "acknowledge"
                requested = candidate and row.get("ready") is True and row["next"] == action and group in actions
                if requested and group in stopped:
                    await record(group, _not_started({**row, "platform": platform, "category": category,
                                                      "status": "read"}, day))
                elif requested:
                    await run(group, {"platform": platform, "ticket_ref": row["ticket_ref"]},
                              lambda: _service_action(client, day, row, platform=platform, pickup=pickup))
                else:
                    await record(group, {**row, "platform": platform, "category": category, "status": "read"})
    if "best" in platforms:
        if not any(row["platform"] == "best" for row in coverage):
            coverage.append({"platform": "best", "scope": "shipping", "status": "explicit_numbers_only",
                             "source_total": None, "selected": len(explicit)})
            if progress is not None:
                await progress({"kind": "coverage", **coverage[-1]})
        checked = {row.get("waybill_no") for row in events if row.get("platform") == "best" and row["kind"] == "tracking"}
        for number in explicit:
            if number not in checked:
                await record("tracking", await _tracking(client, "best", number))
    if "ronghui" in platforms and start == today:
        if "dispatch" in actions and _today() != today:
            await record("dispatch", _not_started({"platform": "ronghui", "target_date": day}, day))
        else:
            await run("dispatch", {"platform": "ronghui"}, lambda: _scan(client, day, "dispatch" in actions))
    incomplete = (any(row["status"] not in {"read", "no_data"} for row in coverage)
                  or any(row["status"] in {"failed", "not_granted", "incomplete"} for row in events))
    counters = dict(Counter(item["status"] for item in events))
    return {"day": day, "status": "partial" if incomplete or stopped else "review" if manual or todo else "checked",
            "coverage": coverage, "operations": events, "manual_indices": manual, "todo_indices": todo,
            "stopped": sorted(stopped),
            "operation_counts": counters, "price_accepted": False, "issued_by_agent": False, "retry_allowed": False}
