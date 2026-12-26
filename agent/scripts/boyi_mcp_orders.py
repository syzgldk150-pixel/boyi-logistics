"""Trusted client workflows on initialized MCP sessions. No HTTP, credentials or order submission."""
from __future__ import annotations

import asyncio
from collections import Counter
from decimal import Decimal
import math
from uuid import UUID

from jsonschema import Draft202012Validator

from agent.boyi_mcp import ToolProblem, transport
from agent.boyi_mcp.quote_results import PROVIDERS, compare_estimates, parse_decimal
from scripts import boyi_mcp_client, boyi_mcp_forms, boyi_mcp_intake

PLATFORMS = frozenset(PROVIDERS)
_FORM = "prepare_form_transfer"
_FLAGS = {"submitted": False, "issued_by_agent": False, "price_accepted": False, "retry_allowed": False}


def _require(ok):
    if not ok:
        raise ToolProblem("未核实当前订单或操作结果，请核对原记录。")


async def current_tools(private):
    current = await asyncio.wait_for(private.list_tools(), 15)
    _require(not current.nextCursor and len({tool.name for tool in current.tools}) == len(current.tools))
    return {tool.name: tool for tool in current.tools}


def supports(tools, name, platform, *, write=False):
    spec = tools.get(name)
    if spec is None or spec.annotations is None or spec.annotations.readOnlyHint is not (not write):
        return False
    return platform in spec.inputSchema.get("properties", {}).get("platform", {}).get("enum", ())


def form_platforms(tools):
    permitted = {p for p in ("ronghui", "yunda") if supports(tools, "register_transport_order", p, write=True)
                 and supports(tools, "inspect_transport_order", p) and supports(tools, "follow_transport_order", p, write=True)}
    if supports(tools, "verify_best_issued_order", "best"):
        permitted.add("best")
    return permitted


def _target(platform, order_id, *, quote_only=False):
    try:
        value = UUID(order_id)
    except (ValueError, AttributeError, TypeError):
        raise ToolProblem("需要本机生成且本票唯一的 UUID v4。") from None
    _require(value.version == 4 and str(value) == order_id and (platform in PLATFORMS or quote_only and platform is None))
    return {"platform": platform, "order_id": order_id}


async def _call(session, name, parameters, *, timeout=125):
    # Never retry on a lost reply, including an MCP transport error after a write.
    try:
        reply = await asyncio.wait_for(session.call_tool(name, parameters), timeout)
        _require(not reply.isError and isinstance(reply.structuredContent, dict))
        return reply.structuredContent
    except Exception:
        raise ToolProblem("未收到可核验的 MCP 结果，请核对授权及原记录。") from None


async def _intake(local, platform, message):
    params = {"message": message, **({"platform": platform} if platform is not None else {})}
    expected = boyi_mcp_intake.parse(params)
    draft = expected.pop("_customer_draft")
    reply = await asyncio.wait_for(local.call_tool(boyi_mcp_intake.NAME, params), 10)
    _require(not reply.isError and isinstance(reply.structuredContent, dict)
             and {k: v for k, v in reply.structuredContent.items() if k != "request_id"} == expected
             and (reply.meta or {}) == ({"boyiDraft": draft} if draft else {}))
    return expected, draft


def _measure(value):
    converted = float(value)
    _require(math.isfinite(converted) and converted > 0 and Decimal(str(converted)) == Decimal(value))
    return converted


async def _quotes(private, draft):
    args = {"address": draft["receiver_address"], "volume": _measure(draft["volume_m3"]),
            "weight": _measure(draft["weight_kg"])}
    data = await _call(private, "request_route_quotes", args)
    providers = data["providers"]
    _require(data.get("price_accepted") is False and data.get("submitted") is False and data["currency"] == "CNY"
             and data["status"] in ("quoted", "partial") and len(providers) == 3
             and {item["platform"] for item in providers} == PLATFORMS
             and Decimal(data["weight_kg"]) == Decimal(draft["weight_kg"])
             and Decimal(data["volume_m3"]) == Decimal(draft["volume_m3"])
             and Decimal(data["quoted_volume_m3"]) > 0
             and data["volume_adjusted"] is (Decimal(data["volume_m3"]) != Decimal(data["quoted_volume_m3"])))
    visible = []
    for item in providers:
        carrier = item["platform"]
        if item["status"] == "failed":
            visible.append({"platform": carrier, "status": "failed"})
            continue
        _require(item["status"] == "quoted" and 1 <= len(item["quotes"]) <= (8 if carrier == "ronghui" else 2))
        rows = []
        for row in item["quotes"]:
            _require(row["delivery_method"] in {"派送", "自提"}
                     and row["product"] in {"融惠达", "精准零担", "融安达", "融速达", "一口价", "平台默认产品"})
            parse_decimal(row["amount"])
            rows.append({k: row[k] for k in ("product", "delivery_method", "amount", "site")})
        visible.append({"platform": carrier, "status": "quoted", "quotes": rows,
                        "check_conditions": item.get("check_conditions") is not False})
    ok = {p["platform"] for p in visible if p["status"] == "quoted"}
    _require(ok and (data["status"] == "quoted") == (ok == PLATFORMS))
    comparisons = compare_estimates(visible)
    _require(data["comparisons"] == comparisons)
    return {"providers": visible, "status": data["status"], "currency": "CNY", "comparisons": comparisons,
            "notice": "按同一配送方式的已返回试算比较。服务、保价及附加费条件可能不同，请本人核对系统价。",
            "observed_at": data["observed_at"], "invocation_id": data["invocation_id"],
            "weight_kg": data["weight_kg"], "volume_m3": data["volume_m3"],
            "quoted_volume_m3": data["quoted_volume_m3"], "volume_adjusted": data["volume_adjusted"]}, ok


async def review_form(local, chrome, *, platform, page_id, message=None):
    """Inspect or compare the selected page. No native write, re-quote or watch registration."""
    args = {"platform": platform, "mode": "inspect"}
    output = {**_FLAGS, "platform": platform, "status": "needs_review"}
    if message is not None:
        intake, draft = await _intake(local, platform, message)
        if draft is None:
            return {**output, "intake": intake}
        args.update(mode="review", waybill={k: v for k, v in draft.items() if k in boyi_mcp_forms._REVIEW["properties"]})
    result = await boyi_mcp_client.run_page_step(local, chrome, page_id=page_id, tool=_FORM, arguments=args)
    if message is not None:
        verified = set(result.get("verified_fields", []))
        output["manual_fields"] = sorted(draft.keys() - verified)
    return {**output, **result, "price_accepted": False, "issued_by_agent": False}


async def _stage(local, chrome, platform, page_id, draft):
    form = {k: v for k, v in draft.items() if k in boyi_mcp_forms._FIELDS}
    review = {k: v for k, v in draft.items() if k in boyi_mcp_forms._REVIEW["properties"]}

    async def step(mode, values=None):
        args = {"platform": platform, "mode": mode}
        if values is not None:
            args["waybill"] = values
        return await boyi_mcp_client.run_page_step(local, chrome, page_id=page_id, tool=_FORM, arguments=args)

    inspection = await step("inspect")
    if (inspection.get("status") != "inspected" or not form.keys() <= set(inspection.get("available", []))
            or inspection.get("has_number") and inspection.get("allocation_check_empty") is not True):
        return {"status": "inspection_failed", "filled": False}
    staged = await step("fill", form)
    if staged.get("status") != "human_required" or set(staged.get("verified_fields", [])) != form.keys():
        return {"status": "check_form", "filled": None, "written": staged.get("written", [])}
    checked = await step("review", review)
    verified = set(checked.get("verified_fields", []))
    if (checked.get("status") != "reviewed" or checked.get("quote_accepted") is not False
            or verified != review.keys()):
        return {"status": "check_form", "filled": True, "unchecked": sorted(review.keys() - verified)}
    return {"status": "reviewed", "filled": True, "displayed_quote": checked.get("displayed_quote"),
            "verified_fields": sorted(verified), "manual_fields": sorted(draft.keys() - verified)}


def _watch(data, target):
    _require(all(data.get(k) == v for k, v in target.items()) and data.get("issued_by_agent") is False
             and data.get("price_accepted") is False and data.get("retry_allowed") is False
             and type(data.get("revision")) is int and data["revision"] > 0
             and data.get("status") in {"waiting", "linked", "held", "cancelled", "printing", "queued", "verify_print"})
    state = data["status"]
    printed = True if state == "queued" else None if state in {"printing", "verify_print"} else False
    _require("print_executed" in data and data["print_executed"] is printed and "waybill_no" in data)
    if state == "waiting":
        _require(data["waybill_no"] is None)
    if state in {"linked", "printing", "queued", "verify_print"}:
        _require(data.get("waybill_no") and transport._main_bill(target["platform"], data["waybill_no"]) == data["waybill_no"])
    return data


async def prepare_order(local, private, *, order_id, platform=None, message, chrome=None, page_id=None):
    """One selected platform, one existing tab. Without a tab this is intake plus quotes only."""
    target = _target(platform, order_id, quote_only=page_id is None)
    _require((page_id is None and chrome is None) or (type(page_id) is int and page_id > 0 and chrome is not None))
    output = {**target, **_FLAGS, "status": "needs_review", "step": "intake"}
    try:
        output["intake"], draft = await _intake(local, platform, message)
        if draft is None:
            return output
        output["step"] = "quotes"
        output["estimates"], supported = await _quotes(private, draft)
        if page_id is None:
            return {**output, "status": "quotes_only"}
        if platform not in supported:
            return {**output, "reason": "selected_quote_unavailable"}
        output["step"] = "permissions"
        tools = await current_tools(private)
        if platform not in form_platforms(tools):
            return {**output, "reason": "follow_up_not_granted"}
        if platform != "best":
            schema = tools["register_transport_order"].inputSchema
            _require(Draft202012Validator(schema).is_valid({**target, "waybill": draft}))
        output["step"] = "form"
        output["form"] = await _stage(local, chrome, platform, page_id, draft)
        if output["form"]["status"] != "reviewed":
            return output
        if platform == "best":
            output["after_issue"] = "verify_best_issued_order"
        else:
            output["step"] = "registration"
            output["watch"] = _watch(await _call(private, "register_transport_order",
                                                 {**target, "waybill": draft}), target)
            if output["watch"]["status"] != "waiting":
                return output
            output["after_issue"] = "follow_transport_order"
        return {**output, "status": "human_price_and_issue", "step": "manual",
                "notice": "请本人核对原站显示的系统价格和未核实资料，决定是否正式开单。"}
    except Exception:
        return {**output, "status": "unknown" if output["step"] == "registration" else "needs_review",
                "reason": "check_original"}


async def prepare_orders(local, private, orders, *, chrome=None, progress=None):
    """Bounded, sequential and independent. Two requests must never fill one tab."""
    _require(isinstance(orders, list) and 1 <= len(orders) <= 20)
    allowed = {"platform", "order_id", "message", "page_id"}
    pages, identifiers = Counter(), Counter()
    for row in orders:
        if isinstance(row, dict):
            if type(row.get("page_id")) is int:
                pages[row["page_id"]] += 1
            if isinstance(row.get("order_id"), str):
                identifiers[row["order_id"]] += 1
    result = []
    for index, row in enumerate(orders):
        try:
            _require(isinstance(row, dict) and row.keys() <= allowed and identifiers[row["order_id"]] == 1
                     and (row.get("page_id") is None or pages[row["page_id"]] == 1))
            answer = await prepare_order(local, private, **row, chrome=chrome if row.get("page_id") else None)
        except Exception:
            answer = {**_FLAGS, "status": "needs_review", "reason": "invalid_or_duplicate_input"}
        result.append({"index": index, **answer})
        if progress:
            await progress({"kind": "order_prepared", "total": len(orders)})
    return result


async def verify_best(local, private, *, message, waybill_no):
    """The BEST protocol supports one supplied official number, not candidate discovery."""
    output = {**_FLAGS, "platform": "best", "status": "needs_review", "print_allowed": False}
    try:
        output["intake"], draft = await _intake(local, "best", message)
        if not draft:
            return output
        number = transport._main_bill("best", waybill_no)
        fields = {k: v for k, v in draft.items() if k not in {"sender_name", "sender_phone", "receipt_required"}}
        data = await _call(private, "verify_best_issued_order", {
            "platform": "best", "waybill_no": number, "waybill": fields})
        _require(data["waybill_no"] == number and data["platform"] == "best" and data["print_allowed"] is False
                 and data["issued_by_agent"] is False and data["price_accepted"] is False
                 and data["status"] in {"matched", "no_data", "needs_review"}
                 and (data["status"] == "matched") == (data.get("matched") is True)
                 and (not data["matched"] or set(data["verified_fields"]) == fields.keys()))
        return {**data, **_FLAGS, "manual_fields": sorted(draft.keys() - fields.keys())}
    except Exception:
        return {**output, "reason": "check_original"}


async def follow_order(private, *, platform, order_id, first_copy=False, checks=1, interval_seconds=30, progress=None):
    """Repeat only a confirmed, still-empty observation. Never re-submit a printer request."""
    target = _target(platform, order_id)
    _require(platform in {"ronghui", "yunda"} and type(first_copy) is bool and (not first_copy or platform == "ronghui")
             and type(checks) is int and 1 <= checks <= 20
             and type(interval_seconds) is int and 15 <= interval_seconds <= 300)
    uncertain = {**target, **_FLAGS, "status": "unknown", "next": "inspect_transport_order"}
    for index in range(checks):
        try:
            watch = _watch(await _call(private, "follow_transport_order", target, timeout=210), target)
        except Exception:
            return uncertain
        if (watch["status"] == "waiting" and watch.get("reason") == "not_observed"
                and watch["waybill_no"] is None and watch["print_executed"] is False
                and watch.get("next") == "await_human_issue" and index + 1 < checks):
            if progress:
                await progress({"kind": "waiting", "total": checks, "interval": interval_seconds})
            await asyncio.sleep(interval_seconds)
            continue
        if (watch["status"] != "linked" or watch.get("next") != "first_copy" or platform != "ronghui"
                or not first_copy or watch.get("print_executed") is not False):
            return {**watch, **_FLAGS}
        try:
            printed = _watch(await _call(private, "resume_order_print", target, timeout=255), target)
            _require(printed["waybill_no"] == watch["waybill_no"] and printed["revision"] >= watch["revision"])
            return {**printed, **_FLAGS}
        except Exception:
            # A single read is safe even if a client disconnect interrupted the
            # print reply. Never let a read that races the write trigger a retry.
            try:
                status = _watch(await _call(private, "inspect_transport_order", target), target)
                if status["waybill_no"] == watch["waybill_no"] and status["status"] in {
                        "queued", "held", "verify_print", "printing"}:
                    return {**status, **_FLAGS, "next": "check_print"}
            except Exception:
                pass
            return {**uncertain, "waybill_no": watch["waybill_no"], "next": "query_waybill_print_status"}
