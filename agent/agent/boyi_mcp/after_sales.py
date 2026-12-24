"""Scoped live service reads. The original-page write and lookup surfaces are deliberately absent."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import date, datetime
from functools import partial
from uuid import uuid4

import pymysql
from jsonschema import Draft202012Validator

from agent.boyi_mcp import ToolProblem
from agent.boyi_mcp.queries import query_failure
from agent.tms_runtime import monitoring, monitoring_window
from agent.tms_runtime.direct_execution import call_blocking
from agent.tracking_number_validation import validate_tracking_number
from shared.customer_problem_policy import CUSTOMER_SERVICE_RESOURCE_KEY, legacy_customer_problem_included
from shared.identity_permissions import AGENT, CONSOLE
from shared.identity_routes import agent_permission, business_permission
from shared.runtime_repositories import WorkflowResourceRepository

PROBLEMS = "query_service_problems"
DETAIL = "inspect_service_problem"
CASES = "query_service_cases"
WORK = "query_service_work_orders"
EXCEPTIONS = "query_service_exceptions"
OPERATIONS = frozenset({"customer-service-query", "customer-service-detail"})
WRITES = frozenset()
_CATEGORIES = {
    CASES: {"ronghui": ("complaints_against", "complaints_filed", "appeals"), "yunda": ("arbitrations",)},
    WORK: {"ronghui": ("work_response", "work_processing"), "yunda": ("work_orders", "work_order_replies")},
    EXCEPTIONS: {"ronghui": ("problems", "pickups", "orders"), "yunda": ("problems", "transfers")},
}
_DIRECTIONS = {
    "ronghui": {"published_to_me": "received", "my_published": "registered"},
    "yunda": {"published_to_me": "query", "my_published": "published"},
}
_DAY = {"type": "string", "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", "maxLength": 10}
_NUMBER = {"type": "string", "pattern": "^[A-Za-z0-9]+$", "maxLength": 40}
_PAGE = {"type": "integer", "minimum": 1, "maximum": 10000, "default": 1}
_PAGE_SIZE = 20
_STATES = frozenset("""
未回复 已回复 待回复 未处理 已处理 处理中 待处理 待响应 待责任方响应 待责任方处理 已响应 已完成 已完结
未完结 已结束 未结束 超时未完结 超时已完结 无需处理 待接单 待揽收 未揽收 已接单 未接单 待审核 已审核
审核通过 审核不通过 已撤销 已撤回 已驳回 已退单 已受理 未受理 中心不受理 结算审核通过 结算审核不通过
未接单待处理 已接单未处理 已处理未申诉 已申诉待处理 申诉已处理待审核 已处理待审核 已申报 未申报
""".split())


def _tool(name, description):
    props = {"platform": {"type": "string", "enum": list(_DIRECTIONS)}, "date_from": _DAY, "date_to": _DAY}
    required = list(props)
    if name in _CATEGORIES:
        choices = sorted({key for values in _CATEGORIES[name].values() for key in values})
        props.update(category={"type": "string", "enum": choices}, page=_PAGE)
        required.append("category")
        if name == CASES:
            props["waybill_no"] = _NUMBER
    else:
        props.update(waybill_no=_NUMBER, direction={"type": "string", "enum": ["published_to_me", "my_published"]})
        required += ["waybill_no", "direction"]
        if name == DETAIL:
            props["problem_ref"] = {"type": "string", "pattern": "^[0-9a-f]{64}$", "maxLength": 64}
            required.append("problem_ref")
    return {"name": name, "description": description, "inputSchema": {
        "type": "object", "properties": props, "required": required, "additionalProperties": False,
    }}


TOOLS = [
    _tool(PROBLEMS, "按明确运单号和方向查已配置客服账号的问题件。日期首尾含在内最多 7 天，只返回脱敏状态及问题件引用。"),
    _tool(DETAIL, "用同平台、日期、单号、方向和问题件引用重新核对，仅查融辉附件数量或韵达回复条数，不标已读。"),
    _tool(CASES, "查未完结投诉、申诉或仲裁。融辉 complaints_against、complaints_filed、appeals，韵达 arbitrations。"
          "按原平台登记或处理日期筛选，最多 7 天，可指定完整单号。每页 20 条脱敏摘要。"
          "occurred_at 是最新动态，可能晚于所选日期。"),
    _tool(WORK, "按最新动态日期查近 3 天待办。融辉 work_response、work_processing，韵达 work_orders、work_order_replies。"
          "每次读取原列表一页后按日期筛选，返回至多 20 条，不接单或回复。"),
    _tool(EXCEPTIONS, "按最新动态日期查近 3 天未处理异常。两平台 problems，融辉 pickups、orders，韵达 transfers。"
          "每次读取原列表一页后按日期筛选，返回至多 20 条，不处理或接单。"),
]
_SCHEMAS = {spec["name"]: Draft202012Validator(spec["inputSchema"]) for spec in TOOLS}
NAMES = frozenset(_SCHEMAS)


def allowed(access, name):
    if not access or not access.active or not access.person_id or name not in NAMES:
        return False
    agent = access.for_channel(AGENT)
    console = access.for_channel(CONSOLE)
    if not (agent.allows("business.query") and agent.allows("customer_service")
            and console.allows(business_permission("customer-service-query"))):
        return False
    if name == DETAIL:
        return console.allows(business_permission("customer-service-detail"))
    if name in _CATEGORIES:
        endpoint = "cases" if name == CASES else "items"
        return console.allows(agent_permission("GET", "/internal/v1/admin/monitoring/" + endpoint))
    return True


class _Rejected(ToolProblem):
    """Only use locally defined text in projected errors."""


def _require(value):
    if not value:
        raise _Rejected("原平台数据不完整、重复或与查询目标不符，请到原平台核对。")


def _validate(name, args):
    if (name not in NAMES or not _SCHEMAS[name].is_valid(args) or type(args.get("page", 1)) is not int):
        raise _Rejected("售后查询参数无效。")
    platform = args["platform"]
    if name in _CATEGORIES and args["category"] not in _CATEGORIES[name][platform]:
        raise _Rejected("此分类不属于指定平台。")
    try:
        start, end = (date.fromisoformat(args[key]) for key in ("date_from", "date_to"))
    except ValueError:
        raise _Rejected("请指定有效的起止日期。") from None
    if not 0 <= (end - start).days < 7 or (start.isoformat(), end.isoformat()) != (args["date_from"], args["date_to"]):
        raise _Rejected("查询按日期先后顺序，含首尾最多 7 天。")
    if name in (WORK, EXCEPTIONS):
        today = monitoring_window.today()
        if start < monitoring_window.cutoff_date(today) or end > today:
            raise _Rejected("消息待办只支持今天、昨天和前天的动态。")
    if "waybill_no" in args:
        checked = validate_tracking_number(args["waybill_no"], provider_hint=platform)
        if not checked.ok or checked.tracking_number != args["waybill_no"].upper():
            raise _Rejected("单号与指定平台不匹配。")
        return {**args, "waybill_no": checked.tracking_number}
    return dict(args)


def _ref(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _state(value):
    if isinstance(value, str) and (value in _STATES or re.fullmatch("[0-9]{1,3}", value)):
        return value
    # The Ronghui list joins the two state labels, never expose arbitrary supplier text.
    if isinstance(value, str) and len(value) <= 48:
        parts = value.split("；")
        if len(parts) <= 2 and all(part[:2] in ("投诉", "仲裁") and part[2:] in _STATES for part in parts):
            return value
    return None


def _timestamp(value):
    if not value:
        return None
    _require(isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?)?", value))
    try:
        datetime.fromisoformat(value)
    except ValueError:
        raise _Rejected("原平台日期无法核对。") from None
    return value


def _accounts(connection_factory, platform):
    record = WorkflowResourceRepository(connection_factory, cursor_factory=pymysql.cursors.DictCursor).get_record(
        CUSTOMER_SERVICE_RESOURCE_KEY)
    config = record.get("config") if isinstance(record, dict) else None
    ids = config.get(platform + "_account_ids") if isinstance(config, dict) else None
    if (not isinstance(ids, list) or not ids or not all(isinstance(key, str) and key.strip() == key
            and 0 < len(key) <= 128 for key in ids) or len(set(ids)) != len(ids)):
        raise _Rejected("该平台的客服账号设置缺失或不唯一，请在博益后台核对。")
    return ids


async def _direct(business, principal, action, params):
    operation = "customer-service-" + action
    _require(operation in OPERATIONS)
    result = await business.invoke(operation, params, principal=principal, request_id=str(uuid4()), timeout_sec=60)
    _require(isinstance(result, dict))
    if result.get("ok") is not True or result.get("error"):
        raise _Rejected(str(query_failure(result.get("error_code"))))
    data = result.get("data")
    _require(isinstance(data, dict) and data.get("ok") is True and not data.get("error")
             and data.get("action") == action and data.get("platform") == params["platform"]
             and data.get("account_id") == params["account_id"])
    return data


async def _problems(args, business, principal, connection_factory):
    platform, number = args["platform"], args["waybill_no"]
    source = _DIRECTIONS[platform][args["direction"]]
    accounts = await call_blocking(_accounts, connection_factory, platform, timeout_sec=8)
    found = {}
    confirmed = True
    query = {key: args[key] for key in ("platform", "waybill_no", "date_from", "date_to", "direction")}
    for account in accounts:
        data = await _direct(business, principal, "query", {**query, "account_id": account,
                                                           "page": 1, "rows": _PAGE_SIZE})
        rows, stats = data.get("rows"), data.get("stats")
        _require(isinstance(rows, list) and isinstance(stats, dict) and type(stats.get("returned")) is int
                 and stats["returned"] == len(rows) and type(stats.get("total")) is int)
        hidden = stats.get("site_hidden", 0)
        _require(type(hidden) is int and 0 <= hidden and len(rows) + hidden <= _PAGE_SIZE)
        if stats["total"] > _PAGE_SIZE:
            raise _Rejected("同票问题件超过一页，请缩小日期范围。")
        _require(stats["total"] == len(rows) + hidden)
        # Yunda's normal list may report the row count in lieu of an upstream total.
        # Retain positive matches but never infer a confirmed "no matches" from it.
        confirmed &= stats.get("total_authoritative") is True
        for row in rows:
            _require(isinstance(row, dict) and row.get("platform") == platform and row.get("account_id") == account
                     and row.get("source_direction") == source and row.get("waybill_no") == number)
            identifier = row.get("external_id")
            _require(isinstance(identifier, str) and re.fullmatch("[a-zA-Z0-9_-]{1,128}", identifier))
            if not legacy_customer_problem_included(row, account_login=row.get("account_login")):
                continue
            when = _timestamp(row.get("registered_at"))
            _require(when and args["date_from"] <= when[:10] <= args["date_to"])
            reference = _ref(principal["actor_id"], query, account, identifier)
            _require(reference not in found)
            public = {"problem_ref": reference, "registered_at": when, "state": _state(row.get("status"))}
            target = {"platform": platform, "waybill_no": number, "source_direction": source,
                      "external_id": identifier, "account_id": account}
            found[reference] = (public, target)
    if len(found) > _PAGE_SIZE:
        raise _Rejected("同票问题件超过 20 条，请缩小日期范围。")
    if "problem_ref" in args:
        pair = found.get(args["problem_ref"])
        if pair is None:
            raise _Rejected("当前已授权范围未找到该问题件引用，请先按相同条件重新查询。")
        summary, target = pair
        detail = await _direct(business, principal, "detail", target)
        return {**query, **summary, **_detail(detail, target)}
    if not found and not confirmed:
        raise _Rejected("原平台未提供可核验的问题件总数，无法确认有无记录。")
    return {**query, "complete": confirmed, "returned": len(found),
            "items": [summary for summary, _ in found.values()]}


def _detail(data, target):
    details = data.get("details")
    if target["platform"] == "ronghui":
        item = data.get("item")
        _require(isinstance(item, dict) and all(item.get(key) == target[key]
                 for key in ("external_id", "source_direction", "waybill_no")))
        _require(isinstance(details, list) and len(details) in (1, 2) and all(isinstance(row, dict) for row in details))
        attachments = details[1].get("attachments") if len(details) == 2 else []
        _require(isinstance(attachments, list) and all(isinstance(image, dict) and image.get("is_image") is True
                 and image.get("path") for image in attachments))
        return {"listed_image_count": len(attachments)}
    _require(data.get("external_id") == target["external_id"] and isinstance(details, dict)
             and details.get("prob_main_id") == target["external_id"])
    for key in ("ship_no", "LogisticsId"):
        _require(not details.get(key) or details[key] == target["waybill_no"])
    replies = details.get("reply")
    _require(isinstance(replies, list) and all(isinstance(row, dict) and "reply_text" in row for row in replies))
    return {"reply_count": len(replies)}


def _item(row, category, args):
    # Never return third-party text, untrusted IDs, titles, action payloads, URLs or account names.
    identifier = row.get("id")
    _require(isinstance(identifier, str) and identifier.strip() and len(identifier) <= 256)
    number = row.get("waybill_no")
    hint = None
    if isinstance(number, str) and re.fullmatch(r"[A-Za-z0-9]{8,40}", number):
        if validate_tracking_number(number, provider_hint=args["platform"]).ok:
            hint = "****" + number[-4:]
    return {"item_ref": _ref(category, identifier), "waybill_hint": hint,
            "state": _state(row.get("status_label")), "occurred_at": _timestamp(row.get("occurred_at")),
            "deadline": _timestamp(row.get("deadline"))}


async def _inbox(name, args):
    system, page = args["platform"], args.get("page", 1)
    category = system + ":" + args["category"]
    if name == CASES:
        if category not in monitoring.CASE_CATEGORIES:
            raise _Rejected("投诉或仲裁分类不可用。")
        read = partial(monitoring.build_complaint_cases, categories=[category], date_from=args["date_from"],
                       date_to=args["date_to"], keyword=args.get("waybill_no", ""), open_only=True)
    else:
        read = partial(monitoring.build_monitoring_items, system=system, category_id=category, page=page, force=True)
    data = await call_blocking(read, timeout_sec=100)
    _require(isinstance(data, dict))
    if data.get("ok") is not True or data.get("error") or data.get("error_code"):
        raise _Rejected(str(query_failure(data.get("error_code"))))
    items, total = data.get("items"), data.get("total")
    _require(isinstance(items, list) and all(isinstance(row, dict) and not row.get("partial") for row in items)
             and type(total) is int and total >= 0)
    offset = (page - 1) * _PAGE_SIZE
    if name == CASES:
        _require(data.get("complete") is True and data.get("failures") == [] and total == len(items))
        _require(all(row.get("system") == system and row.get("category_id") == category for row in items))
        if "waybill_no" in args:
            # The supplier's keyword search is fuzzy, including body text. Filter before local pagination.
            items = [row for row in items if row.get("waybill_no") == args["waybill_no"]]
        # Ronghui keeps rows without parseable dates in its Console list. Yunda
        # queries declaration and processing dates separately. Both adapters
        # project only the latest activity, which can be later than the end date.
        for row in items:
            latest = _timestamp(row.get("occurred_at"))
            if not latest or latest[:10] < args["date_from"]:
                raise _Rejected("无法核实投诉、申诉或仲裁的日期范围，请到原平台核对。")
        total = len(items)
        items = items[offset:offset + _PAGE_SIZE]
    else:
        _require(data.get("status") == "ok" and data.get("system") == system and data.get("category_id") == category
                 and data.get("stale") is False and data.get("refreshing") is False
                 and type(data.get("page")) is int and data["page"] == page and data.get("page_size") == _PAGE_SIZE
                 and data.get("has_more") is (offset + _PAGE_SIZE < total))
        _require(len(items) == max(0, min(_PAGE_SIZE, total - offset)))
    projected = [_item(row, category, args) for row in items]
    _require(len({item["item_ref"] for item in projected}) == len(projected))
    if name != CASES:
        _require(all(item["occurred_at"] for item in projected))
        projected = [item for item in projected if args["date_from"] <= item["occurred_at"][:10] <= args["date_to"]]
    return {**args, "items": projected, "returned": len(projected), "page": page,
            "has_more_source_pages": offset + _PAGE_SIZE < total, "complete": page == 1 and total <= _PAGE_SIZE}


async def execute(name, arguments, *, business, principal, access, connection_factory):
    if (not allowed(access, name) or not isinstance(principal, dict) or principal.get("actor_type") != "mcp"
            or principal.get("authenticated_by") != "mcp_client" or principal.get("roles") != ["admin"]
            or not re.fullmatch("[1-9][0-9]{0,19}", str(principal.get("actor_id", "")))):
        raise ToolProblem("当前身份无权读取此售后范围。")
    args = _validate(name, arguments)
    try:
        if name in (PROBLEMS, DETAIL):
            data = await _problems(args, business, principal, connection_factory)
        else:
            data = await _inbox(name, args)
        return {"status": "read", "executed": False, **data}
    except _Rejected:
        raise
    except (TimeoutError, asyncio.TimeoutError):
        raise query_failure("QUERY_TIMEOUT") from None
    except Exception as exc:
        raise query_failure(getattr(exc, "code", None)) from None
