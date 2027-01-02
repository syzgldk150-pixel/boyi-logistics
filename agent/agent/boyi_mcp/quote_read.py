"""A single provider from the caller's completed Console quote, never a new calculation."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal

from jsonschema import Draft202012Validator

from agent.boyi_mcp import ToolProblem
from agent.boyi_mcp.quote_results import PROVIDERS as _PROVIDERS, parse_decimal as _decimal
from agent.tms_runtime.direct_execution import call_blocking
from shared.automation_project_authorization import AutomationEntrypoint, AutomationProjectInvocation, canonical_sha256
from shared.identity_permissions import AGENT, CONSOLE, plugin_permission
from shared.redaction import REDACTED, redact_text

NAME = "read_quote_estimate"
_NOTICE = "历史试算，不能作为本次开单价格。请查看原记录的报价条件和提醒，系统价格判断和正式开单仅限本人。"
_PLUGIN = "quote_prices_v2"
_POSITIVE = {"type": "number", "minimum": 0.000001}
_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["platform", "invocation_id", "address", "weight"],
    "properties": {
        "platform": {"type": "string", "enum": list(_PROVIDERS)},
        "invocation_id": {"type": "string", "maxLength": 36,
                          "pattern": "^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"},
        "address": {"type": "string", "minLength": 1, "maxLength": 500},
        "weight": {**_POSITIVE, "description": "原试算重量（公斤）。"},
        "volume": {**_POSITIVE, "description": "原试算输入体积（立方米）。原调用未填时必须省略。"},
    },
}
TOOLS = [{"name": NAME, "description": (
    _NOTICE + "仅查本人从博益后台发起且已完成的三平台报价记录中的一个指定平台。"
    "必须提供原执行记录编号、完整地址、重量及原输入体积。不会重新报价、代选方案、调价或提交。"
), "inputSchema": _SCHEMA}]
_VALIDATOR = Draft202012Validator(_SCHEMA)


def allowed(access, name=NAME):
    permission = plugin_permission(_PLUGIN, entrypoint="console")
    return bool(name == NAME and access and access.active and access.person_id
                and access.for_channel(AGENT).allows("business.query")
                and access.for_channel(AGENT).allows(permission)
                and access.for_channel(CONSOLE).allows(permission, read=True))


def _positive(value):
    return type(value) in (int, float) and Decimal(str(value)).is_finite() and value > 0


def _require(condition):
    if not condition:
        raise ValueError


def _original_request(record, arguments, request):
    # Compare the exact original request, not just rounded volume. Do not
    # reproduce the installed plugin's normalization or pricing formulas.
    inputs = {k: arguments[k] for k in ("address", "weight", "volume", "best_service", "yunda_pieces", "yunda_delivery") if k in arguments}
    _require(isinstance(record, dict) and record == inputs and _positive(record["weight"]))
    _require(request["address"] == inputs["address"] and _decimal(request["weight"]) == Decimal(str(inputs["weight"])))
    _require(_decimal(request["volume"]) > 0 and request.get("best_service") == inputs.get("best_service"))
    for key in ("yunda_pieces", "yunda_delivery"):
        _require(request.get(key) == inputs.get(key) and type(request.get(key)) is type(inputs.get(key)))
    if "volume" in inputs:
        _require(_positive(record["volume"]) and "volume_defaulted" not in request
                 and _decimal(request.get("volume_entered", request["volume"])) == Decimal(str(inputs["volume"])))
    else:
        _require(request.get("volume_defaulted") is True and "volume_entered" not in request)


def _items(provider, result):
    rows = result["quotes"]
    _require(result["status"] == "success" and not result.get("error")
             and isinstance(rows, list) and 1 <= len(rows) <= (8 if provider == "ronghui" else 2))
    answer, seen = [], set()
    for row in rows:
        mode = row["delivery_method"]
        _require(mode in ("自提", "派送"))
        # Only closed product categories leave the process. Do not expose
        # arbitrary labels, platform notices or customer/site contact details.
        if provider == "ronghui":
            product = row["product_name"]
            _require(product in ("融惠达", "精准零担", "融安达", "融速达"))
        elif provider == "yunda":
            _require(row["label"] == f"韵达{mode}（一口价）")
            product = "一口价"
        else:
            _require(isinstance(row["product_name"], str) and row["product_name"].strip())
            product = "平台默认产品"
        _require((mode, product) not in seen)
        seen.add((mode, product))
        _decimal(row["amount"])
        answer.append({"delivery_method": mode, "product": product, "amount": row["amount"]})
    return answer


def verified_quote(row, actor_id, arguments, *, source, active_version=None):
    _require(row and row["invocation_id"] == arguments["invocation_id"] and row["source"] == source
             and row["actor_id"] == actor_id and row["plugin_id"] == _PLUGIN
             and (source == "mcp" or (source in {"console", "feishu"} and (
                 row["plugin_version"] == active_version if active_version else
                 row["plugin_version"] in {"1.0.12", "1.1.0", "1.1.1", "1.1.2"})))
             and row["status"] == "COMPLETED" and not row.get("error_code") and not row.get("preview_invocation_id")
             and row["operation"] == f"automation.{row['automation_id']}.run")
    invocation = AutomationProjectInvocation.from_mapping(row["invocation_json"])
    channel, contribution = ((AutomationEntrypoint.FEISHU, "command") if source == "feishu"
                             else (AutomationEntrypoint.CONSOLE, "quote"))
    _require(invocation.entrypoint is channel and invocation.contract_id == contribution
             and invocation.automation_id == row["automation_id"] and invocation.automation_generation == row["generation"]
             and invocation.request_id == row["request_id"])
    _require(row["request_sha256"] == canonical_sha256({
        "arguments": row["arguments_json"], "invocation": row["invocation_json"], "actor": actor_id, "preview": None,
    }))
    result = row["result_json"]
    data, meta = result["data"], result["meta"]
    providers = _PROVIDERS
    if "yunda_pieces" in arguments or "yunda_delivery" in arguments:
        _require(source == "console" and active_version == "1.1.2"
                 and type(arguments.get("yunda_pieces")) is int and 1 <= arguments["yunda_pieces"] <= 999999
                 and arguments.get("yunda_delivery") in ("自提", "派送") and "volume" in arguments
                 and "best_service" not in arguments and set(data) == {"request", "yunda"})
        providers = ("yunda",)
    _require(result["status"] == "SUCCESS" and not result.get("error")
             and meta["source_system"] == ",".join(providers) and meta["write_outcome"] == "NOT_APPLIED"
             and meta["pagination_complete"] is True and isinstance(meta["evidence_refs"], list)
             and meta["evidence_refs"] and all(isinstance(ref, str) and ref.strip() for ref in meta["evidence_refs"])
             and type(meta["record_count"]) is int and all(isinstance(data[k]["quotes"], list) for k in providers)
             and meta["record_count"] == sum(len(data[k]["quotes"]) for k in providers))
    stamp = meta["observed_at"]
    _require(isinstance(stamp, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}(?:\.[0-9]{1,6})?Z", stamp))
    datetime.fromisoformat(stamp[:-1] + "+00:00")
    request = data["request"]
    _original_request(row["arguments_json"], arguments, request)
    return stamp, request, data


def _project(row, actor_id, arguments):
    stamp, request, data = verified_quote(row, actor_id, arguments, source="console")
    provider = arguments["platform"]
    quotes = _items(provider, data[provider])
    return {"status": "historical_estimate", "notice": _NOTICE, "platform": provider, "observed_at": stamp,
            "weight_kg": request["weight"], "volume_m3": request["volume"],
            "volume_defaulted": request.get("volume_defaulted") is True, "currency": "CNY",
            "quotes": quotes, "check_original_notes": True, "submitted": False, "price_accepted": False}


async def execute(name, arguments, *, access, principal, invocations):
    if (not allowed(access, name) or not isinstance(principal, dict) or principal.get("actor_type") != "mcp"
            or principal.get("authenticated_by") != "mcp_client" or principal.get("roles") != ["admin"]
            or not re.fullmatch("[1-9][0-9]{0,19}", str(principal.get("actor_id", "")))):
        raise ToolProblem("当前身份没有查看历史试算的权限。")
    if (not _VALIDATOR.is_valid(arguments)
            or not all(_positive(arguments[k]) for k in ("weight", "volume") if k in arguments)
            or not arguments["address"].strip() or REDACTED in arguments["address"]
            or redact_text(arguments["address"]) != arguments["address"]
            or re.search(r"[\x00-\x1f\x7f]", arguments["address"])):
        raise ToolProblem("请提供指定平台、原执行记录编号和原试算资料。")

    async def read():
        return await call_blocking(invocations.repository.get, arguments["invocation_id"], timeout_sec=8)

    try:
        row = await invocations.call_read(operation=NAME, handler=read)
        return _project(row, str(principal["actor_id"]), arguments)
    except Exception:
        # One error for absent, someone else's, expired or malformed records.
        raise ToolProblem("无法核实本人该平台的历史试算及原始输入，未采用任何金额。") from None
