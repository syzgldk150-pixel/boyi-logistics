"""Live three-carrier estimates, from one authorized V2 execution only."""
from __future__ import annotations

from datetime import datetime, timezone
import re

from jsonschema import Draft202012Validator

from agent.boyi_mcp import ToolProblem, plugin_gate, quote_read
from agent.boyi_mcp.quote_results import compare_estimates
from shared.redaction import REDACTED, redact_text

NAME = "request_route_quotes"
PLATFORMS = frozenset(quote_read._PROVIDERS)
_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["address", "weight", "volume"],
    "properties": {key: quote_read._SCHEMA["properties"][key] for key in ("address", "weight", "volume")},
}
_SCHEMA["properties"]["volume"] = {**quote_read._POSITIVE, "description": "本票实际体积，立方米，必填。"}
_SCHEMA["properties"]["weight"] = {**quote_read._POSITIVE, "description": "本票实际重量，公斤，必填。"}
TOOLS = [{"name": NAME, "description": (
    "按完整收货地址、实重和体积，使用已授权的报价插件同时查融辉、韵达、百世本次网点和试算价。"
    "一次调用覆盖三家，不指定账号，不默认体积。按派送和自提分列本次试算与价差。失败单列。只读，不接受价格或开单。"
), "inputSchema": _SCHEMA}]
_VALIDATE = Draft202012Validator(_SCHEMA)


def _site(value):
    # Site names are data; never forward provider details, contacts, notices or links.
    if (isinstance(value, str) and re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9（）()· -]{1,48}", value)
            and not re.search("[0-9]{5}", value) and value.endswith((
                "站", "点", "场", "部", "中心", "公司", "分拨", "仓", "仓库", "网格", "区", "县", "市"))):
        return value
    return None


def _provider(key, data):
    try:
        rows = quote_read._items(key, data)
        if not isinstance(data.get("warnings", []), list):
            raise ValueError
        for item, raw in zip(rows, data["quotes"]):
            item["site"] = _site(raw.get("site_name") or data.get("site_name"))
        return {"platform": key, "status": "quoted", "quotes": rows,
                "check_conditions": bool(data.get("warnings") or data.get("details"))}
    except (KeyError, TypeError, ValueError):
        return {"platform": key, "status": "failed", "reason": (
            "原站未返回可用报价，请检查登录、服务范围和原记录。" if isinstance(data, dict)
            and data.get("status") == "failed" else "报价资料不完整或产品与配送方式无法核实。")}


async def execute(args, bridge):
    if (not _VALIDATE.is_valid(args) or not all(quote_read._positive(args[k]) for k in ("weight", "volume"))
            or args["address"].strip() != args["address"] or REDACTED in args["address"]
            or args["address"] != redact_text(args["address"]) or re.search(r"[\x00-\x1f\x7f]", args["address"])
            or not PLATFORMS <= bridge.grant.platforms):
        raise ToolProblem("三平台询价须同时获三家授权并提供完整地址、实际重量和体积。")
    try:
        invocation = await bridge.invoke(plugin_gate.QUOTING, inputs=args, timeout=100)
        invocation_id = invocation["invocation_id"]
        if invocation.get("running"):
            raise ToolProblem("三平台试算尚未完成，请查看本次插件执行记录。")
        row = await bridge.record(plugin_gate.QUOTING, invocation_id)
        stamp, request, data = quote_read.verified_quote(
            row, plugin_gate.subject(bridge.grant), {**args, "invocation_id": invocation_id}, source="mcp")
        observed = datetime.fromisoformat(stamp[:-1] + "+00:00")
        if not -30 <= (datetime.now(timezone.utc) - observed).total_seconds() <= 300:
            raise ValueError
        providers = [_provider(key, data[key]) for key in quote_read._PROVIDERS]
    except ToolProblem:
        raise
    except Exception:
        raise ToolProblem("未取得本次可核实的三平台试算，请检查插件、账号或原始资料。") from None
    count = sum(p["status"] == "quoted" for p in providers)
    if not count:
        raise ToolProblem("三平台均未返回可核实的试算结果。")
    return {"status": "quoted" if count == 3 else "partial", "observed_at": stamp,
            "invocation_id": invocation_id, "providers": providers, "currency": "CNY",
            "comparisons": compare_estimates(providers),
            "weight_kg": request["weight"], "volume_m3": request.get("volume_entered", request["volume"]),
            "quoted_volume_m3": request["volume"], "volume_adjusted": "volume_entered" in request,
            "price_accepted": False, "submitted": False,
            "notice": "价差仅按同一配送方式已返回的试算计算。产品、保价及附加费条件可能不同。请本人核对系统价并正式开单。"}
