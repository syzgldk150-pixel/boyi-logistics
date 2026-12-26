"""Closed MCP projections of live Direct reads. No raw platform or label payload leaves here."""
from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from datetime import date
from typing import Any
from uuid import uuid4

from agent.boyi_mcp import ToolProblem
from agent.tms_runtime.direct_execution import call_blocking
from agent.tracking_number_validation import validate_tracking_number
from shared.logistics_tables import waybill_table
from shared.waybill_codes import is_child_like_tracking

_TRACKING_TYPES = {"ronghui": "ronghui_tms", "yunda": "yunda", "best": "best"}
_TWO_PLATFORMS = ["ronghui", "yunda"]
_PAGE_SIZE = 20
_DAY = {"type": "string", "format": "date", "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"}
_NO = {"type": "string", "minLength": 1, "maxLength": 40, "pattern": "^[a-zA-Z0-9]+$"}
_OPERATIONS = {
    "query_tracking": "tracking_query",
    "query_receipts": "receipts-query",
    "query_delivery_photos": "waybill-photos",
    "inspect_print_label": "platform-waybill-print",
}


def _tool(name: str, description: str, **properties: dict) -> dict:
    platforms = list(_TRACKING_TYPES) if name == "query_tracking" else _TWO_PLATFORMS
    fields = {"platform": {"type": "string", "enum": platforms}, **properties}
    return {"name": name, "description": description, "inputSchema": {
        "type": "object", "additionalProperties": False,
        "properties": fields, "required": [key for key in fields if key != "page"],
    }}


TOOLS = [
    _tool("query_tracking", "按平台和单号实时查韵达、融辉、百世扫描轨迹。签收扫描仅供核对，不代替交付凭证。",
          waybill_no=_NO),
    _tool("query_delivery_photos", "只查融辉或韵达一票的签收图、回单图可用数量（各至多 12 张），不返回原图或链接。",
          waybill_no=_NO),
    _tool("query_receipts", "按主单号查融辉寄件或派件、韵达寄件回单。首尾在内最多 7 天，每页 20 条。complete 表示本页包含全部结果。",
          waybill_no=_NO, direction={"type": "string", "enum": ["send", "receive"]}, date_from=_DAY, date_to=_DAY,
          page={"type": "integer", "minimum": 1, "default": 1}),
    _tool("inspect_print_label", "只检查已入库融辉或韵达寄件原站面单能否生成。不打印、不写打印记录、不返回面单。",
          waybill_no=_NO),
]
_SCHEMAS = {tool["name"]: tool["inputSchema"] for tool in TOOLS}


def _params(name: str, arguments: dict) -> dict:
    schema = _SCHEMAS.get(name)
    if (schema is None or not isinstance(arguments, dict)
            or set(arguments) - schema["properties"].keys() or not set(schema["required"]) <= arguments.keys()):
        raise ToolProblem("查询工具或参数范围无效。")
    platform = arguments["platform"]
    if platform not in schema["properties"]["platform"]["enum"]:
        raise ToolProblem("该平台暂不支持此查询。")
    number = arguments["waybill_no"]
    if not isinstance(number, str) or len(number) > _NO["maxLength"] or not re.fullmatch(_NO["pattern"], number):
        raise ToolProblem("运单号仅允许字母和数字。")
    checked = validate_tracking_number(number, provider_hint=platform)
    if not checked.ok:
        raise ToolProblem(checked.error)
    if name == "query_tracking":
        return {**checked.params(), "decrypt_masked": False}
    if platform == "ronghui" and is_child_like_tracking(checked.tracking_number):
        raise ToolProblem("面单、签收图和回单查询需要主单号。")
    if name == "query_receipts":
        direction = arguments["direction"]
        if direction not in ("send", "receive") or (platform == "yunda" and direction == "receive"):
            raise ToolProblem("回单方向无效，韵达仅支持寄件回单。")
        page = arguments.get("page", 1)
        if type(page) is not int or page < 1:
            raise ToolProblem("页码必须为正整数。")
        try:
            start, end = (date.fromisoformat(arguments[key]) for key in ("date_from", "date_to"))
        except (TypeError, ValueError):
            raise ToolProblem("回单日期应为有效的 YYYY-MM-DD。") from None
        if (start.isoformat() != arguments["date_from"] or end.isoformat() != arguments["date_to"]
                or not 0 <= (end - start).days < 7):
            raise ToolProblem("回单查询需按 YYYY-MM-DD 顺序指定起止日期，最多 7 天。")
        return {"platform": platform, "direction": direction, "exact_waybill_no": checked.tracking_number,
                "date_from": start.isoformat(), "date_to": end.isoformat(), "page": page, "page_size": _PAGE_SIZE}
    return {"platform": platform, "waybill_no": checked.tracking_number}


class _QueryError(ToolProblem):
    """Only raised locally with a constant, safe message."""


def _require(condition: Any) -> None:
    if not condition:
        raise _QueryError("业务响应不完整或与目标不一致，未采用结果。")


def _print_target(connection_factory, platform: str, waybill_no: str) -> dict:
    # The account and date belong to the single synchronized row. Never accept
    # these fields from MCP or pick a default if synchronization is missing.
    with connection_factory() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                f"SELECT waybill_no, open_date, source_account_id, status FROM {waybill_table(platform)} "
                "WHERE source = %s AND waybill_no = %s LIMIT 2", (platform, waybill_no))
            rows = cursor.fetchall()
    if len(rows) != 1 or rows[0].get("waybill_no") != waybill_no:
        raise _QueryError("未找到唯一匹配的已同步运单，无法检查面单。")
    row = rows[0]
    if row.get("status") not in ("pending", "in_transit", "signed"):
        raise _QueryError("运单已作废或状态不明，无法检查面单。")
    account = row.get("source_account_id")
    if not isinstance(account, str) or not account.strip():
        raise _QueryError("运单未记录同步账号，无法检查面单。")
    day = str(row.get("open_date") or "")[:10]
    if day or platform == "yunda":
        try:
            day = date.fromisoformat(day).isoformat()
        except ValueError:
            raise _QueryError("无法确定运单开单日期。") from None
    return {"platform": platform, "waybill_no": waybill_no, "account_id": account, "open_date": day}


# Avoid exposing descriptions, employee names, contact details, delivery addresses,
# payment fields, label drawing commands, images and upstream diagnostic text.
_STATUS = frozenset("""
收件 揽件 揽收 已揽收 已揽件 开单 已开单 装车 发件 发车 发往 发运 装包 到件 到达 已到达 卸车 中转
运输中 运输 在途 派送 派件 派件中 派送中 待派送 签收 已签收 未签收 正常签收 异常签收 拒签 签收失败
问题件 问题 留仓 分拣 分拨 退件 退回 机叉装车 机叉卸车 已作废 已取消 未审核 待客方审核 已返单 待返单
待签回 已签回 已返回 已回单 未返单 已审核 待审核 审核通过 审核拒绝 审核未通过 审核不通过 已驳回
目的分拨已发 已上传 未上传 已确认 未确认 是 否
""".split())


def _status(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    if all(part in _STATUS or re.fullmatch("[0-9]{1,3}", part) for part in value.split("、")):
        return value
    return None


def _scan(row: dict) -> dict:
    _require(isinstance(row, dict))
    timestamp = row.get("scan_time") or None
    if timestamp:
        _require(isinstance(timestamp, str) and re.fullmatch(
            r"[0-9]{4}[-/][0-9]{1,2}[-/][0-9]{1,2}[ T][0-9]{1,2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?", timestamp))
    station = row.get("scan_station")
    if (not isinstance(station, str) or not re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9（）()· -]{1,48}", station)
            or re.search("[0-9]{5}", station)
            or not station.endswith(("站", "点", "场", "部", "中心", "公司", "分拨", "仓", "仓库", "网格"))):
        station = None
    return {"time": timestamp, "station": station, "status": _status(row.get("scan_type") or row.get("status"))}


def project_tracking(data: dict, params: dict) -> dict:
    """Share the same closed response and exact target checks with chat reads."""
    _require(isinstance(data, dict) and data.get("ok") is not False and not data.get("error"))
    platform, number = params["provider"], params["tracking_number"]
    _require(data.get("type") == _TRACKING_TYPES[platform] and data.get("tracking_number") == number)
    rows, summary = data.get("route_rows"), data.get("summary")
    _require(isinstance(rows, list) and isinstance(summary, dict)
             and type(summary.get("route_count")) is int and summary["route_count"] == len(rows))
    if platform == "best":
        _require(type(data.get("found")) is bool and (data["found"] or not rows))
    routes = [_scan(row) for row in rows]
    return {"platform": platform, "waybill_no": number, "scan_count": len(routes), "scans": routes,
            "latest_status": _status(summary.get("status")), "data_status": (
                "no_data" if data.get("found") is False else "ok" if routes else "no_scans")}


def _receipt_row(row: dict, params: dict) -> dict:
    _require(isinstance(row, dict) and row.get("platform") == params["platform"]
             and row.get("direction") == params["direction"] and row.get("waybill_no") == params["exact_waybill_no"])
    numbers = {key: row.get(key) or None for key in ("waybill_no", "receipt_no")}
    _require(any(numbers.values()) and all(not value or (isinstance(value, str)
             and re.fullmatch("[a-zA-Z0-9-]{1,64}", value)) for value in numbers.values()))
    count = row.get("photo_count")
    _require(type(count) is int and count >= 0)
    return {"platform": params["platform"], "direction": params["direction"], **numbers,
            "photo_count": count, "receipt_status": _status(row.get("receipt_status")),
            "audit_status": _status(row.get("audit_status")), "signed_confirmed": _status(row.get("signed_confirmed"))}


def _receipts(data: dict, params: dict) -> dict:
    rows, page_info = data.get("rows"), data.get("pagination")
    page = params["page"]
    _require(data.get("complete") is True and isinstance(rows, list) and isinstance(page_info, dict)
             and page_info.get("page") == page and page_info.get("page_size") == _PAGE_SIZE)
    total = page_info.get("total")
    _require(type(total) is int and total >= 0 and len(rows) == min(_PAGE_SIZE, max(0, total - (page - 1) * _PAGE_SIZE)))
    return {"platform": params["platform"], "direction": params["direction"], "waybill_no": params["exact_waybill_no"],
            "date_from": params["date_from"], "date_to": params["date_to"], "page": page, "page_size": _PAGE_SIZE,
            "total": total, "has_next": page * _PAGE_SIZE < total,
            "complete": page == 1 and len(rows) == total,
            "rows": [_receipt_row(row, params) for row in rows], "data_status": "ok" if total else "no_data"}


def _project(name: str, data: dict, params: dict) -> dict:
    if name == "query_tracking":
        return project_tracking(data, params)
    _require(isinstance(data, dict) and data.get("ok") is not False and not data.get("error"))
    if name == "query_receipts":
        return _receipts(data, params)
    target = {key: params[key] for key in ("platform", "waybill_no")}
    _require(all(data.get(key) == value for key, value in target.items()))
    if name == "inspect_print_label":
        _require(isinstance(data.get("calls"), list) and data["calls"])
        return {**target, "label_ready": True, "print_requested": False,
                "source_account_bound": True, "matched_count": 1, "voided": False,
                **({"open_date": params["open_date"]} if params["open_date"] else {})}
    _require(name == "query_delivery_photos")
    failed = bool(data.get("receipt_error"))
    for key in ("sign_photos", "receipt_photos"):
        photos = data.get(key)
        _require(isinstance(photos, list) and all(isinstance(url, str) and url for url in photos))
    return {**target, "sign_photo_count": len(data["sign_photos"]),
            "receipt_photo_count": None if failed else len(data["receipt_photos"]),
            "data_status": "partial" if failed else "ok",
            "receipt_error": "原平台回单图片读取失败。" if failed else None}


def query_failure(code: Any) -> _QueryError:
    if code in ("AUTH_REQUIRED", "AUTH_PENDING_CODE", "BLOCKED_LOGIN", "ACCOUNT_DISABLED",
                "ACCOUNT_NOT_FOUND", "ACCOUNT_BINDING_INVALID"):
        return _QueryError("业务账号不可用或需要登录，请在博益后台检查账号及验证状态。")
    if code in ("QUERY_TIMEOUT", "BUSINESS_RESOURCE_BUSY", "PLATFORM_UNREACHABLE"):
        return _QueryError("业务接口繁忙、超时或无法连接，本次未取得结果。")
    if code in ("TRUSTED_CONSOLE_ACTOR_REQUIRED", "BUSINESS_PERMISSION_REQUIRED", "PERMISSION_DENIED"):
        return _QueryError("当前身份没有这项业务查询权限。")
    if code in ("INCOMPLETE_RECEIPT_QUERY", "INVALID_RECEIPT_ROW", "AMBIGUOUS_RECEIPT_ROWS"):
        return _QueryError("平台回单数据不完整或身份不唯一，未采用结果。")
    return _QueryError("原平台或业务服务查询失败，未取得可信结果。")


def receipt_params(arguments: dict) -> dict:
    """Use the same exact, single-platform scope for chat and MCP."""
    return _params("query_receipts", arguments)


def project_receipts(result: Mapping, params: dict) -> dict:
    if not isinstance(result, Mapping):
        raise _QueryError("回单查询未返回可信结果。")
    if result.get("ok") is not True or result.get("error"):
        raise query_failure(result.get("error_code"))
    return _project("query_receipts", result.get("data"), params)


async def execute(name: str, arguments: dict, *, business, principal: Mapping[str, Any],
                  waybill_connection=None) -> dict:
    """The caller checks live business.query, client access and the bound principal."""
    params = _params(name, arguments)
    if (not isinstance(principal, Mapping) or not principal.get("actor_id")
            or not set(principal.get("roles") or ()) & {"admin", "super_admin"}):
        raise query_failure("TRUSTED_CONSOLE_ACTOR_REQUIRED")
    try:
        if name == "inspect_print_label":
            if waybill_connection is None:
                raise _QueryError("未接入运单数据源，不能检查面单。")
            params = await call_blocking(_print_target, waybill_connection, params["platform"],
                                         params["waybill_no"], timeout_sec=10)
        result = await business.invoke(_OPERATIONS[name], params, principal=principal,
                                       request_id=str(uuid4()), timeout_sec=60)
        _require(isinstance(result, dict))
        if result.get("ok") is not True or result.get("error"):
            raise query_failure(result.get("error_code"))
        return _project(name, result.get("data"), params)
    except _QueryError:
        raise
    except (TimeoutError, asyncio.TimeoutError):
        raise query_failure("QUERY_TIMEOUT") from None
    except Exception as exc:
        # DirectBusinessError, SQL and upstream exceptions can contain raw data.
        raise query_failure(getattr(exc, "code", None)) from None
