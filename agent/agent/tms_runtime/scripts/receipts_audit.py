"""Receipt audit target."""

from __future__ import annotations

import datetime as dt
import json
import re
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from agent.tms_runtime.account_contracts import PRICE_SESSION_PROFILE

try:
    from agent.tms_runtime.errors import TMSAuthStateError
except Exception:  # pragma: no cover - allows isolated script tests without FastAPI deps.
    class TMSAuthStateError(RuntimeError):
        def __init__(self, code: str, message: str):
            super().__init__(message)
            self.code = str(code or "AUTH_REQUIRED").strip() or "AUTH_REQUIRED"


SUPPORTED_PLATFORMS = {"ronghui", "yunda"}
AUDIT_STATUS_BY_RESULT = {
    "passed": "审核通过",
    "passed_no_return": "审核通过",
    "failed": "审核不通过",
}
RONGHUI_ORIGIN = "https://tms.ronghuiwl.com"
RONGHUI_SAVE_TABLES_URL = f"{RONGHUI_ORIGIN}/dataOperation/saveTables"
# 融辉“寄方审核”弹窗的“审核通过(无需返单)”（2026-12-03 原页只读核对）：AUDIT_STATUS 同为 2，另带 BL_FINISH=1；
# 保存成功后原页再以 TAB_BILL_UPT 把该运单的 RETURNBILL_STATUS 改为“已完结”。只有寄方回单跟踪有此选项。
NO_RETURN_RESULT = "passed_no_return"
RONGHUI_FINISHED_RETURN_STATUS = "已完结"
RONGHUI_SEND_RETURN_LIST_URL = f"{RONGHUI_ORIGIN}/dataQuery/findPageByCallId"
RONGHUI_SEND_RETURN_CALL_ID = "FIND_SEND_RETURN_PROCESS"
RONGHUI_SESSION_PROFILE = PRICE_SESSION_PROFILE
RONGHUI_AUDIT_MENU_BY_DIRECTION = {
    "send": ("2910", "寄方回单跟踪"),
    "receive": ("2911", "派方回单处理"),
}
# 韵达寄件回单页（mailing/index.html）的“审核通过/审核不通过”按钮：表单 Id/Audit_Status/Audit_Reason，
# 列表 Audit_Status 1=审核通过 2=审核不通过 3=待审核 4=无需审核；到件回单页没有审核按钮。
YUNDA_AUDIT_PATH = "/ky_inms/public/index.php/business/waybill/mailing/audit.html"
YUNDA_AUDIT_STATUS_BY_RESULT = {"passed": "1", "failed": "2"}
YUNDA_AUDIT_NOT_REQUIRED = "4"


def get_session_broker(profile_name: str):
    from agent.tms_runtime.session_broker import get_session_broker as build_broker

    return build_broker(profile_name)


def resolve_yunda_session_profile() -> str:
    from agent.tms_runtime.account_manager import resolve_account_params

    account = resolve_account_params({}, default_system="yunda", default_purpose="")
    return _clean_text(account.get("session_profile")) if account.get("account_id") else ""


def fetch_ronghui_process_rows(
    session: Any,
    row: dict[str, Any],
    *,
    headers: dict[str, str],
    timeout_sec: int,
) -> list[dict[str, Any]]:
    from agent.tms_runtime.scripts.receipts_sync import _fetch_ronghui_process_rows

    return _fetch_ronghui_process_rows(session, row, headers=headers, timeout_sec=timeout_sec)


def resolve_ronghui_entry_url(session: Any, *, entry_menu_id: str, entry_menu_text: str) -> str:
    from agent.tms_runtime.scripts.ronghui_waybill_proxy import _resolve_entry_url

    return _resolve_entry_url(session, entry_menu_id=entry_menu_id, entry_menu_text=entry_menu_text)


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def _normalize_platform(value: Any) -> str:
    text = _clean_text(value).lower()
    aliases = {
        "融辉": "ronghui",
        "rh": "ronghui",
        "ronghui": "ronghui",
        "韵达": "yunda",
        "yd": "yunda",
        "yunda": "yunda",
    }
    return aliases.get(text, text)


def _safe_business_params(params: dict[str, Any]) -> dict[str, str]:
    return {
        "receipt_id": _clean_text(params.get("receipt_id") or params.get("id")),
        "platform": _normalize_platform(params.get("platform")),
        "direction": _clean_text(params.get("direction")),
        "result": _clean_text(params.get("result")).lower(),
        "reason": _clean_text(params.get("reason")),
        "waybill_no": _clean_text(params.get("waybill_no")),
        "receipt_no": _clean_text(params.get("receipt_no")),
        "return_waybill_no": _clean_text(params.get("return_waybill_no")),
    }


def _has_identifier(params: dict[str, str]) -> bool:
    return bool(params["waybill_no"] or params["receipt_no"] or params["return_waybill_no"])


def _js_unescape(value: str) -> str:
    if not value:
        return ""

    def replace_unicode(match: re.Match[str]) -> str:
        return chr(int(match.group(1), 16))

    text = re.sub(r"%u([0-9A-Fa-f]{4})", replace_unicode, value)
    return unquote(text)


def _read_user_info_cookie(session: Any) -> dict[str, Any]:
    raw = ""
    cookies = getattr(session, "cookies", None)
    if cookies is not None:
        try:
            raw = cookies.get("userInfo") or cookies.get("USER_INFO") or ""
        except Exception:
            raw = ""
    if not raw:
        return {}
    try:
        decoded = _js_unescape(str(raw))
        payload = json.loads(decoded)
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _first_text(source: dict[str, Any], *keys: str) -> str:
    if not isinstance(source, dict):
        return ""
    lowered = {str(key).lower(): value for key, value in source.items()}
    for key in keys:
        value = _clean_text(source.get(key))
        if value:
            return value
        value = _clean_text(lowered.get(str(key).lower()))
        if value:
            return value
    return ""


def _utc_iso_millis() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _ronghui_audit_auth_headers(session: Any, direction: str) -> tuple[dict[str, str] | None, str]:
    menu_id, menu_text = RONGHUI_AUDIT_MENU_BY_DIRECTION.get(
        _clean_text(direction) or "send",
        RONGHUI_AUDIT_MENU_BY_DIRECTION["send"],
    )
    try:
        entry_url = resolve_ronghui_entry_url(session, entry_menu_id=menu_id, entry_menu_text=menu_text)
    except Exception as exc:
        return None, f"融辉审核页面鉴权参数获取失败：{exc}"

    query = parse_qs(urlparse(entry_url).query, keep_blank_values=True)
    authentication_key = _clean_text((query.get("authenticationKey") or [""])[0])
    page_id = _clean_text((query.get("pageId") or [""])[0])
    if not authentication_key or not page_id:
        return None, "融辉审核页面缺少 authenticationKey/pageId，无法提交保存请求。"
    return {"authenticationKey": authentication_key, "pageId": page_id}, ""


def _ronghui_process_query_row(params: dict[str, Any]) -> dict[str, Any]:
    raw_payload = params.get("raw_payload")
    raw = raw_payload if isinstance(raw_payload, dict) else {}
    return {
        "BILL_CODE": _first_text(raw, "BILL_CODE", "BILLCODE", "BILL_NO", "bill_code")
        or _clean_text(params.get("waybill_no")),
        "R_BILLCODE": _first_text(raw, "R_BILLCODE", "RETURN_BILL_CODE", "RECEIPT_NO", "receipt_no")
        or _clean_text(params.get("receipt_no")),
    }


def _has_ronghui_process_guid(params: dict[str, Any]) -> bool:
    raw_payload = params.get("raw_payload")
    raw = raw_payload if isinstance(raw_payload, dict) else {}
    return bool(_first_text(raw, "GUID", "guid", "PROCESS_RECORD_ID", "process_record_id"))


def _select_ronghui_process_row(
    rows: list[dict[str, Any]],
    *,
    bill_code: str,
    receipt_no: str,
) -> tuple[dict[str, Any] | None, str]:
    candidates = [
        row
        for row in rows
        if _first_text(row, "BILL_CODE", "BILLCODE", "BILL_NO") == bill_code
        and _first_text(row, "GUID", "PROCESS_RECORD_ID")
    ]
    if receipt_no:
        receipt_matches = [
            row
            for row in candidates
            if _first_text(row, "R_BILLCODE", "RETURN_BILL_CODE", "RECEIPT_NO") in {"", receipt_no}
        ]
        if receipt_matches:
            candidates = receipt_matches

    if len(candidates) == 1:
        return candidates[0], ""
    if not candidates:
        return None, "未查到可用于保存审核结果的融辉处理记录 GUID。"

    pending = [
        row
        for row in candidates
        if _first_text(row, "AUDIT_STATUS", "AUDIT_STATUS_TEXT") in {"1", "待审核", "待寄方审核", "待派方审核"}
    ]
    if len(pending) == 1:
        return pending[0], ""
    return None, f"查到 {len(candidates)} 条融辉处理记录，无法唯一确定要保存审核结果的记录。"


def _resolve_ronghui_process_payload(
    params: dict[str, Any],
    session: Any,
    *,
    headers: dict[str, str],
    timeout_sec: int,
) -> tuple[dict[str, Any] | None, str]:
    if _has_ronghui_process_guid(params):
        return dict(params), ""

    query_row = _ronghui_process_query_row(params)
    bill_code = _clean_text(query_row.get("BILL_CODE"))
    if not bill_code:
        return None, "缺少融辉运单编号，无法查询处理记录 GUID。"

    try:
        rows = fetch_ronghui_process_rows(session, query_row, headers=headers, timeout_sec=timeout_sec)
    except Exception as exc:
        return None, f"融辉处理记录查询失败：{exc}"

    process_row, error = _select_ronghui_process_row(
        rows,
        bill_code=bill_code,
        receipt_no=_clean_text(query_row.get("R_BILLCODE")),
    )
    if process_row is None:
        return None, error

    raw_payload = params.get("raw_payload")
    merged_raw = dict(raw_payload) if isinstance(raw_payload, dict) else {}
    for key in ("GUID", "BILL_CODE", "R_BILLCODE", "REPLY_CONTENT"):
        value = _first_text(process_row, key)
        if value:
            merged_raw[key] = value
    resolved = dict(params)
    resolved["raw_payload"] = merged_raw
    return resolved, ""


def _ronghui_audit_row(params: dict[str, Any], user_info: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    raw_payload = params.get("raw_payload")
    raw = raw_payload if isinstance(raw_payload, dict) else {}
    result = _clean_text(params.get("result")).lower()
    guid = _first_text(raw, "GUID", "guid", "PROCESS_RECORD_ID", "process_record_id")
    bill_code = _first_text(raw, "BILL_CODE", "bill_code", "运单编号(原)") or _clean_text(params.get("waybill_no"))
    reply_content = _first_text(raw, "REPLY_CONTENT", "reply_content", "备注")
    if not guid:
        return None, "缺少融辉处理记录 GUID，无法直连保存审核结果。"
    if not bill_code:
        return None, "缺少融辉运单编号，无法直连保存审核结果。"
    audit_status = "3" if result == "failed" else "2"
    row: dict[str, Any] = {
        "GUID": guid,
        "BILL_CODE": bill_code,
        "REPLY_CONTENT": reply_content,
        "AUDIT_CONTENT": _clean_text(params.get("reason")),
        "AUDIT_STATUS": audit_status,
        "AUDIT_SITE_CODE": _clean_text(user_info.get("loginSiteCode")),
        "AUDIT_SITE": _clean_text(user_info.get("loginSiteName")),
        "AUDIT_MAN_CODE": _clean_text(user_info.get("loginEmpCode")),
        "AUDIT_MAN": _clean_text(user_info.get("loginEmpName") or user_info.get("loginUserName")),
        "AUDIT_TIME": _utc_iso_millis(),
    }
    if result == NO_RETURN_RESULT:
        row["BL_FINISH"] = 1
    missing_user_fields = [
        key
        for key in ("AUDIT_SITE_CODE", "AUDIT_SITE", "AUDIT_MAN_CODE", "AUDIT_MAN")
        if not _clean_text(row.get(key))
    ]
    if missing_user_fields:
        return None, f"缺少融辉登录人字段：{', '.join(missing_user_fields)}。"
    return row, ""


def _safe_response_json(response: Any) -> dict[str, Any]:
    try:
        payload = response.json()
    except Exception:
        text = _clean_text(getattr(response, "text", ""))
        try:
            payload = json.loads(text) if text else {}
        except Exception:
            return {"success": False, "message": text or "融辉保存接口返回非 JSON。"}
    return payload if isinstance(payload, dict) else {"success": False, "message": "融辉保存接口返回格式异常。"}


def _verify_ronghui_audit_readback(
    session: Any,
    query_row: dict[str, Any],
    *,
    headers: dict[str, str],
    timeout_sec: int,
    expected_guid: str,
    expected_bill_code: str,
    expected_audit_status: str,
    expect_finished: bool = False,
) -> tuple[dict[str, Any] | None, str]:
    """Read the saved process row back and match the exact approved entity."""

    try:
        rows = fetch_ronghui_process_rows(
            session,
            query_row,
            headers=headers,
            timeout_sec=timeout_sec,
        )
    except Exception as exc:
        return None, f"Ronghui receipt audit read-back failed: {exc}"

    matches = [
        row
        for row in rows
        if _first_text(row, "GUID", "PROCESS_RECORD_ID") == expected_guid
    ]
    if len(matches) != 1:
        return None, "Ronghui receipt audit read-back did not return one exact GUID match."

    matched = matches[0]
    observed_bill_code = _first_text(matched, "BILL_CODE", "BILLCODE", "BILL_NO")
    observed_audit_status = _first_text(matched, "AUDIT_STATUS", "AUDIT_STATUS_TEXT")
    if observed_bill_code != expected_bill_code or observed_audit_status != expected_audit_status:
        return None, "Ronghui receipt audit read-back did not match BILL_CODE and AUDIT_STATUS."
    if expect_finished and _first_text(matched, "BL_FINISH") != "1":
        return None, "融辉审核记录读回时“无需返单”标记（BL_FINISH）不是 1。"

    return {
        "verified": True,
        "external_id": expected_guid,
        "waybill_no": observed_bill_code,
        "audit_status": observed_audit_status,
        "observed_at": _utc_iso_millis(),
    }, ""


def _audit_ronghui(params: dict[str, Any]) -> dict[str, Any]:
    result = _clean_text(params.get("result")).lower()
    session_profile = _clean_text(params.get("session_profile")) or RONGHUI_SESSION_PROFILE
    timeout_sec = int(params.get("timeout_sec") or 30)
    try:
        session = get_session_broker(session_profile).build_requests_session(validate=False)
    except TMSAuthStateError as exc:
        return _failure(
            platform="ronghui",
            result=result,
            error_code=getattr(exc, "code", "AUTH_REQUIRED") or "AUTH_REQUIRED",
            message=str(exc) or "融辉登录态不可用。",
        )
    except Exception as exc:
        return _failure(
            platform="ronghui",
            result=result,
            error_code="SESSION_UNAVAILABLE",
            message=f"融辉登录态初始化失败：{exc}",
        )

    headers = {
        "Accept": "application/json, text/plain, */*",
        "Origin": RONGHUI_ORIGIN,
        "Referer": f"{RONGHUI_ORIGIN}/widget/home",
        "X-Requested-With": "XMLHttpRequest",
    }
    auth_headers, error_message = _ronghui_audit_auth_headers(session, _clean_text(params.get("direction")) or "send")
    if auth_headers is None:
        return _failure(
            platform="ronghui",
            result=result,
            error_code="RONGHUI_AUDIT_AUTH_HEADER_UNAVAILABLE",
            message=error_message,
        )
    headers.update(auth_headers)

    resolved_params, error_message = _resolve_ronghui_process_payload(
        params,
        session,
        headers=headers,
        timeout_sec=timeout_sec,
    )
    if resolved_params is None:
        return _failure(
            platform="ronghui",
            result=result,
            error_code="MISSING_RONGHUI_AUDIT_FIELDS",
            message=error_message,
        )

    audit_row, error_message = _ronghui_audit_row(resolved_params, _read_user_info_cookie(session))
    if audit_row is None:
        return _failure(
            platform="ronghui",
            result=result,
            error_code="MISSING_RONGHUI_AUDIT_FIELDS",
            message=error_message,
        )

    operation = {
        "beforeAction": None,
        "operationKey": "TAB_PROCESS_RECORD_UPT",
        "afterAction": None,
        "idFields": [],
        "data": [audit_row],
    }
    params_json = json.dumps([operation], ensure_ascii=False, separators=(",", ":"))
    try:
        response = session.post(
            RONGHUI_SAVE_TABLES_URL,
            files={"params": (None, params_json)},
            headers=headers,
            timeout=timeout_sec,
        )
        response.raise_for_status()
    except TMSAuthStateError as exc:
        return _failure(
            platform="ronghui",
            result=result,
            error_code=getattr(exc, "code", "AUTH_REQUIRED") or "AUTH_REQUIRED",
            message=str(exc) or "融辉登录态不可用。",
        )
    except Exception as exc:
        return _failure(
            platform="ronghui",
            result=result,
            error_code="RONGHUI_AUDIT_REQUEST_FAILED",
            message=f"融辉审核保存接口调用失败：{exc}",
        )

    payload = _safe_response_json(response)
    if payload.get("success") is not True:
        return _failure(
            platform="ronghui",
            result=result,
            error_code="RONGHUI_AUDIT_SAVE_FAILED",
            message=_clean_text(payload.get("message")) or "融辉审核保存失败。",
        )

    verification, verification_error = _verify_ronghui_audit_readback(
        session,
        _ronghui_process_query_row(resolved_params),
        headers=headers,
        timeout_sec=timeout_sec,
        expected_guid=_clean_text(audit_row.get("GUID")),
        expected_bill_code=_clean_text(audit_row.get("BILL_CODE")),
        expected_audit_status=_clean_text(audit_row.get("AUDIT_STATUS")),
        expect_finished=result == NO_RETURN_RESULT,
    )
    if verification is None:
        return _failure(
            platform="ronghui",
            result=result,
            error_code="POSTCONDITION_UNVERIFIED",
            message=verification_error,
        )

    if result == NO_RETURN_RESULT:
        finished, finish_error = _finish_ronghui_return_bill(
            session,
            bill_code=_clean_text(audit_row.get("BILL_CODE")),
            user_info=_read_user_info_cookie(session),
            headers=headers,
            timeout_sec=timeout_sec,
        )
        if not finished:
            return _failure(
                platform="ronghui",
                result=result,
                error_code="RONGHUI_RETURN_FINISH_FAILED",
                message=f"审核通过(无需返单)已保存，但回单状态没有改成“已完结”：{finish_error}请到融辉原页“寄方回单跟踪”核对。",
            )
        verification["returnbill_status"] = RONGHUI_FINISHED_RETURN_STATUS
        return {
            "ok": True,
            "platform": "ronghui",
            "result_status": "direct_api_executed",
            "audit_status": AUDIT_STATUS_BY_RESULT[result],
            "verification": verification,
            "message": "融辉审核通过(无需返单)已提交，回单状态已改为已完结。",
        }

    audit_status = AUDIT_STATUS_BY_RESULT[result]
    return {
        "ok": True,
        "platform": "ronghui",
        "result_status": "direct_api_executed",
        "audit_status": audit_status,
        "verification": verification,
        "message": f"融辉{audit_status}已通过接口提交。",
    }


def _fetch_ronghui_send_return_rows(
    session: Any,
    bill_code: str,
    *,
    user_info: dict[str, Any],
    timeout_sec: int,
) -> list[dict[str, Any]]:
    """寄方回单跟踪按运单号查询：原页只传 {BILL_CODE, LOGIN_SITE_CODE（总部不传）}，其他条件忽略。"""

    from agent.tms_runtime.scripts.receipts_sync import _extract_rows

    data = {"BILL_CODE": bill_code, "pageIndex": "0", "pageSize": "20", "sortField": "", "sortOrder": ""}
    if _clean_text(user_info.get("loginSiteType")) != "总部":
        data["LOGIN_SITE_CODE"] = _clean_text(user_info.get("loginSiteCode"))
    response = session.post(
        RONGHUI_SEND_RETURN_LIST_URL,
        params={"id": RONGHUI_SEND_RETURN_CALL_ID},
        data=data,
        headers={
            "Accept": "text/plain, */*; q=0.01",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": f"{RONGHUI_ORIGIN}/widget/home",
        },
        timeout=timeout_sec,
    )
    response.raise_for_status()
    return _extract_rows(response.json())


def _finish_ronghui_return_bill(
    session: Any,
    *,
    bill_code: str,
    user_info: dict[str, Any],
    headers: dict[str, str],
    timeout_sec: int,
) -> tuple[bool, str]:
    """原页 syncBillStatus：TAB_BILL_UPT 把回单状态改为“已完结”，再按运单号读回核对。"""

    data = {
        "RETURNBILL_STATUS": RONGHUI_FINISHED_RETURN_STATUS,
        "BILL_CODE": bill_code,
        "MODIFIER": _clean_text(user_info.get("loginUserName")),
        "MODIFIER_CODE": _clean_text(user_info.get("loginUserId")),
        "MODIFY_DATE": _utc_iso_millis(),
        "MODIFY_SITE": _clean_text(user_info.get("loginSiteName")),
        "MODIFY_SITE_CODE": _clean_text(user_info.get("loginSiteCode")),
    }
    missing = [key for key, value in data.items() if not value]
    if missing:
        return False, f"缺少融辉登录人字段：{', '.join(missing)}。"
    operation = {
        "beforeAction": None,
        "operationKey": "TAB_BILL_UPT",
        "afterAction": None,
        "idFields": [],
        "data": [data],
    }
    try:
        response = session.post(
            RONGHUI_SAVE_TABLES_URL,
            files={"params": (None, json.dumps([operation], ensure_ascii=False, separators=(",", ":")))},
            headers=headers,
            timeout=timeout_sec,
        )
        response.raise_for_status()
    except Exception as exc:
        return False, f"保存接口调用失败（{exc}）。"
    payload = _safe_response_json(response)
    if payload.get("success") is not True:
        return False, f"{_clean_text(payload.get('message')) or '融辉保存失败'}。"
    try:
        rows = _fetch_ronghui_send_return_rows(session, bill_code, user_info=user_info, timeout_sec=timeout_sec)
    except Exception as exc:
        return False, f"读回回单状态失败（{exc}）。"
    matches = [row for row in rows if _first_text(row, "BILL_CODE") == bill_code]
    if len(matches) != 1:
        return False, f"按运单号读回到 {len(matches)} 条记录，无法核对。"
    observed = _first_text(matches[0], "RETURNBILL_STATUS")
    if observed != RONGHUI_FINISHED_RETURN_STATUS:
        return False, f"读回的回单状态是“{observed or '空'}”。"
    return True, ""


def _fetch_yunda_send_receipt_rows(session: Any, params: dict[str, Any], *, timeout_sec: int) -> list[dict[str, Any]]:
    from agent.tms_runtime.scripts import receipts_sync

    data_url = receipts_sync._discover_yunda_datagrid_url(session, direction="send", timeout_sec=timeout_sec)
    if not data_url:
        raise ValueError("韵达寄件回单页未找到列表接口。")
    response = session.post(
        data_url,
        data=receipts_sync._yunda_payload(params, page=1, rows=20),
        headers=_yunda_headers(),
        timeout=timeout_sec,
        allow_redirects=False,
    )
    response.raise_for_status()
    return receipts_sync._extract_rows(response.json())


def _yunda_headers() -> dict[str, str]:
    from agent.tms_runtime.scripts import receipts_sync

    return {
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": receipts_sync.YUNDA_RECEIPT_PAGE_BY_DIRECTION["send"],
    }


def _select_yunda_receipt_row(rows: list[dict[str, Any]], params: dict[str, str]) -> tuple[dict[str, Any] | None, str]:
    expected = (
        ("Logistics_Id", params["waybill_no"]),
        ("Return_Logistics_Id", params["receipt_no"]),
        ("Return_Express_Id", params["return_waybill_no"]),
    )
    matches = [
        row
        for row in rows
        if _first_text(row, "Id")
        and all(not value or _first_text(row, key) == value for key, value in expected)
    ]
    if len(matches) == 1:
        return matches[0], ""
    if not matches:
        return None, "韵达寄件回单列表未查到该回单。"
    return None, f"韵达寄件回单列表查到 {len(matches)} 条匹配记录，无法唯一确定要审核的回单。"


def _yunda_observation(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "verified": True,
        "external_id": _first_text(row, "Id"),
        "waybill_no": _first_text(row, "Logistics_Id"),
        "audit_status": _first_text(row, "Audit_Status"),
        "observed_at": _utc_iso_millis(),
    }


def _audit_yunda(params: dict[str, str], timeout_sec: int) -> dict[str, Any]:
    result = params["result"]
    if params["direction"] != "send":
        return _failure(
            platform="yunda",
            result=result,
            error_code="YUNDA_AUDIT_UNSUPPORTED_DIRECTION",
            message="韵达只有寄件回单可审核，到件回单原页没有审核功能。",
        )
    reason = params["reason"]
    if result == "failed" and not reason:
        return _failure(platform="yunda", result=result, error_code="YUNDA_AUDIT_REASON_REQUIRED",
                        message="韵达审核不通过必须填写原因。")
    try:
        session_profile = resolve_yunda_session_profile()
        if not session_profile:
            return _failure(platform="yunda", result=result, error_code="AUTH_REQUIRED",
                            message="未解析到有效韵达账号，请检查业务账号设置。")
        session = get_session_broker(session_profile).build_requests_session(validate=False)
        row, error_message = _select_yunda_receipt_row(
            _fetch_yunda_send_receipt_rows(session, params, timeout_sec=timeout_sec), params)
    except TMSAuthStateError as exc:
        return _failure(platform="yunda", result=result,
                        error_code=getattr(exc, "code", "AUTH_REQUIRED") or "AUTH_REQUIRED",
                        message=str(exc) or "韵达登录态不可用。")
    except Exception as exc:
        return _failure(platform="yunda", result=result, error_code="YUNDA_AUDIT_LOOKUP_FAILED",
                        message=f"韵达寄件回单查询失败：{exc}")
    if row is None:
        return _failure(platform="yunda", result=result, error_code="MISSING_YUNDA_AUDIT_FIELDS",
                        message=error_message)

    audit_status = AUDIT_STATUS_BY_RESULT[result]
    expected_status = YUNDA_AUDIT_STATUS_BY_RESULT[result]
    current_status = _first_text(row, "Audit_Status")
    if current_status == YUNDA_AUDIT_NOT_REQUIRED:
        return _failure(platform="yunda", result=result, error_code="YUNDA_AUDIT_NOT_REQUIRED",
                        message="韵达显示该回单无需审核。")
    if current_status == expected_status:
        return {
            "ok": True,
            "platform": "yunda",
            "result_status": "already_applied",
            "audit_status": audit_status,
            "verification": _yunda_observation(row),
            "message": f"韵达回单已是{audit_status}，未重复提交。",
        }

    from agent.tms_runtime.scripts.receipts_sync import YUNDA_INMS_ORIGIN

    external_id = _first_text(row, "Id")
    try:
        response = session.post(
            f"{YUNDA_INMS_ORIGIN}{YUNDA_AUDIT_PATH}",
            data={"Id": external_id, "Audit_Status": expected_status, "Audit_Reason": reason if result == "failed" else ""},
            headers=_yunda_headers(),
            timeout=timeout_sec,
            allow_redirects=False,
        )
    except TMSAuthStateError as exc:
        return _failure(platform="yunda", result=result,
                        error_code=getattr(exc, "code", "AUTH_REQUIRED") or "AUTH_REQUIRED",
                        message=str(exc) or "韵达登录态不可用。")
    except Exception as exc:
        return _failure(platform="yunda", result=result, error_code="YUNDA_AUDIT_REQUEST_FAILED",
                        message=f"韵达审核接口调用失败：{exc}")
    if response.status_code in {301, 302, 303, 307, 308}:
        return _failure(platform="yunda", result=result, error_code="AUTH_REQUIRED",
                        message="韵达登录已过期，请在业务账号中重新登录韵达。")
    payload = _safe_response_json(response)
    if response.status_code != 200 or str(payload.get("info")) != "1":
        return _failure(
            platform="yunda",
            result=result,
            error_code="YUNDA_AUDIT_SAVE_FAILED",
            message=_clean_text(payload.get("msg") or payload.get("message")) or f"韵达审核保存失败（HTTP {response.status_code}）。",
        )

    try:
        readback_rows = _fetch_yunda_send_receipt_rows(session, params, timeout_sec=timeout_sec)
    except Exception as exc:
        return _failure(platform="yunda", result=result, error_code="POSTCONDITION_UNVERIFIED",
                        message=f"韵达审核已提交，但回读失败：{exc}")
    matches = [item for item in readback_rows if _first_text(item, "Id") == external_id]
    if len(matches) != 1 or _first_text(matches[0], "Audit_Status") != expected_status:
        return _failure(platform="yunda", result=result, error_code="POSTCONDITION_UNVERIFIED",
                        message="韵达审核已提交，但回读的审核状态与提交结果不一致。")
    return {
        "ok": True,
        "platform": "yunda",
        "result_status": "direct_api_executed",
        "audit_status": audit_status,
        "verification": _yunda_observation(matches[0]),
        "message": f"韵达{audit_status}已通过接口提交。",
    }


def _failure(
    *,
    platform: str,
    result: str,
    error_code: str,
    message: str,
    result_status: str = "failed",
) -> dict[str, Any]:
    return {
        "ok": False,
        "platform": platform,
        "result_status": result_status,
        "audit_status": AUDIT_STATUS_BY_RESULT.get(result, ""),
        "error_code": error_code,
        "message": message,
    }


def run_once(params: dict[str, Any] | None = None) -> dict[str, Any]:
    safe_params = _safe_business_params(dict(params or {}))
    platform = safe_params["platform"]
    result = safe_params["result"]

    if platform not in SUPPORTED_PLATFORMS:
        return _failure(
            platform=platform,
            result=result,
            error_code="UNSUPPORTED_PLATFORM",
            message="回单审核仅支持融辉和韵达。",
        )
    if result not in AUDIT_STATUS_BY_RESULT:
        return _failure(
            platform=platform,
            result=result,
            error_code="INVALID_AUDIT_RESULT",
            message='审核结果必须是 "passed"、"passed_no_return" 或 "failed"。',
        )
    if result == NO_RETURN_RESULT and (platform != "ronghui" or (safe_params["direction"] or "send") != "send"):
        return _failure(
            platform=platform,
            result=result,
            error_code="UNSUPPORTED_AUDIT_RESULT",
            message="审核通过(无需返单)只有融辉寄方回单才有。",
        )
    if not _has_identifier(safe_params):
        return _failure(
            platform=platform,
            result=result,
            error_code="MISSING_RECEIPT_IDENTIFIER",
            message="缺少运单号、回单号或返回单号，无法定位回单。",
        )

    if platform == "ronghui":
        return _audit_ronghui(dict(params or {}))
    return _audit_yunda(safe_params, int((params or {}).get("timeout_sec") or 30))
