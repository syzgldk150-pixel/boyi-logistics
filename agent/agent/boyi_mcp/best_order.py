"""Check a human-issued BEST master against its original order details, never by scans alone."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
import re
from uuid import uuid4

from jsonschema import Draft202012Validator

from agent.boyi_mcp import ToolProblem, native_orders, queries, transport
from shared.identity_permissions import AGENT, CONSOLE

NAME = "verify_best_issued_order"
_KEYS = {"receiver_name": "recipient_name", "receiver_phone": "recipient_phone",
         "receiver_address": "recipient_address", "goods_name_lines": "goods_name",
         "quantity_lines": "pieces", "weight_kg": "weight", "volume_m3": "volume",
         "delivery_method": "delivery_method", "package_type_lines": "package_type", "destination_site": "disp_site"}
_UNITS = {"quantity_lines": "件", "weight_kg": "kg", "volume_m3": "m³"}
TOOL = queries._tool(NAME, "本人人工开单后，以明确的百世主单号按原站详情逐项核对。"
                     "只读，不将轨迹视为开单凭证。联系人被遮蔽、详情缺失或有差异时请人工核对。"
                     "不查询其他候选号，不留存原文，不接受价格或发起打印。",
                     waybill_no=queries._NO, waybill=transport._object(
                         {k: transport._ENTRY["properties"][k] for k in _KEYS}, list(native_orders.FIELDS)))
TOOL["inputSchema"]["properties"]["platform"]["enum"] = ["best"]
_SCHEMA = Draft202012Validator(TOOL["inputSchema"])


def allowed(access):
    return bool(access and access.active and access.person_id and access.for_channel(AGENT).allows("business.query")
                and access.for_channel(CONSOLE).allows("waybill.write", read=True))


def _clean(key, value):
    if not isinstance(value, str) or not value.strip() or re.search(r"[*＊…•\x00-\x1f]", value):
        raise ValueError
    if key in _UNITS:
        unit = _UNITS[key]
        if not value.endswith(" " + unit):
            raise ValueError
        value = value[:-len(unit) - 1]
    return transport._entry({key: value})[key]


def _project(data, params, draft):
    tracking = queries.project_tracking(data, params)
    target = {"platform": "best", "waybill_no": params["tracking_number"], "tracking": tracking,
              "executed": False, "price_accepted": False, "issued_by_agent": False, "print_allowed": False}
    if not data["found"]:
        return {**target, "status": "no_data", "matched": False}
    stub = data.get("waybill_stub")
    if not isinstance(stub, dict) or stub.get("waybill_no") != params["tracking_number"]:
        raise ToolProblem("百世主单详情缺失或单号不一致。")
    missing, conflict, matched = [], [], []
    for key, expected in draft.items():
        try:
            value = _clean(key, stub.get(_KEYS[key]))
        except (TypeError, ValueError):
            missing.append(key)
        else:
            (matched if value == expected else conflict).append(key)
    ok = not missing and not conflict
    return {**target, "status": "matched" if ok else "needs_review", "matched": ok,
            "verified_fields": matched, "unavailable_fields": missing, "conflicting_fields": conflict}


async def execute(args, live):
    if (not _SCHEMA.is_valid(args) or not isinstance(live.principal, Mapping)
            or not live.principal.get("actor_id") or not set(live.principal.get("roles") or ()) & {"admin", "super_admin"}):
        raise ToolProblem("请核对百世原站主单号和收件、货物、重量及体积资料。")
    number = transport._main_bill("best", args["waybill_no"])
    params = queries._params("query_tracking", {"platform": "best", "waybill_no": number})
    raw = args["waybill"]
    native_orders.fingerprint("best", native_orders.today(), raw)
    draft = transport._entry(raw)
    try:
        result = await live.business.invoke(queries._OPERATIONS["query_tracking"], params, principal=live.principal,
                                            request_id=str(uuid4()), timeout_sec=60)
        if result.get("ok") is not True or result.get("error"):
            raise queries.query_failure(result.get("error_code"))
        return _project(result["data"], params, draft)
    except ToolProblem:
        raise
    except (TimeoutError, asyncio.TimeoutError):
        raise queries.query_failure("QUERY_TIMEOUT") from None
    except Exception:
        raise ToolProblem("无法核对百世原单，未认定匹配。") from None
