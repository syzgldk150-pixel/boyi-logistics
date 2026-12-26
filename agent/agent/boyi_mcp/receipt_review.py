"""Compare a single receipt row with the live, waybill-scoped photo counts. Never audit it."""
from __future__ import annotations

import asyncio
import re

from jsonschema import Draft202012Validator

from agent.boyi_mcp import ToolProblem, queries, transport
from agent.tms_runtime.waybill_photos import MAX_PHOTOS
from shared.driver_dispatch import receipt_code
from shared.identity_permissions import AGENT, CONSOLE
from shared.identity_routes import business_permission

NAME = "review_receipt_evidence"
REQUIRES = frozenset({"query_receipts", "query_delivery_photos", "precheck_receipt"})
_RECEIPT = r"^[a-zA-Z0-9][a-zA-Z0-9-]{0,63}$"
_FIELDS = queries._SCHEMAS["query_receipts"]["properties"]
TOOLS = [queries._tool(
    NAME, "按平台、主单号、回单号和方向复核融辉寄派或韵达寄件回单，首尾含在内最多 7 天。"
          "只核对唯一记录、原站可见审核状态及图片数量，不查看图像内容、不验签、不审批、不归档。",
    **{field: _FIELDS[field] for field in ("waybill_no", "direction", "date_from", "date_to")},
    receipt_no={"type": "string", "pattern": _RECEIPT, "maxLength": 64},
)]
_VALIDATOR = Draft202012Validator(TOOLS[0]["inputSchema"])
_NOTICE = ("仅复核查询范围内的回单记录与整票可见图片数量。数量相同不能证明同一张图、签字有效或照片内容合格。"
           "本工具不审核、不上传、不归档，需查看原图或作审核决定时请人工处理。")
_AUDIT = {
    "审核通过": "approved", "审核未通过": "rejected", "审核不通过": "rejected",
    "审核拒绝": "rejected", "已驳回": "rejected", "待审核": "pending",
    "待客方审核": "pending", "未审核": "unreviewed", "已审核": "reviewed_without_outcome",
}


def allowed(access, name=NAME):
    return bool(name == NAME and access and access.active and access.person_id
                and access.for_channel(AGENT).allows("business.query")
                and all(access.for_channel(CONSOLE).allows(business_permission(op))
                        for op in ("receipts-query", "waybill-photos")))


def _scope(arguments):
    if not _VALIDATOR.is_valid(arguments):
        raise ToolProblem("请仅提供平台、主单号、回单号、方向和起止日期。")
    receipt = arguments["receipt_no"]
    if (not re.fullmatch(_RECEIPT, receipt)
            or (arguments["platform"] == "ronghui" and not receipt_code(receipt))):
        raise ToolProblem("请提供有效的原平台回单号。")
    query = {k: v for k, v in arguments.items() if k != "receipt_no"}
    query["waybill_no"] = queries.receipt_params(query)["exact_waybill_no"]
    return query


async def execute(name, arguments, *, access, principal, business, refresh_access):
    if (not allowed(access, name) or not isinstance(principal, dict) or principal.get("actor_type") != "mcp"
            or principal.get("authenticated_by") != "mcp_client" or principal.get("roles") != ["admin"]
            or not re.fullmatch("[1-9][0-9]{0,19}", str(principal.get("actor_id", ""))) or not refresh_access):
        raise ToolProblem("未取得回单复核查询权限。")
    query = _scope(arguments)
    target = {key: query[key] for key in ("platform", "waybill_no")}
    check = {**target, "receipt_no": arguments["receipt_no"], "direction": query["direction"]}
    result = {**query, "receipt_no": arguments["receipt_no"], "executed": False, "approval_submitted": False,
              "notice": _NOTICE, "missing": [], "audit_state": "unknown", "photo_counts_match": None}

    async def read(tool, params):
        try:
            return await asyncio.wait_for(queries.execute(
                tool, params, business=business, principal=principal), timeout=32)
        except asyncio.TimeoutError:
            raise ToolProblem("原站查询超时，未取得完整复核结果。") from None

    records = await read("query_receipts", query)
    total, rows = records["total"], records["rows"]
    if any(records.get(key) != value for key, value in query.items()):
        raise ToolProblem("回单查询范围或运单身份不匹配。")
    result["record_count"] = total
    if not records["complete"] or records["has_next"] or total != len(rows):
        return {**result, "status": "incomplete", "missing": ["complete_records"]}
    precheck = transport.execute("precheck_receipt", {**check, "total": total, "rows": rows})
    result["blockers"] = precheck["blockers"]
    if not total:
        return {**result, "status": "no_data", "missing": ["receipt_record"]}
    if total != 1 or precheck.get("matched_count") != 1:
        return {**result, "status": "ambiguous", "missing": ["unique_record"]}
    row = rows[0]
    if not row["receipt_no"] or row["receipt_no"].upper() != check["receipt_no"].upper():
        return {**result, "status": "identity_unconfirmed", "missing": ["matching_receipt_no"]}

    # A receipt movement status, a bare number or a generic 已审核 does not establish approval.
    audit = _AUDIT.get(row["audit_status"], "unknown")
    result.update(receipt_status=row["receipt_status"], audit_status=row["audit_status"],
                  audit_state=audit, platform_sign_status=row["signed_confirmed"],
                  record_photo_count=row["photo_count"])
    missing = result["missing"]
    if audit == "unknown":
        missing.append("audit_status")
    if not row["photo_count"]:
        missing.append("record_photos")
    try:
        fresh = await asyncio.wait_for(refresh_access(), timeout=5)
    except Exception:
        fresh = None
    if not allowed(fresh) or fresh.person_id != access.person_id:
        raise ToolProblem("复核权限或人员绑定已变化，已停止查询。")
    try:
        photos = await read("query_delivery_photos", target)
    except ToolProblem:
        return {**result, "status": "incomplete", "missing": [*missing, "photo_query"],
                "message": "图片查询失败，不能据此判定无图。"}
    if any(photos.get(key) != value for key, value in target.items()):
        raise ToolProblem("图片查询平台或主单号不匹配。")
    visible = photos["receipt_photo_count"]
    result.update(visible_sign_photo_count=photos["sign_photo_count"], visible_receipt_photo_count=visible)
    if photos["data_status"] != "ok" or visible is None:
        missing.append("receipt_photo_query")
    elif visible >= MAX_PHOTOS:
        missing.append("uncapped_receipt_count")
    else:
        result["photo_counts_match"] = visible == row["photo_count"]
        if visible == 0:
            missing.append("visible_receipt_photos")
    if result["photo_counts_match"] is False:
        result["status"] = "count_mismatch"
    else:
        result["status"] = "incomplete" if missing or result["blockers"] else "cross_checked"
    return result
