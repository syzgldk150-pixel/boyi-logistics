"""Scoped live service reads. The original-page write and lookup surfaces are deliberately absent."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import date
from functools import partial
from uuid import uuid4

import pymysql
from jsonschema import Draft202012Validator

from agent.boyi_mcp import ToolProblem, reports
from agent.boyi_mcp.queries import query_failure
from agent.boyi_mcp.service_categories import CASES, EXCEPTIONS, WORK, _CATEGORIES
from agent.boyi_mcp.service_read_specs import (
    DETAIL, PAGE_SIZE, PROBLEM_TOOLS, PROBLEMS, TOOLS, _DIRECTIONS, problem_state, valid_timestamp,
)
from agent.tms_runtime import monitoring, monitoring_window
from agent.tms_runtime.direct_execution import call_blocking
from agent.tracking_number_validation import validate_tracking_number
from shared.customer_problem_policy import CUSTOMER_SERVICE_RESOURCE_KEY, legacy_customer_problem_included
from shared.identity_permissions import AGENT, CONSOLE
from shared.identity_routes import agent_permission, business_permission
from shared.runtime_repositories import WorkflowResourceRepository

OPERATIONS = frozenset({"customer-service-query", "customer-service-detail"})
WRITES = frozenset()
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
    base = args
    if name in PROBLEM_TOOLS and isinstance(args, dict) and "account_id" in args:
        if (args.get("platform") not in tuple(_DIRECTIONS)
                or not any(args["account_id"] == key for key, _ in reports.ACCOUNTS[args["platform"]])):
            raise _Rejected("业务账号与问题件平台不匹配。")
        base = {key: value for key, value in args.items() if key != "account_id"}
    if name not in NAMES or not _SCHEMAS[name].is_valid(base) or type(args.get("page", 1)) is not int:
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


def _problem_id(platform, identifier):
    # The original Ronghui register also returns 16-byte record IDs in padded Base64.
    # Keep the exact source text in the internal form and never accept it from the caller.
    return isinstance(identifier, str) and (
        re.fullmatch("[a-zA-Z0-9_-]{1,128}", identifier) is not None or (
            platform == "ronghui" and re.fullmatch(r"[A-Za-z0-9+/]{22}==", identifier) is not None))


def _ref(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _timestamp(value):
    if not value:
        return None
    if not valid_timestamp(value):
        raise _Rejected("原平台日期无法核对。")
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
    return problem_data(result, action, params)


def problem_data(result, action, params):
    _require(isinstance(result, dict))
    if result.get("ok") is not True or result.get("error"):
        raise _Rejected(str(query_failure(result.get("error_code"))))
    data = result.get("data")
    _require(isinstance(data, dict) and data.get("ok") is True and not data.get("error")
             and data.get("action") == action and data.get("platform") == params["platform"]
             and data.get("account_id") == params["account_id"])
    return data


async def _problems(name, args, business, principal, connection_factory, access, refresh_access):
    scoped = "account_id" in args

    async def accounts():
        keys = await call_blocking(_accounts, connection_factory, args["platform"], timeout_sec=8)
        if not scoped:
            return keys
        current = await asyncio.wait_for(refresh_access(), timeout=5) if refresh_access else None
        if (not allowed(current, name) or not reports.allowed(current)
                or current.person_id != access.person_id):
            raise _Rejected("当前人员的报表或客服权限已变化，未返回问题件结果。")
        if args["account_id"] not in keys:
            raise _Rejected("指定账号未列入当前客服范围，请核对后台配置。")
        return [args["account_id"]]

    async def read(action, params):
        data = await _direct(business, principal, action, params)
        if scoped:
            # Recheck between the list and detail, and before projecting either response.
            await accounts()
        return data

    return await _problem_records(args, principal["actor_id"], await accounts(), read)


async def problem_details(args, actor_id, read):
    """Private Console requests can inspect all matches for one selected service account."""
    args = _validate(PROBLEMS, args)
    _require("account_id" in args and actor_id)
    return await _problem_records(args, actor_id, [args["account_id"]], read, inspect_all=True)


async def _problem_records(args, actor_id, accounts, read, *, inspect_all=False):
    platform, number = args["platform"], args["waybill_no"]
    source = _DIRECTIONS[platform][args["direction"]]
    found = {}
    confirmed = True
    query = {key: args[key] for key in ("platform", "waybill_no", "date_from", "date_to", "direction")}
    scoped = "account_id" in args
    if scoped:
        _require(accounts == [args["account_id"]])
        query["account_id"] = args["account_id"]
    for account in accounts:
        params = {**query, "account_id": account, "page": 1, "rows": PAGE_SIZE}
        if scoped and platform == "ronghui":
            params["current_site_only"] = True
        data = await read("query", params)
        rows, stats = data.get("rows"), data.get("stats")
        _require(isinstance(rows, list) and isinstance(stats, dict) and type(stats.get("returned")) is int
                 and stats["returned"] == len(rows) and type(stats.get("total")) is int)
        hidden = stats.get("site_hidden", 0)
        _require(type(hidden) is int and 0 <= hidden and len(rows) + hidden <= PAGE_SIZE)
        if stats["total"] > PAGE_SIZE:
            raise _Rejected("同票问题件超过一页，请缩小日期范围。")
        _require(stats["total"] == len(rows) + hidden)
        # Yunda's normal list may report the row count in lieu of an upstream total.
        # Retain positive matches but never infer a confirmed "no matches" from it.
        confirmed &= stats.get("total_authoritative") is True
        if scoped:
            _require(confirmed and not hidden and (platform != "ronghui" or stats.get("current_site_only") is True))
        for row in rows:
            _require(isinstance(row, dict) and row.get("platform") == platform and row.get("account_id") == account
                     and row.get("source_direction") == source and row.get("waybill_no") == number)
            identifier = row.get("external_id")
            _require(_problem_id(platform, identifier))
            if not legacy_customer_problem_included(row, account_login=row.get("account_login")):
                _require(not scoped)
                continue
            when = _timestamp(row.get("registered_at"))
            _require(when and args["date_from"] <= when[:10] <= args["date_to"])
            reference = _ref(actor_id, query, account, identifier)
            _require(reference not in found)
            public = {"problem_ref": reference, "registered_at": when, "state": problem_state(row.get("status"))}
            target = {"platform": platform, "waybill_no": number, "source_direction": source,
                      "external_id": identifier, "account_id": account}
            found[reference] = (public, target)
    if len(found) > PAGE_SIZE:
        raise _Rejected("同票问题件超过 20 条，请缩小日期范围。")
    if "problem_ref" in args:
        pair = found.get(args["problem_ref"])
        if pair is None:
            raise _Rejected("当前已授权范围未找到该问题件引用，请先按相同条件重新查询。")
        summary, target = pair
        detail = await read("detail", target)
        return {**query, **summary, **_detail(detail, target, require_number=scoped)}
    if not found and not confirmed:
        raise _Rejected("原平台未提供可核验的问题件总数，无法确认有无记录。")
    items = []
    for summary, target in found.values():
        if inspect_all:
            detail = await read("detail", target)
            summary = {**summary, **_detail(detail, target, require_number=True)}
        items.append(summary)
    return {**query, "complete": confirmed, "returned": len(items), "items": items}


def _detail(data, target, *, require_number=False):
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
             and type(details.get("prob_main_id")) in (str, int)
             and str(details["prob_main_id"]) == target["external_id"])
    numbers = [details.get(key) for key in ("ship_no", "LogisticsId") if details.get(key) not in (None, "")]
    _require((not require_number or numbers) and all(number == target["waybill_no"] for number in numbers))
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
            "state": problem_state(row.get("status_label")), "occurred_at": _timestamp(row.get("occurred_at")),
            "deadline": _timestamp(row.get("deadline"))}


async def _inbox(name, args, *, project_item=None):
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
    offset = (page - 1) * PAGE_SIZE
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
        items = items[offset:offset + PAGE_SIZE]
    else:
        _require(data.get("status") == "ok" and data.get("system") == system and data.get("category_id") == category
                 and data.get("stale") is False and data.get("refreshing") is False
                 and type(data.get("page")) is int and data["page"] == page and data.get("page_size") == PAGE_SIZE
                 and data.get("has_more") is (offset + PAGE_SIZE < total))
        _require(len(items) == max(0, min(PAGE_SIZE, total - offset)))
    projected = [_item(row, category, args) for row in items]
    _require(len({item["item_ref"] for item in projected}) == len(projected))
    if project_item is not None:
        projected = [project_item(row, item) for row, item in zip(items, projected)]
    if name != CASES:
        _require(all(item["occurred_at"] for item in projected))
        projected = [item for item in projected if args["date_from"] <= item["occurred_at"][:10] <= args["date_to"]]
    return {**args, **({"source_total": total} if project_item is not None else {}),
            "items": projected, "returned": len(projected), "page": page,
            "has_more_source_pages": offset + PAGE_SIZE < total, "complete": page == 1 and total <= PAGE_SIZE}


async def execute(name, arguments, *, business, principal, access, connection_factory, project_item=None,
                  refresh_access=None):
    if (not allowed(access, name) or not isinstance(principal, dict) or principal.get("actor_type") != "mcp"
            or principal.get("authenticated_by") != "mcp_client" or principal.get("roles") != ["admin"]
            or not re.fullmatch("[1-9][0-9]{0,19}", str(principal.get("actor_id", "")))):
        raise ToolProblem("当前身份无权读取此售后范围。")
    args = _validate(name, arguments)
    if "account_id" in args and not reports.allowed(access):
        raise ToolProblem("当前身份无权按业务账号读取原站问题件。")
    try:
        if name in (PROBLEMS, DETAIL):
            data = await _problems(name, args, business, principal, connection_factory, access, refresh_access)
        else:
            data = (await _inbox(name, args, project_item=project_item) if project_item
                    else await _inbox(name, args))
        return {"status": "read", "executed": False, **data}
    except _Rejected:
        raise
    except (TimeoutError, asyncio.TimeoutError):
        raise query_failure("QUERY_TIMEOUT") from None
    except Exception as exc:
        raise query_failure(getattr(exc, "code", None)) from None
