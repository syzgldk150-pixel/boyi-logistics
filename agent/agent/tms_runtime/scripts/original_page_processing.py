"""Original-page processing actions run with a business account (2026-11-27).

Called from ``customer_service_problem`` for ``action=process`` (writes) and ``action=lookup``
(reads). Every write re-reads the record from the platform (the browser's copy only locates it),
runs the original page's checks from ``shared/original_page_actions.py``, saves exactly what the
page saves and reads it back; the result carries ``verified: True`` only when the read-back
matches, otherwise ``WRITE_OUTCOME_UNKNOWN``.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from agent.tms_runtime.scripts import customer_service_problem as base

O = base.RONGHUI_ORIGIN
WORK_MENU = "工单接收方查询-工单裁定申诉"
PROBLEM_MENU = "收到问题件查询"
_SUBPAGE_URL = re.compile(r"/widget/home\?authenticationKey=([0-9a-f]+)&pageId=([A-Za-z0-9]{20,})")


class ProcessingError(base.CustomerServiceProblemError):
    pass


def _text(value: Any) -> str:
    return base._clean_text(value)


def _rule(exc: Exception) -> ProcessingError:
    return ProcessingError("REPLY_RULE_REJECTED", str(exc))


def _user_info(session: Any) -> dict[str, Any]:
    info = base._read_user_info_cookie(session)
    if not all(_text(info.get(key)) for key in ("loginSiteName", "loginSiteCode", "loginEmpName", "loginEmpCode")):
        raise ProcessingError("LOGIN_INFO_MISSING", "融辉账号登录信息不完整，请到业务账号重新登录。")
    return info


def _subpage_context(session: Any, parent: dict[str, str], title: str) -> dict[str, str]:
    """The dialog page the list page opens (its own authenticationKey/pageId), found by its title."""
    html = getattr(session.get(parent["url"], timeout=20), "text", "") or ""
    found = []
    for key, page_id in sorted(set(_SUBPAGE_URL.findall(html))):
        url = f"{O}/widget/home?authenticationKey={key}&pageId={page_id}"
        page = getattr(session.get(url, timeout=20), "text", "") or ""
        match = re.search(r"<title>([^<]*)</title>", page)
        if match and match.group(1).strip() == title:
            found.append({"authentication_key": key, "page_id": page_id, "url": url, "menu_text": title})
    if len(found) != 1:
        raise ProcessingError("CAPTURE_REQUIRED", f"原系统找不到“{title}”页面，请到原系统核对。")
    return found[0]


def _find(session: Any, context: dict[str, str], call_id: str, data: dict[str, Any], *,
          paged: bool = False, include_total: bool = False) -> Any:
    response = session.post(f"{O}/dataQuery/{'findPageByCallId' if paged else 'findAllByCallId'}", params={"id": call_id},
                            data=data, headers=base._ronghui_headers(context, content_type="application/x-www-form-urlencoded; charset=UTF-8"),
                            timeout=base.RONGHUI_QUERY_TIMEOUT_SECONDS)
    payload = base._response_json(response, label="融辉查询")
    base._raise_if_source_failed(payload, label="融辉查询")
    return payload if include_total or isinstance(payload, list) else base._extract_rows(payload)


def _save(session: Any, context: dict[str, str], tables: list[tuple[str, list[dict[str, Any]]]], label: str) -> dict[str, Any]:
    envelope = [{"beforeAction": None, "operationKey": key, "afterAction": None, "idFields": [], "data": rows}
                for key, rows in tables]
    result = base._save_ronghui_tables(session, context, envelope)
    base._raise_if_source_failed(result, label=label, code="SOURCE_WRITE_FAILED")
    if not isinstance(result, dict) or result.get("success") is not True:
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", f"{label}已提交，但原系统没有明确返回成功，请到原系统核对，不要重复操作。")
    return result


def _page_now() -> str:
    """原页用浏览器本机时间（``new Date()``）的写入，取北京时间，不向融辉要服务器时间。

    “订单管理”接单（``getOrderFun``：``MODIFY_DATE = now``，``now = new Date()``）与“网点代取件业务”撤销
    （``REVOKE_DATE: new Date()``）原页都不调 ``FIND_NOW``。2026-12-03 自动接单第一张真单：在订单管理页查过订单后
    再调 ``FIND_NOW`` 被融辉拒为“非法的请求”，接单没有提交。
    """
    return dt.datetime.now(base.SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _server_now(session: Any, context: dict[str, str]) -> str:
    rows = _find(session, context, "FIND_NOW", {})
    value = _text(rows[0].get("SYSDATE")) if rows else ""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", value):
        raise ProcessingError("INVALID_RESPONSE", "原系统没有返回服务器时间。")
    return value


# ---------------------------------------------------------------------------------------------
# 融辉工单
# ---------------------------------------------------------------------------------------------

def _work_order_query(item: dict[str, Any]) -> dict[str, str]:
    return {"BILL_CODE": _text(item.get("BILL_CODE") or item.get("waybill_no")),
            "WORK_TYPE": _text(item.get("WORK_TYPE")), "WORK_NAME": _text(item.get("WORK_NAME"))}


def _work_order(session: Any, parent: dict[str, str], item: dict[str, Any], code: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The list's own re-check (FIND_TAB_WORK_ORDER by bill/type/name), matched by work order code."""
    rows = _find(session, parent, "FIND_TAB_WORK_ORDER", _work_order_query(item))
    if any(not isinstance(row, dict) for row in rows):
        raise ProcessingError("INVALID_RESPONSE", "融辉工单列表格式异常。")
    matches = [row for row in rows if _text(row.get("WORK_ORDER_CODE")) == code]
    if len(matches) != 1:
        raise ProcessingError("PROBLEM_NOT_FOUND", "原系统找不到这张工单，请刷新后重试。")
    return matches[0], rows


def _verify_work_order(session: Any, parent: dict[str, str], item: dict[str, Any], code: str,
                       operation: str, before: dict[str, Any], guid: str) -> None:
    """保存已获成功回执。分别回查两项，不能让一项失败掩盖另一项，也不能用提交前状态替代。"""
    from shared.original_page_actions import work_order_saved

    try:
        details = _find(session, parent, "FIND_TAB_WORK_ORDER_DETAILS", {"WORK_ORDER_CODE": code})
    except (base.CustomerServiceProblemError, base.TMSAuthStateError, OSError):
        found = False
        detail_note = "本次处理记录查询失败"
    else:
        found = any(isinstance(entry, dict) and _text(entry.get("GUID")) == guid
                    and _text(entry.get("WORK_ORDER_CODE")) in ("", code) for entry in details)
        detail_note = "已查到本次处理记录" if found else "未匹配到本次处理记录"

    try:
        after, _ = _work_order(session, parent, item, code)
    except (base.CustomerServiceProblemError, base.TMSAuthStateError, OSError) as exc:
        if getattr(exc, "code", "") == "PROBLEM_NOT_FOUND":
            state_note = "未能按编号唯一匹配工单，原页状态未知"
        else:
            state_note = "原页工单状态查询失败"
    else:
        verified = work_order_saved(operation, before, after)
        if found and verified:
            return
        raw_state = after.get("WORK_STATE")
        state = "" if raw_state is None else str(raw_state).strip()
        if not state:
            state_note = "原页未返回工单状态"
        elif re.fullmatch(r"[0-9]{1,4}", state):
            state_note = f"原页工单状态码为「{state}」"
        elif re.fullmatch(r"[\u4e00-\u9fff]{1,24}", state):
            state_note = f"原页工单状态为「{state}」"
        else:
            state_note = "原页工单状态格式异常"
        if not verified:
            state_note += "，" + {"respond": "未确认响应", "finish": "未确认完结",
                                  "urge": "未确认催单次数增加", "appeal": "未确认申诉状态更新"}[operation]
    raise ProcessingError("WRITE_OUTCOME_UNKNOWN",
                          f"融辉工单已提交。{state_note}。{detail_note}。请到原页核对，不要重复提交。")


def _response_state_confirmed(before, after, sent, replies) -> bool:
    """A later follow-up can replace RESPONSE_DATE. It must also be visible on the same order."""
    from shared.original_page_actions import DATE_FORMAT, WORK_FINISHED, work_order_saved

    stamp = after.get("RESPONSE_DATE")
    if not stamp or not any(r.get("HANDLE_DATE") == stamp and r.get("GUID") for r in replies):
        return False
    try:
        current = dt.datetime.strptime(stamp, DATE_FORMAT)
        if current < dt.datetime.strptime(sent["HANDLE_DATE"], DATE_FORMAT):
            return False
        if after.get("WORK_STATE") == WORK_FINISHED:
            return dt.datetime.strptime(after.get("OVER_TIME"), DATE_FORMAT) >= current
    except (ValueError, TypeError):
        return False
    return work_order_saved("respond", before, after)


def _automatic_response_check(session, parent, before, sent) -> str | None:
    """Check the saved follow-up and status in one read round. Never repeat the write."""
    from agent.tms_runtime import monitoring_ronghui as rh
    from shared.original_page_actions import WORK_MAX_RESPONSES

    code = sent["WORK_ORDER_CODE"]
    deadline = time.monotonic() + 8
    reason = "read_unavailable"

    def read(call, params):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        rows, _ = rh._read(session, parent, call, params, timeout=min(3, remaining))
        return rows

    for delay in (0, 0.5, 1.5):
        if time.monotonic() + delay >= deadline:
            break
        if delay:
            time.sleep(delay)
        try:
            replies = read("FIND_TAB_WORK_ORDER_DETAILS", {"WORK_ORDER_CODE": code, "HANDLE_STATE": 2})
            if len(replies) > WORK_MAX_RESPONSES or any(
                r.get("WORK_ORDER_CODE") != code or r.get("HANDLE_STATE") != "工单跟进" for r in replies
            ):
                return "conflict"
            matches = [r for r in replies if r.get("GUID") == sent["GUID"]]
            if not matches:
                if reason == "read_unavailable":
                    reason = "detail_missing"
                continue
            expected = ("HANDLE_SITE_CODE", "HANDLE_MAN_CODE", "HANDLE_DATE", "HANDLE_CONTENT")
            if len(matches) != 1 or any(not sent.get(k) or matches[0].get(k) != sent[k] for k in expected):
                return "conflict"
            reason = "state_unavailable"
            rows = read("FIND_TAB_WORK_ORDER", _work_order_query(before))
            orders = [r for r in rows if r.get("WORK_ORDER_CODE") == code]
            if not orders:
                continue
            identity = ("BILL_CODE", "WORK_TYPE", "WORK_NAME", "RESPONSIBLE_PARTY")
            if len(orders) != 1 or any(orders[0].get(k) != before[k] for k in identity):
                return "conflict"
            if _response_state_confirmed(before, orders[0], sent, replies):
                return None
            reason = "state_pending"
        except base.TMSAuthStateError:
            break
        except (rh.RonghuiMonitoringError, OSError):
            continue
    return reason


def _check_automatic_response(session, parent, item, row, user_info, reply):
    from agent.tms_runtime import monitoring_ronghui
    from shared.automatic_service_rules import REVIEW, requires_review, ronghui_work_order_reply_blocked

    if ronghui_work_order_reply_blocked(row, reply):
        raise ProcessingError("REPLY_RULE_REJECTED", REVIEW)
    if (row.get("WORK_STATE") != monitoring_ronghui.STATE_LABELS["2"] or row.get("RESPONSE_DATE")
            or not user_info.get("loginSiteName") or row.get("RESPONSIBLE_PARTY") != user_info["loginSiteName"]
            or any(not _text(item.get(key)) or _text(row.get(key)) != _text(item[key])
                   for key in ("BILL_CODE", "WORK_TYPE", "WORK_NAME"))):
        raise ProcessingError("REPLY_RULE_REJECTED", "工单已响应、状态或归属信息不符，未自动响应，请人工核对。")
    try:
        history, total = monitoring_ronghui._read_history(session, parent, _text(row["WORK_ORDER_CODE"]))
    except monitoring_ronghui.RonghuiMonitoringError:
        raise ProcessingError("REPLY_RULE_REJECTED", "未能核实工单处理记录，未自动响应，请人工核对。") from None
    if (total != len(history) or requires_review(history)
            or any(not isinstance(entry.get("HANDLE_CONTENT"), str) or not entry["HANDLE_CONTENT"].strip()
                   for entry in history)):
        raise ProcessingError("REPLY_RULE_REJECTED", REVIEW)


def _work_order_process(session: Any, operation: str, item: dict[str, Any], payload: dict[str, Any], *,
                        before_save=None) -> dict[str, Any]:
    from shared.original_page_actions import (
        ActionRuleError, DATE_FORMAT, WORK_SUBPAGE_APPEAL, WORK_SUBPAGE_FOLLOW, validate_work_order,
        work_order_detail_guid, work_order_tables,
    )

    code = _text(item.get("external_id") or item.get("WORK_ORDER_CODE"))
    if not code:
        raise ProcessingError("MISSING_REQUIRED_FIELDS", "缺少工单编号。")
    user_info = _user_info(session)
    parent = base._resolve_ronghui_page_context(session, WORK_MENU)
    row, same_bill = _work_order(session, parent, item, code)
    response_count, type_rows, now_value = 0, [], None
    if operation == "respond":
        if payload.get("automatic") is True:
            _check_automatic_response(session, parent, item, row, user_info, payload.get("HANDLE_CONTENT"))
        response_count = len(_find(session, parent, "FIND_TAB_WORK_ORDER_DETAILS", {"WORK_ORDER_CODE": code, "HANDLE_STATE": 2}))
        if payload.get("automatic") is True and response_count:
            raise ProcessingError("REPLY_RULE_REJECTED", "工单已有响应记录，未重复响应。")
    if operation == "appeal":
        type_rows = _find(session, parent, "FIND_TAB_WORK_ORDER_TYPE", {"WORK_TYPE": _text(row.get("WORK_TYPE")),
                                                                       "WORK_NAME": _text(row.get("WORK_NAME"))})
        now_value = dt.datetime.strptime(_server_now(session, parent), DATE_FORMAT)
        if type_rows:
            row = {**row, "IS_ATTACHMENT_REQ": type_rows[0].get("IS_ATTACHMENT_REQ")}
    try:
        fields = validate_work_order(operation, row, payload, response_count=response_count,
                                     same_bill_rows=same_bill, type_rows=type_rows, server_now=now_value)
    except ActionRuleError as exc:
        raise _rule(exc) from None
    dialog = _subpage_context(session, parent, WORK_SUBPAGE_APPEAL if operation == "appeal" else WORK_SUBPAGE_FOLLOW)
    server_now = _server_now(session, dialog)
    now = dt.datetime.now(dt.timezone.utc)
    guid = work_order_detail_guid(now, _text(user_info.get("loginSiteCode")))
    tables = work_order_tables(operation, row, fields, user_info, server_now, guid, now.astimezone(base.SHANGHAI_TZ))
    # Optional host-side final condition. Never sourced from an original-page request.
    if before_save is not None:
        before_save(row, user_info, server_now, response_count)
    scheduled_response = operation == "respond" and payload.get("automatic") is True and before_save is not None
    try:
        result = _save(session, dialog, tables, "融辉工单")
    except (base.CustomerServiceProblemError, OSError):
        if not scheduled_response:
            raise
        # An interrupted save may have reached the platform. Never submit a second time.
        result = None
    if scheduled_response:
        reason = _automatic_response_check(session, parent, row, tables[0][1][0])
        if result is None and reason not in ("state_unavailable", "state_pending", "conflict"):
            reason = "save_unconfirmed" if reason else "receipt_missing"
        if reason:
            return {"ok": False, "error_code": "WRITE_OUTCOME_UNKNOWN", "external_id": code,
                    "response_check": reason}
    else:
        _verify_work_order(session, parent, item, code, operation, row, guid)
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": code}


# ---------------------------------------------------------------------------------------------
# 融辉问题件：标已查看、转发通知网点、联系人
# ---------------------------------------------------------------------------------------------

def _problem_row(session: Any, item: dict[str, Any]) -> dict[str, Any]:
    code = _text(item.get("external_id"))
    waybill = _text(item.get("waybill_no") or item.get("BILL_CODE"))
    if not code or not waybill:
        raise ProcessingError("MISSING_REQUIRED_FIELDS", "缺少问题件编号或单号。")
    return base._ronghui_problem_row(session, item, code, waybill)


def _problem_mark_seen(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    from shared.original_page_actions import problem_needs_seen, problem_seen_row

    row = _problem_row(session, item)
    if not problem_needs_seen(row):
        return {"ok": True, "verified": True, "result": {"skipped": True}, "external_id": _text(item.get("external_id"))}
    context = base._resolve_ronghui_page_context(session, PROBLEM_MENU)
    result = _save(session, context, [("TAB_PROBLEM_UPT", [problem_seen_row(row)])], "融辉问题件标已查看")
    after = _problem_row(session, item)
    if _text(after.get("BL_SEE_STR")) != "已查看":
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "已提交标为已查看，但读回仍是未查看。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": _text(item.get("external_id"))}


def _site_page(payload: Any, code: str, name: str) -> dict[str, Any]:
    base._raise_if_source_failed(payload, label="网点查询")
    rows = base._row_list(payload)
    total = base._extract_declared_total(payload)
    if (not isinstance(rows, list) or any(not isinstance(r, dict) or not _text(r.get(code)) or
                                          not _text(r.get(name)) for r in rows)
            or total is not None and len(rows) != min(total, 20)
            or isinstance(payload, dict) and (payload.get("error") or payload.get("ok") is False)):
        raise ProcessingError("INVALID_RESPONSE", "网点查询未返回可核对的列表。")
    return {"ok": True, "sites": [{"SITE_CODE": _text(r[code]), "SITE_NAME": _text(r[name])} for r in rows[:20]],
            "source_total": total, "complete": total is not None and len(rows) == total}


def _ronghui_site_page(session: Any, context: dict[str, str], key: str) -> dict[str, Any]:
    payload = _find(session, context, "FIND_SITE_ALL_COMBOBOX", {"key": key, "pageIndex": 0, "pageSize": 20},
                    paged=True, include_total=True)
    return _site_page(payload, "SITE_CODE", "SITE_NAME")


def _problem_forward(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    from shared.original_page_actions import ActionRuleError, problem_forward_row, validate_problem_forward

    user_info = _user_info(session)
    row = _problem_row(session, item)
    context = base._resolve_ronghui_page_context(session, PROBLEM_MENU)
    code = _text(payload.get("site_code"))
    try:
        site = validate_problem_forward(row, _text(user_info.get("loginSiteName")), payload,
                                        _ronghui_site_page(session, context, code)["sites"] if code else [])
    except ActionRuleError as exc:
        raise _rule(exc) from None
    result = _save(session, context, [("TAB_PROBLEM_UPT", [problem_forward_row(row, site)])], "融辉问题件转发")
    after = base._ronghui_full_problem_row(session, context, row, _text(item.get("external_id")))
    if _text(after.get("SEND_SITE_CODE")) != site["SEND_SITE_CODE"]:
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "转发已提交，但读回的通知网点不一致，请到原系统核对。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": _text(item.get("external_id"))}


def _problem_contact(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    from shared.original_page_actions import contact_text

    row = _problem_row(session, item)
    context = base._resolve_ronghui_page_context(session, PROBLEM_MENU)
    sites = _find(session, context, "FIND_SITE_INFO_BY_PROBLEM_SITE", {"SITE_CODE": _text(row.get("REGISTER_SITE_CODE"))})
    return {"ok": True, "contact": contact_text(sites[0] if sites else None) if sites else ""}


def _site_search(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    from shared.original_page_actions import ActionRuleError, site_search_key

    try:
        key = site_search_key(payload.get("key"))
    except ActionRuleError as exc:
        raise _rule(exc) from None
    return _ronghui_site_page(session, base._resolve_ronghui_page_context(session, PROBLEM_MENU), key)


# ---------------------------------------------------------------------------------------------
# 融辉投诉、申诉、代取件
# ---------------------------------------------------------------------------------------------

AGAINST_MENU, FILED_MENU, APPEAL_MENU, PICKUP_MENU = "被投诉方查询", "投诉方登记", "申诉登记", "网点代取件业务"
WINDOW_DAYS, PAGE_SIZE, MAX_PAGES = 31, 200, 10


def _all_rows(session: Any, context: dict[str, str], call_id: str, data: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for page in range(MAX_PAGES):
        batch = _find(session, context, call_id, {**data, "pageIndex": page, "pageSize": PAGE_SIZE}, paged=True)
        rows.extend(batch)
        if len(batch) < PAGE_SIZE:
            return rows
    raise ProcessingError("TOO_MANY_ROWS", "原系统记录过多，无法确认这条记录，请到原系统处理。")


def _window(days: int = WINDOW_DAYS) -> str:
    from agent.tms_runtime.monitoring_ronghui import _window_range

    return _window_range(days)


def _site_scope(user_info: dict[str, Any]) -> dict[str, Any]:
    return {} if _text(user_info.get("loginSiteType")) == "总部" else {"LOGIN_SITE_CODE": _text(user_info.get("loginSiteCode"))}


def _complaint_row(session: Any, context: dict[str, str], call_id: str, user_info: dict[str, Any], exception_id: str) -> dict[str, Any]:
    window = _window()
    data = {"searchDateType": "EXCEPTION_DATE", "EXCEPTION_DATE": window, "SEARCH_DATE_RANGE": window,
            "CURRENT_LOGIN_SITE": _text(user_info.get("loginSiteCode")), **_site_scope(user_info)}
    matches = [row for row in _all_rows(session, context, call_id, data) if _text(row.get("EXCEPTION_ID")) == exception_id]
    if len(matches) != 1:
        raise ProcessingError("PROBLEM_NOT_FOUND", "原系统找不到这条投诉，请刷新后重试。")
    if call_id == "FIND_TAB_EXCEPTION_SIDE":
        # 操作场可看下属网点。处理时按原站最新记录核对，不能用查询账号替分站提交。
        site = _text(matches[0].get("EXCEPTIONSITE_SIDE"))
        if not site or site != _text(user_info.get("loginSiteName")):
            raise ProcessingError("REPLY_RULE_REJECTED", "被投诉网点与当前登录网点不一致，未提交，请刷新后核对账号。")
    return matches[0]


def _paths(session: Any, context: dict[str, str], exception_id: str, upload_type: str) -> list[dict[str, Any]]:
    return _find(session, context, "FIND_EXCEPTION_PATH", {"EXCEPTION_ID": exception_id, "FILE_UPLOAD_TYPE": upload_type})


def _complaint_against_reply(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    from shared.original_page_actions import ActionRuleError, complaint_reply_guid, complaint_reply_tables, validate_complaint_reply

    exception_id = _text(item.get("external_id"))
    user_info = _user_info(session)
    context = base._resolve_ronghui_page_context(session, AGAINST_MENU)
    row = _complaint_row(session, context, "FIND_TAB_EXCEPTION_SIDE", user_info, exception_id)
    try:
        fields = validate_complaint_reply(payload)
    except ActionRuleError as exc:
        raise _rule(exc) from None
    dialog = _subpage_context(session, context, "投诉回复-新增")
    guids = _find(session, dialog, "FIND_GUID", {})
    guid = complaint_reply_guid(_text(guids[0].get("GUID")) if guids else "")
    if not guid:
        raise ProcessingError("INVALID_RESPONSE", "原系统没有返回记录编号。")
    result = _save(session, dialog, complaint_reply_tables(row, fields, user_info, guid, dt.datetime.now(base.SHANGHAI_TZ)), "融辉投诉回复")
    records = _find(session, context, "FIND_TAB_PROCESS_RECORD", {"EXCEPTION_ID": exception_id, "pageIndex": 0, "pageSize": 50}, paged=True)
    if not any(_text(record.get("GUID")) == guid for record in records):
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "投诉回复已提交，但处理记录里读不到这条回复，请到原系统核对，不要重复回复。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": exception_id}


def _appeal_dialog(session: Any, menu: str = AGAINST_MENU) -> tuple[dict[str, str], dict[str, str]]:
    from shared.original_page_actions import APPEAL_FORM_SUBPAGE

    parent = base._resolve_ronghui_page_context(session, menu)
    return parent, _subpage_context(session, parent, APPEAL_FORM_SUBPAGE)


def _appeal_type_rows(session: Any, dialog: dict[str, str], user_info: dict[str, Any], process_type: str) -> list[dict[str, Any]]:
    from shared.original_page_actions import appeal_side

    return _find(session, dialog, "FIND_APPEAL_TYPE_COMBOBOX", {"PROCESS_TYPE": process_type,
                                                               "APPEAL_SIDE": appeal_side(_text(user_info.get("loginSiteType")))})


def _appeal_form_lookup(operation: str) -> Handler:
    def handler(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        user_info = _user_info(session)
        _parent, dialog = _appeal_dialog(session)
        if operation == "process_types":
            rows = _find(session, dialog, "GET_EXCEPTION_TYPE_DISTINCT1", {})
            return {"ok": True, "options": [{"value": _text(row.get("TYPE_NAME")), "label": _text(row.get("TYPE_NAME"))}
                                            for row in rows if _text(row.get("TYPE_NAME"))]}
        rows = _appeal_type_rows(session, dialog, user_info, _text(payload.get("PROCESS_TYPE")))
        return {"ok": True, "options": [{"value": _text(row.get("APPEAL_TYPE")), "label": _text(row.get("APPEAL_TYPE")),
                                         "meta": {"TIP": _text(row.get("TIP"))}} for row in rows if _text(row.get("APPEAL_TYPE"))]}
    return handler


def _complaint_against_appeal(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    exception_id = _text(item.get("external_id"))
    user_info = _user_info(session)
    parent, dialog = _appeal_dialog(session)
    row = _complaint_row(session, parent, "FIND_TAB_EXCEPTION_SIDE", user_info, exception_id)
    return _save_appeal_form(session, parent, dialog, user_info, row, payload, exception_id)


def _appeal_create(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """申诉登记页“新增”：同一子页，运单号由用户填写（原页 getException 按运单号带出产品类型、拦截回单）。"""
    bill_code = _text(payload.get("BILL_CODE"))
    if not bill_code:
        raise ProcessingError("REPLY_RULE_REJECTED", "请输入运单号信息！")
    user_info = _user_info(session)
    parent, dialog = _appeal_dialog(session, APPEAL_MENU)
    return _save_appeal_form(session, parent, dialog, user_info, {"BILL_CODE": bill_code}, payload, _text(item.get("external_id")))


def _save_appeal_form(session: Any, parent: dict[str, str], dialog: dict[str, str], user_info: dict[str, Any],
                      row: dict[str, Any], payload: dict[str, Any], exception_id: str) -> dict[str, Any]:
    from shared.original_page_actions import ActionRuleError, appeal_form_exception_id, appeal_form_tables, validate_appeal_form

    bill_code = _text(row.get("BILL_CODE"))
    bills = _find(session, dialog, "FIND_BILL_INFO_ON_EXCEPTION_REG", {"BILL_CODE": bill_code})
    process, kind = _text(payload.get("PROCESS_TYPE")), _text(payload.get("APPEAL_TYPE"))
    types = [entry for entry in _appeal_type_rows(session, dialog, user_info, process) if _text(entry.get("APPEAL_TYPE")) == kind] if process else []
    terms = _find(session, dialog, "GET_TAB_APPEAL_TYPE", {"APPEAL_TYPE": kind, "PROCESS_TYPE": process}) if kind else []
    site_code = _text(user_info.get("loginSiteCode"))
    duplicate = bool(kind) and bool(_find(session, dialog, "FIND_EXCEPTION_APPEAL_VALIDATE", {
        "BILL_CODE": bill_code, "APPEAL_TYPE": kind, "PROCESS_TYPE": process, "APPEAL_SITE_CODE": site_code}))
    stakeholder_rows = _find(session, dialog, "FIND_TAB_APPEAL_TYPE", {"APPEAL_TYPE": kind}) if kind else []
    stakeholder = bool(stakeholder_rows) and _text(stakeholder_rows[0].get("BL_STAKEHOLDER")) == "1"
    trajectory = [_text(entry.get("SITE_CODE")) for entry in _find(session, dialog, "FIND_TRAJECTORY_SITECODE1", {"BILL_CODE": bill_code})] if stakeholder else []
    try:
        term = int(_text(terms[0].get("APPEAL_TERM"))) if terms and _text(terms[0].get("APPEAL_TERM")) else None
    except ValueError:
        term = None
    try:
        fields = validate_appeal_form(row, payload, bill=bills[0] if bills else None, appeal_type=types[0] if types else None,
                                      appeal_term_days=term, duplicate=duplicate, stakeholder=stakeholder,
                                      trajectory_sites=trajectory, login_site_code=site_code)
    except ActionRuleError as exc:
        raise _rule(exc) from None
    server_now = _server_now(session, dialog)
    new_id = appeal_form_exception_id(dt.datetime.now(base.SHANGHAI_TZ))
    tables = appeal_form_tables(fields, user_info, bill_code, new_id, server_now)
    result = _save(session, dialog, tables[:1], "融辉新增申诉")
    if len(tables) > 1:  # 原页申诉保存成功后再一次性保存全部附件
        _save(session, dialog, tables[1:], "融辉申诉附件")
    appeal_context = base._resolve_ronghui_page_context(session, APPEAL_MENU)
    saved = [entry for entry in _all_rows(session, appeal_context, "FIND_TAB_EXCEPTION_APPEAL", _site_scope(user_info))
             if _text(entry.get("EXCEPTION_ID")) == new_id]
    if len(saved) != 1:
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "申诉已提交，但申诉登记里读不到这条申诉，请到原系统核对，不要重复登记。")
    if fields["files"] and len(_paths(session, parent, new_id, "申诉附件")) < len(fields["files"]):
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "申诉已保存，但附件没有全部读回，请到原系统核对附件。")
    note = "" if fields["files"] else "原页提示：请至少选择一个附件（申诉已保存，没有附件）。"
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": exception_id, "note": note}


# ---------------------------------------------------------------------------------------------
# 融辉投诉方登记“新增”“修改”（子页“投诉登记-异形件”）
# ---------------------------------------------------------------------------------------------

def _complaint_dialog(session: Any) -> tuple[dict[str, str], dict[str, str]]:
    from shared.original_page_actions import COMPLAINT_FORM_SUBPAGE

    parent = base._resolve_ronghui_page_context(session, FILED_MENU)
    return parent, _subpage_context(session, parent, COMPLAINT_FORM_SUBPAGE)


def _complaint_bill(session: Any, dialog: dict[str, str], bill_code: str) -> tuple[dict[str, Any] | None, bool]:
    """``getBillInfo``：先查运单，查不到再查代取件订单（REG1）。"""
    rows = _find(session, dialog, "FIND_BILL_INFO_ON_EXCEPTION_REG", {"BILL_CODE": bill_code})
    if rows:
        return rows[0], False
    rows = _find(session, dialog, "FIND_BILL_INFO_ON_EXCEPTION_REG1", {"BILL_CODE": bill_code})
    return (rows[0], True) if rows else (None, False)


def _complaint_levels(session: Any, dialog: dict[str, str], user_info: dict[str, Any]) -> str:
    rows = _find(session, dialog, "FIND_TAB_SITE_CS_MANAGERINFO", {"SITE_CODE": _text(user_info.get("loginSiteCode"))})
    return _text(rows[0].get("LEVELS")) if rows else ""


def _complaint_types(session: Any, dialog: dict[str, str], user_info: dict[str, Any], appeal_type: str, category: str) -> list[dict[str, Any]]:
    return _find(session, dialog, "FIND_EXCEPTION_TYPE_COMBOBOX", {"TYPE_STATUS": 1, "TYPE_NAME": appeal_type, "CATEGORY": category,
                                                                  "OWNER_SITE": _complaint_levels(session, dialog, user_info)})


def _type_meta(row: dict[str, Any]) -> dict[str, str]:
    return {key: _text(row.get(key)) for key in ("ACCUSED_SITE_TYPE", "BL_ARBITRATION", "IS_COMPLAINT_CONTENT", "DEPT_NAME", "TYPE_CODE",
                                                 "BL_NOTITY_DEBITEDPPARTY", "BL_RELATED_SITE", "BL_SIGN")}


def _side_site_call(exception_type: str) -> str:
    return "FIND_SITE_INFO_ON_EXCEPTION_COMBOX5" if exception_type == "封签号不一致" else "FIND_SITE_INFO_ON_EXCEPTION_COMBOX6"


def _paged(session: Any, dialog: dict[str, str], call_id: str, data: dict[str, Any]) -> list[dict[str, Any]]:
    return _find(session, dialog, call_id, {**data, "pageIndex": 0, "pageSize": 20}, paged=True)[:20]


def _complaint_form_lookup(operation: str) -> Handler:
    def handler(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        from shared.original_page_actions import accused_site_types

        user_info = _user_info(session)
        _parent, dialog = _complaint_dialog(session)
        get = lambda key: _text(payload.get(key))  # noqa: E731
        if operation == "bill":
            bill, from_order = _complaint_bill(session, dialog, get("BILL_CODE"))
            if bill is None:
                raise ProcessingError("REPLY_RULE_REJECTED", "未获取到相关运单信息!")
            return {"ok": True, "bill": {"SEND_DATE": "" if from_order else _text(bill.get("SEND_DATE")),
                                         "REGISTER_DATE": "" if from_order else _text(bill.get("REGISTER_DATE")),
                                         "SIGN_DATE": "" if from_order else _text(bill.get("SIGN_DATE")),
                                         "PRODUCT_TYPE": _text(bill.get("PRODUCT_TYPE"))}}
        if operation == "process_types":
            rows = _find(session, dialog, "GET_EXCEPTION_TYPE_DISTINCT", {})
            return {"ok": True, "options": [{"value": _text(r.get("TYPE_NAME")), "label": _text(r.get("TYPE_NAME"))} for r in rows if _text(r.get("TYPE_NAME"))]}
        if operation == "categories":
            rows = _find(session, dialog, "FIND_EXCEPTION_TYPE_COMBOBOX2", {"TYPE_STATUS": 1, "TYPE_NAME": get("APPEAL_TYPE"),
                                                                            "OWNER_SITE": _complaint_levels(session, dialog, user_info)})
            return {"ok": True, "options": [{"value": _text(r.get("CATEGORY")), "label": _text(r.get("CATEGORY"))} for r in rows if _text(r.get("CATEGORY"))]}
        if operation == "types":
            rows = _complaint_types(session, dialog, user_info, get("APPEAL_TYPE"), get("CATEGORY"))
            return {"ok": True, "options": [{"value": _text(r.get("COMPLAINT_TYPE")), "label": _text(r.get("COMPLAINT_TYPE")),
                                             "meta": {**_type_meta(r), "SITE_TYPE": accused_site_types(r.get("ACCUSED_SITE_TYPE"))}}
                                            for r in rows if _text(r.get("COMPLAINT_TYPE"))]}
        if operation == "type_info":
            rows = _find(session, dialog, "FIND_EXCEPTION_TYPE_PAGE", {"COMPLAINT_TYPE": get("COMPLAINT_TYPE")})
            return {"ok": True, "description": _text(rows[0].get("REMARK")) if rows else ""}
        if operation == "subjects":
            rows = _find(session, dialog, "FIND_TAB_EXCEPTION_FILE_NEW", {"EXCEPTION_TYPE_CODE": get("TYPE_CODE"), "pageIndex": 0, "pageSize": 100}, paged=True)
            return {"ok": True, "subjects": [{key: _text(r.get(key)) for key in ("FILE_CODE", "FILE_NAME_NEW", "IS_REQUIRED_TEXT", "FILE_DESCRIPTION")}
                                             for r in rows if _text(r.get("FILE_CODE"))]}
        if operation == "existing":
            rows = _paths(session, dialog, get("EXCEPTION_ID"), "投诉方附件")
            return {"ok": True, "files": [{key: _text(r.get(key)) for key in ("GUID", "FILE_NAME", "FILE_CODE", "FILE_SIZE")} for r in rows]}
        if operation == "czc_site":
            rows = _find(session, dialog, "GET_CZC_SITE_CODE", {"SITE_CODE": get("SITE_CODE")})
            row = rows[0] if rows else {}
            return {"ok": True, "range_company": _text(row.get("RANGE_COMPANY")), "range_company_code": _text(row.get("RANGE_COMPANY_CODE"))}
        if operation == "collars":
            rows = _find(session, dialog, "FIND_TAB_COLLAR_CURRENT_SITE", {"BELONG_SITE_CODE": get("SITE_CODE"), "COLLAR_STATUS": "空闲"})
            return {"ok": True, "options": [{"value": _text(r.get("GUID")), "label": _text(r.get("COLLAR_NUMBER"))} for r in rows if _text(r.get("GUID"))]}
        key = get("key")
        if not re.fullmatch(r"[\w\u4e00-\u9fa5()（）\-]{1,30}", key):
            raise ProcessingError("REPLY_RULE_REJECTED", "请输入名称或编号。")
        if operation == "side_sites":
            rows = _paged(session, dialog, _side_site_call(get("EXCEPTION_TYPE")), {"key": key, "SITE_TYPE": get("SITE_TYPE")})
            return {"ok": True, "sites": [{"SITE_CODE": _text(r.get("SITE_CODE")), "SITE_NAME": _text(r.get("SITE_NAME")),
                                           "OPERATE_ATTR": _text(r.get("OPERATE_ATTR"))} for r in rows if _text(r.get("SITE_CODE"))]}
        if operation == "sites":
            rows = _paged(session, dialog, "FIND_SITE_INFO_ON_EXCEPTION_COMBOX", {"key": key})
            return {"ok": True, "sites": [{"SITE_CODE": _text(r.get("SITE_CODE")), "SITE_NAME": _text(r.get("SITE_NAME"))} for r in rows if _text(r.get("SITE_CODE"))]}
        if operation == "depts":
            rows = _paged(session, dialog, "FIND_TAB_DEPT_COMBOBOX", {"key": key})
            return {"ok": True, "sites": [{"SITE_CODE": _text(r.get("DEPT_CODE")), "SITE_NAME": _text(r.get("DEPT_NAME"))} for r in rows if _text(r.get("DEPT_CODE"))]}
        rows = _paged(session, dialog, "FIND_TAB_EMPLOYEE_COMBOBOX", {"key": key})
        return {"ok": True, "sites": [{"SITE_CODE": _text(r.get("EMPLOYEE_CODE")), "SITE_NAME": _text(r.get("EMPLOYEE_NAME"))} for r in rows if _text(r.get("EMPLOYEE_CODE"))]}
    return handler


def _pick(rows: list[dict[str, Any]], code_key: str, code: str) -> dict[str, Any] | None:
    matches = [row for row in rows if _text(row.get(code_key)) == code]
    return matches[0] if len(matches) == 1 else None


def _complaint_save(operation: str) -> Handler:
    def handler(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        from shared.original_page_actions import (
            COMPLAINT_USER_FIELDS, ActionRuleError, AttachmentError, attachments, complaint_attachment_rows, complaint_bill_fields,
            complaint_edit_block, complaint_save_row, validate_complaint_form,
        )

        user_info = _user_info(session)
        parent, dialog = _complaint_dialog(session)
        values = {key: _text(payload.get(key)) for key in COMPLAINT_USER_FIELDS}
        row: dict[str, Any] = {}
        if operation == "update":
            row = _complaint_row(session, parent, "FIND_TAB_EXCEPTION_REGISTER_CS", user_info, _text(item.get("external_id")))
            blocked = complaint_edit_block(row)
            if blocked:
                raise _rule(ActionRuleError(blocked))
            values["BILL_CODE"] = _text(row.get("BILL_CODE"))  # 修改时运单号不可改
        bill_code = values["BILL_CODE"]
        bill, from_order = _complaint_bill(session, dialog, bill_code) if bill_code else (None, False)
        loss_rows = _find(session, dialog, "FIND_BILL_INFO_ON_EXCEPTION_REG", {"BILL_CODE": bill_code}) if bill_code else []
        types = _complaint_types(session, dialog, user_info, values["APPEAL_TYPE"], values["CATEGORY"]) if values["CATEGORY"] else []
        type_pick = _pick(types, "COMPLAINT_TYPE", values["EXCEPTION_TYPE"])
        type_rows = _find(session, dialog, "FIND_TAB_EXCEPTION_TYPE", {"COMPLAINT_TYPE": values["EXCEPTION_TYPE"]}) if values["EXCEPTION_TYPE"] else []
        signed_rows = _find(session, dialog, "FIND_TAB_EXCEPTION_TYPE", {"COMPLAINT_TYPE": values["EXCEPTION_TYPE"], "TYPE_STATUS": 1}) if values["EXCEPTION_TYPE"] else []
        type_row = type_rows[0] if type_rows else {}
        extra: dict[str, Any] = {}
        if values["EXCEPTIONSITE_SIDE_CODE"]:
            from shared.original_page_actions import accused_site_types

            sites = _paged(session, dialog, _side_site_call(values["EXCEPTION_TYPE"]),
                           {"key": values["EXCEPTIONSITE_SIDE_CODE"], "SITE_TYPE": accused_site_types((type_pick or {}).get("ACCUSED_SITE_TYPE"))})
            site = _pick(sites, "SITE_CODE", values["EXCEPTIONSITE_SIDE_CODE"])
            if site is None and values["BL_BANGDING_SITE"] != "1":
                raise _rule(ActionRuleError("被投诉网点无效，请重新选择。"))
            if site is not None:
                extra.update({"EXCEPTIONSITE_SIDE": _text(site.get("SITE_NAME")), "EXCEPTION_SIDE_F_CENTER": _text(site.get("SUPERIOR_FINANCE_CENTER")),
                              "EXCEPTION_SIDE_F_CENTER_CODE": _text(site.get("SUPERIOR_FINANCE_CENTER_CODE"))})
            else:  # 操作场改绑网点（系统默认网点），名称取改绑结果
                extra["EXCEPTIONSITE_SIDE"] = _text(payload.get("EXCEPTIONSITE_SIDE"))
        for code_key, call, value_key, name_key, row_code, row_name in (
                ("EXCEPTION_DEPT_SIDE_CODE", "FIND_TAB_DEPT_COMBOBOX", "DEPT_CODE", "EXCEPTION_DEPT_SIDE", "DEPT_CODE", "DEPT_NAME"),
                ("EXCEPTION_MAN_SIDE_CODE", "FIND_TAB_EMPLOYEE_COMBOBOX", "EMPLOYEE_CODE", "EXCEPTION_MAN_SIDE", "EMPLOYEE_CODE", "EMPLOYEE_NAME")):
            if values[code_key]:
                found = _pick(_paged(session, dialog, call, {"key": values[code_key]}), value_key, values[code_key])
                if found is None:
                    raise _rule(ActionRuleError("被投诉部门或人员无效，请重新选择。"))
                extra[name_key] = _text(found.get(row_name))
        if values["BL_AGENT"] == "1" and values["EXCEPTION_SITE_CODE"]:
            site = _pick(_paged(session, dialog, "FIND_SITE_INFO_ON_EXCEPTION_COMBOX", {"key": values["EXCEPTION_SITE_CODE"]}),
                         "SITE_CODE", values["EXCEPTION_SITE_CODE"])
            if site is None:
                raise _rule(ActionRuleError("投诉网点无效，请重新选择。"))
            extra.update({"EXCEPTION_SITE": _text(site.get("SITE_NAME")), "EXCEPTION_FINANCE_CENTER": _text(site.get("SUPERIOR_FINANCE_CENTER")),
                          "EXCEPTION_FINANCE_CENTER_CODE": _text(site.get("SUPERIOR_FINANCE_CENTER_CODE"))})
        elif values["BL_AGENT"] != "1":
            values["EXCEPTION_SITE_CODE"] = _text(row.get("EXCEPTION_SITE_CODE")) if operation == "update" else _text(user_info.get("loginSiteCode"))
            extra["EXCEPTION_SITE"] = _text(row.get("EXCEPTION_SITE")) if operation == "update" else _text(user_info.get("loginSiteName"))
        subjects = _find(session, dialog, "FIND_TAB_EXCEPTION_FILE_NEW", {"EXCEPTION_TYPE_CODE": _text((type_pick or {}).get("TYPE_CODE")),
                                                                         "pageIndex": 0, "pageSize": 100}, paged=True) if type_pick else []
        exception_id = _text(row.get("EXCEPTION_ID"))
        removed = {guid for guid in _text(payload.get("remove_paths")).split(",") if guid}
        existing = [entry for entry in (_paths(session, dialog, exception_id, "投诉方附件") if exception_id else []) if _text(entry.get("GUID")) not in removed]
        new_files: dict[str, list[dict[str, Any]]] = {}
        try:
            for key, value in payload.items():
                if key.startswith("file__") and value:
                    new_files[key.removeprefix("file__")] = attachments(value, "ronghui", "complaint_form")
        except AttachmentError as exc:
            raise _rule(ActionRuleError(str(exc))) from None
        files: dict[str, list[Any]] = {}
        for entry in existing:
            files.setdefault(_text(entry.get("FILE_CODE")), []).append(entry)
        for code, items in new_files.items():
            files.setdefault(code, []).extend(items)
        check_bill = bill if operation == "create" else {"SIGN_DATE": _text(row.get("SIGN_DATE")), "SEND_SITE_CODE": _text(row.get("SEND_SITE_CODE")),
                                                         "BL_SIGNS_MARKING": "0"}
        duplicate_query = {"BILL_CODE": bill_code, "EXCEPTION_TYPE": values["EXCEPTION_TYPE"], "APPEAL_TYPE": values["APPEAL_TYPE"]}
        if _text(type_row.get("REPEAT_SITE_COMPLAINT")) == "1":
            duplicate_query["EXCEPTION_SITE_CODE"] = values["EXCEPTION_SITE_CODE"]
        duplicates = _find(session, dialog, "FIND_EXCETION_INFO_VALIDATE", duplicate_query) if values["EXCEPTION_TYPE"] else []
        duplicate = bool(duplicates) and _text(duplicates[0].get("EXCEPTION_ID")) != exception_id
        trajectory = lambda call: {_text(r.get("SITE_CODE")) for r in _find(session, dialog, call, {"BILL_CODE": bill_code})}  # noqa: E731
        side_ok = self_ok = True
        if _text(type_row.get("BL_RELATED_SITE")) == "1":
            side_ok = values["EXCEPTIONSITE_SIDE_CODE"] in trajectory("FIND_TRAJECTORY_SITECODE_ORDER" if from_order else "FIND_TRAJECTORY_SITECODE")
        if _text(type_row.get("BL_RELATED_SITE1")) == "1":
            self_ok = values["EXCEPTION_SITE_CODE"] in trajectory("FIND_TRAJECTORY_SITECODE_ORDER1" if from_order else "FIND_TRAJECTORY_SITECODE")
        car = None
        if values["EXCEPTION_TYPE"] == "延误请车":
            car = any(_find(session, dialog, "FIND_TAB_WORK_ORDER_DATA", {"BILL_CODE": bill_code, "WORK_NAME": name}) for name in ("客诉加急请车", "加急请车"))
        collar_bill = None
        if values["EXCEPTION_TYPE"] == "围板箱录单不规范":
            collar_rows = _find(session, dialog, "FIND_BILL_BY_BILL_CODE", {"BILL_CODE": bill_code})
            collar_bill = collar_rows[0] if collar_rows else None
        server_now = _server_now(session, dialog)
        try:
            validate_complaint_form(values, type_meta=_type_meta(type_pick) if type_pick else None, type_row=type_row,
                                    signed_type_row=signed_rows[0] if signed_rows else None, bill=check_bill, from_order=from_order,
                                    loss_bill=loss_rows[0] if loss_rows else None, subjects=subjects, files=files, duplicate=duplicate,
                                    side_in_trajectory=side_ok, self_in_trajectory=self_ok, login_site_code=_text(user_info.get("loginSiteCode")),
                                    now=dt.datetime.strptime(server_now, "%Y-%m-%d %H:%M:%S"), car_work_orders=car, collar_bill=collar_bill)
        except ActionRuleError as exc:
            raise _rule(exc) from None
        if type_pick is None:
            raise _rule(ActionRuleError("请把信息填写完整"))
        if operation == "create":
            ids = _find(session, dialog, "FIND_EXCEPTION_ID_ON_INSERT_EXCEPTION", {})
            exception_id = _text(ids[0].get("EXCEPTION_ID")) if ids else ""
            if not exception_id:
                raise ProcessingError("INVALID_RESPONSE", "原系统没有返回投诉编号。")
            extra.update(complaint_bill_fields(bill, from_order))
            extra.update({"EXCEPTION_MAN": _text(user_info.get("loginEmpName")), "EXCEPTION_MAN_CODE": _text(user_info.get("loginEmpCode"))})
        elif values["EXCEPTION_TYPE"] != _text(row.get("EXCEPTION_TYPE")):
            info = _find(session, dialog, "FIND_EXCEPTION_TYPE_PAGE", {"COMPLAINT_TYPE": values["EXCEPTION_TYPE"]})
            extra["EXCEPTION_TYPE_DATA_FROM"] = _text(info[0].get("REMARK")) if info else ""
        extra.update({"EXCEPTION_ID": exception_id, "DEPT_NAME": _text(type_pick.get("DEPT_NAME")),
                      "BL_NOTITY_DEBITEDPPARTY": _text(type_pick.get("BL_NOTITY_DEBITEDPPARTY")) or _text(row.get("BL_NOTITY_DEBITEDPPARTY"))})
        if values["EXCEPTION_TYPE"] != "围板箱录单不规范":
            values["COLLAR_NUMBER_LIST"] = ""
        saved_row = complaint_save_row(operation, {**values, **extra}, row, user_info, server_now)
        for guid in removed:  # 原页点“删除”即删附件（TAB_EXCEPTION_PATH_DEL）
            entry = next((e for e in _paths(session, dialog, exception_id, "投诉方附件") if _text(e.get("GUID")) == guid), None)
            if entry is not None:
                _save(session, dialog, [("TAB_EXCEPTION_PATH_DEL", [entry])], "融辉删除投诉附件")
        tables = [("TAB_EXCEPTION_ADD" if operation == "create" else "TAB_EXCEPTION_UPT", [saved_row])]
        pictures = complaint_attachment_rows(new_files, exception_id, user_info, dt.datetime.now(base.SHANGHAI_TZ))
        if pictures:
            tables.append(("TAB_EXCEPTION_PATH_ADD", pictures))
        result = _save(session, dialog, tables, "融辉投诉登记")
        fresh = _fresh_complaint(session, parent, exception_id) or {}
        if _text(fresh.get("EXCEPTION_TYPE")) != values["EXCEPTION_TYPE"] or _text(fresh.get("EXCEPTION_MAN_PHONE")) != values["EXCEPTION_MAN_PHONE"]:
            raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "投诉已提交，但读回的投诉内容不一致，请到原系统核对，不要重复登记。")
        return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": _text(item.get("external_id")),
                "exception_id": exception_id}
    return handler


def _fresh_complaint(session: Any, context: dict[str, str], exception_id: str) -> dict[str, Any] | None:
    rows = _find(session, context, "FIND_TAB_EXCEPTION_REGISTER", {"EXCEPTION_ID": exception_id})
    return rows[0] if rows else None


def _complaint_filed_cancel(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    from shared.original_page_actions import ActionRuleError, complaint_cancel_block, complaint_cancel_check

    exception_id = _text(item.get("external_id"))
    user_info = _user_info(session)
    context = base._resolve_ronghui_page_context(session, FILED_MENU)
    row = _complaint_row(session, context, "FIND_TAB_EXCEPTION_REGISTER_CS", user_info, exception_id)
    try:
        blocked = complaint_cancel_block(row, user_info)
        if blocked:
            raise ActionRuleError(blocked)
        complaint_cancel_check(_fresh_complaint(session, context, exception_id))
    except ActionRuleError as exc:
        raise _rule(exc) from None
    result = _save(session, context, [("TAB_EXCEPTION_DEL", [row])], "融辉取消投诉")
    if _fresh_complaint(session, context, exception_id) is not None:
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "取消投诉已提交，但原系统仍能读到这条投诉，请到原系统核对。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": exception_id}


def _save_paths(session: Any, context: dict[str, str], rows: list[dict[str, Any]]) -> None:
    for row in rows:  # 原页逐个附件单独保存
        _save(session, context, [("TAB_EXCEPTION_PATH_ADD", [row])], "融辉附件")


def _complaint_filed_appeal(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    from shared.original_page_actions import ActionRuleError, complaint_appeal_update, exception_path_row, validate_complaint_appeal

    exception_id = _text(item.get("external_id"))
    user_info = _user_info(session)
    context = base._resolve_ronghui_page_context(session, FILED_MENU)
    row = _complaint_row(session, context, "FIND_TAB_EXCEPTION_REGISTER_CS", user_info, exception_id)
    submitted = bool(_paths(session, context, exception_id, "被投诉方附件"))
    try:
        fields = validate_complaint_appeal(row, payload, dt.datetime.now(base.SHANGHAI_TZ), submitted)
    except ActionRuleError as exc:
        raise _rule(exc) from None
    server_now = _server_now(session, context)
    result = _save(session, context, [("TAB_EXCEPTION_UPT", [complaint_appeal_update(row, fields, user_info, server_now)])], "融辉提交申诉")
    _save_paths(session, context, [exception_path_row(exception_id, file["file_name"], file["file_path"], "被投诉方附件", user_info, server_now)
                                   for _label, file in fields["files"]])
    fresh = _fresh_complaint(session, context, exception_id) or {}
    if _text(fresh.get("APPEAL_CONTENT")) != fields["content"]:
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "申诉已提交，但读回的申诉说明不一致，请到原系统核对。")
    if len(_paths(session, context, exception_id, "被投诉方附件")) < len(fields["files"]):
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "申诉已保存，但附件没有全部读回，请到原系统核对附件。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": exception_id}


def _complaint_filed_claim(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    from shared.original_page_actions import CLAIM_SLOTS, ActionRuleError, complaint_claim_update, exception_path_row, validate_complaint_claim

    exception_id = _text(item.get("external_id"))
    user_info = _user_info(session)
    context = base._resolve_ronghui_page_context(session, FILED_MENU)
    row = _complaint_row(session, context, "FIND_TAB_EXCEPTION_REGISTER_CS", user_info, exception_id)
    submitted = any(_paths(session, context, exception_id, label) for _key, label in CLAIM_SLOTS)
    try:
        fields = validate_complaint_claim(row, payload, submitted)
    except ActionRuleError as exc:
        raise _rule(exc) from None
    server_now = _server_now(session, context)
    result = _save(session, context, [("TAB_EXCEPTION_UPT", [complaint_claim_update(row, user_info, server_now)])], "融辉提交材料")
    _save_paths(session, context, [exception_path_row(exception_id, file["file_name"], file["file_path"], label, user_info, server_now)
                                   for label, file in fields["files"]])
    missing = [label for label, _file in fields["files"] if not _paths(session, context, exception_id, label)]
    if missing:
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", f"材料已提交，但{('、'.join(missing))}没有读回，请到原系统核对。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": exception_id}


def _appeal_rows(session: Any, context: dict[str, str], user_info: dict[str, Any], identifier: str) -> list[dict[str, Any]]:
    rows = _all_rows(session, context, "FIND_TAB_EXCEPTION_APPEAL", _site_scope(user_info))
    return [row for row in rows if f"{_text(row.get('EXCEPTION_ID'))}:{_text(row.get('CREATE_DATE'))}" == identifier]


def _appeal_delete(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    from shared.original_page_actions import appeal_delete_block

    identifier = _text(item.get("external_id"))
    user_info = _user_info(session)
    context = base._resolve_ronghui_page_context(session, APPEAL_MENU)
    rows = _appeal_rows(session, context, user_info, identifier)
    if len(rows) != 1:
        raise ProcessingError("PROBLEM_NOT_FOUND", "原系统找不到这条申诉，请刷新后重试。")
    blocked = appeal_delete_block(rows[0])
    if blocked:
        raise ProcessingError("REPLY_RULE_REJECTED", blocked)
    result = _save(session, context, [("TAB_EXCEPTION_APPEAL_DEL", [rows[0]])], "融辉删除申诉")
    if _appeal_rows(session, context, user_info, identifier):
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "删除已提交，但原系统仍能读到这条申诉，请到原系统核对。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": identifier}


def _pickup_row(session: Any, context: dict[str, str], user_info: dict[str, Any], order_id: str) -> dict[str, Any]:
    window = _window()
    data = {"searchDateType": "CREATE_DATE", "CREATE_DATE": window, "SEARCH_DATE_RANGE": window, **_site_scope(user_info)}
    matches = [row for row in _all_rows(session, context, "FIND_TAB_UNITE_ORDERS_DQJ", data)
               if _text(row.get("TX_LOGISTIC_ID")) == order_id]
    if len(matches) != 1:
        raise ProcessingError("PROBLEM_NOT_FOUND", "原系统找不到这张代取件订单，请刷新后重试。")
    return matches[0]


def _pickup_revoke(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    from shared.original_page_actions import pickup_revoke_block, pickup_revoke_row, pickup_status

    order_id = _text(item.get("external_id"))
    user_info = _user_info(session)
    context = base._resolve_ronghui_page_context(session, PICKUP_MENU)
    row = _pickup_row(session, context, user_info, order_id)
    blocked = pickup_revoke_block(row)
    if blocked:
        raise ProcessingError("REPLY_RULE_REJECTED", blocked)
    result = _save(session, context, [("TAB_UNITE_ORDERS_UPT", [pickup_revoke_row(row, user_info, _page_now())])], "融辉撤销代取件")
    if pickup_status(_pickup_row(session, context, user_info, order_id)) != "3":
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "撤销已提交，但读回的订单状态不是已取消，请到原系统核对。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": order_id}


ORDER_MENU = "订单管理"


def order_rows(session: Any, context: dict[str, str], user_info: dict[str, Any], *, status: str = "") -> list[dict[str, Any]]:
    """“订单管理”原页查询（getQueryParam：按创建时间、本网点范围），最近 31 天。"""
    window = _window()
    data = {"searchDateType": "CREATE_DATE", "CREATE_DATE": window, "SEARCH_DATE_RANGE": window, "CODE_TYPE": "ORDER_BILL",
            **_site_scope(user_info), **({"STATUS": status} if status else {})}
    return _all_rows(session, context, "FIND_TAB_UNITE_ORDERS", data)


def _order_row(session: Any, context: dict[str, str], user_info: dict[str, Any], order_id: str) -> dict[str, Any] | None:
    matches = [row for row in order_rows(session, context, user_info) if _text(row.get("TX_LOGISTIC_ID")) == order_id]
    if len(matches) > 1:
        raise ProcessingError("INVALID_RESPONSE", "原系统同一订单号返回了多条记录，请到原系统核对。")
    return matches[0] if matches else None


def _check_pickup_blacklist(session, context, row, user_info):
    """Single-order getOrderFun checks the receiving station before a 代取件 can be accepted."""
    site_code = _text(row.get("PREPARE_SITE_CODE"))
    if not site_code or site_code != _text(user_info.get("loginSiteCode")):
        raise ProcessingError("REPLY_RULE_REJECTED", "代取件接单网点编码与登录网点不符，请人工核对。")
    try:
        entries = _find(session, context, "FIND_TAB_PICKUP_BLACKLIST",
                        {"SITE_CODE": site_code, "IS_DEL": 0, "START_DATE1": _page_now()}, include_total=True)
    except (base.CustomerServiceProblemError, OSError):
        raise ProcessingError("REPLY_RULE_REJECTED", "查询代取件网点黑名单失败，未接单，请人工核对。") from None
    if not isinstance(entries, list):
        raise ProcessingError("REPLY_RULE_REJECTED", "代取件网点黑名单返回格式异常，未接单，请人工核对。")
    if entries:
        raise ProcessingError("REPLY_RULE_REJECTED", "接单网点在融辉代取件黑名单中，不能接单。")


def _order_accept(session: Any, item: dict[str, Any], payload: dict[str, Any], *, before_send=None) -> dict[str, Any]:
    from shared.original_page_actions import (
        ORDER_ACCEPTED_STATUS, automatic_accept_block, order_accept_block, order_accept_row, order_status,
    )

    order_id = _text(item.get("external_id"))
    user_info = _user_info(session)
    context = base._resolve_ronghui_page_context(session, ORDER_MENU)
    row = _order_row(session, context, user_info, order_id)
    if row is None:
        raise ProcessingError("PROBLEM_NOT_FOUND", "原系统找不到这张订单，请刷新后重试。")
    blocked = order_accept_block(row, _text(user_info.get("loginSiteName")))
    if not blocked and payload.get("automatic") is True:
        blocked = automatic_accept_block("ronghui", row)
    if blocked:
        raise ProcessingError("REPLY_RULE_REJECTED", blocked)
    if row.get("ORDER_TYPE") == "代取件":
        _check_pickup_blacklist(session, context, row, user_info)
    if before_send is not None:
        before_send(row)
    result = _save(session, context, [("TAB_UNITE_ORDERS_UPT", [order_accept_row(row, user_info, _page_now())])],
                   "融辉订单接单")
    after = _order_row(session, context, user_info, order_id)
    if (after is None or order_status(after) != ORDER_ACCEPTED_STATUS
            or payload.get("automatic") is True and any(_text(row.get(k)) != _text(after.get(k))
                for k in ("TX_LOGISTIC_ID", "ORDER_TYPE", "PREPARE_SITE", "PREPARE_SITE_CODE", "CREATE_DATE"))):
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "接单已提交，但读回的订单状态不是待揽收，请到原系统核对，不要重复接单。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": order_id}


# ---------------------------------------------------------------------------------------------
# 暂存附件（韵达快运工单回复、调拨件异常图片随处理动作一起提交）
# ---------------------------------------------------------------------------------------------

STAGE_DIR = Path(tempfile.gettempdir()) / "boyi-original-page-staged"
STAGE_TTL_SECONDS = 2 * 3600


def _stage_root() -> Path:
    STAGE_DIR.mkdir(mode=0o700, exist_ok=True)
    now = time.time()
    for old in STAGE_DIR.iterdir():
        try:
            if now - old.stat().st_mtime > STAGE_TTL_SECONDS:
                old.unlink()
        except OSError:
            pass
    return STAGE_DIR


def stage_file(source: Path, file_name: str) -> dict[str, Any]:
    from shared.original_page_attachments import staged_descriptor

    staged_id = uuid.uuid4().hex
    target = _stage_root() / staged_id
    data = source.read_bytes()
    target.write_bytes(data)
    target.chmod(0o600)
    (_stage_root() / f"{staged_id}.name").write_text(Path(file_name).name[:255], encoding="utf-8")
    return staged_descriptor(Path(file_name).name[:255], staged_id)


def _staged(descriptor: dict[str, Any]) -> tuple[str, bytes]:
    staged_id = _text(descriptor.get("file_path")).removeprefix("staged:")
    if not re.fullmatch(r"[0-9a-f]{32}", staged_id):
        raise ProcessingError("REPLY_RULE_REJECTED", "附件无效，请重新上传。")
    path = _stage_root() / staged_id
    if not path.is_file():
        raise ProcessingError("REPLY_RULE_REJECTED", "附件已过期，请重新上传。")
    name_file = _stage_root() / f"{staged_id}.name"
    name = name_file.read_text(encoding="utf-8") if name_file.is_file() else staged_id
    return name, path.read_bytes()


def _discard_staged(descriptors: list[dict[str, Any]]) -> None:
    for descriptor in descriptors:
        staged_id = _text(descriptor.get("file_path")).removeprefix("staged:")
        if re.fullmatch(r"[0-9a-f]{32}", staged_id):
            (STAGE_DIR / staged_id).unlink(missing_ok=True)
            (STAGE_DIR / f"{staged_id}.name").unlink(missing_ok=True)


# ---------------------------------------------------------------------------------------------
# 韵达快运工单（CSSP）
# ---------------------------------------------------------------------------------------------

CSSP_ORIGIN = "https://cssp.yunda56.com"
CSSP_PAGE = f"{CSSP_ORIGIN}/cssp/vue/index.html#/work-order/deal"


def _cssp(session: Any, method: str, path: str, **kwargs: Any) -> Any:
    response = getattr(session, method)(CSSP_ORIGIN + path, headers={"Referer": CSSP_PAGE}, timeout=30, allow_redirects=False, **kwargs)
    if getattr(response, "status_code", 200) in (301, 302, 303, 401):
        raise ProcessingError("AUTH_REQUIRED", "韵达工单系统登录已失效，请到业务账号重新登录韵达。")
    try:
        return response.json()
    except ValueError:
        raise ProcessingError("INVALID_RESPONSE", "韵达工单系统没有返回有效数据。") from None


def _cssp_ok(result: Any, label: str) -> None:
    code = result.get("code") if isinstance(result, dict) else None
    if code is not None and code not in (0, 200, "0", "200"):
        raise ProcessingError("SOURCE_WRITE_FAILED", f"{label}失败：{_text(result.get('msg') or result.get('message')) or '原系统拒绝'}")
    if not isinstance(result, dict):
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", f"{label}已提交，但原系统没有返回结果，请到原系统核对，不要重复操作。")


def _cssp_detail(session: Any, complaint_id: str) -> dict[str, Any]:
    from urllib.parse import quote

    info = _cssp(session, "get", f"/cssp/comp/sysCompMain/compInfo/{quote(complaint_id, safe='')}")
    if not isinstance(info, dict) or _text(info.get("complaintId")) != complaint_id:
        raise ProcessingError("PROBLEM_NOT_FOUND", "韵达工单系统读不到这张工单，请刷新后重试。")
    return info


def _cssp_history_size(session: Any, complaint_id: str) -> int:
    from urllib.parse import quote

    detail = _cssp(session, "get", f"/cssp/comp/sysCompMain/handlingDetail/{quote(complaint_id, safe='')}")
    if isinstance(detail, list):
        return len(detail)
    if isinstance(detail, dict):
        return sum(len(value) for value in detail.values() if isinstance(value, list))
    return 0


def _cssp_process(session: Any, operation: str, item: dict[str, Any], payload: dict[str, Any], *, before_send=None) -> dict[str, Any]:
    from shared.original_page_actions import CSSP_OPERATIONS, ActionRuleError, validate_cssp

    complaint_id = _text(item.get("external_id"))
    detail = _cssp_detail(session, complaint_id)
    auto_prompt = operation == "prompt_resp" and payload.get("contact") == "complainant"
    if auto_prompt:
        from shared.automatic_service_rules import REVIEW, automatic_reply_blocked

        if automatic_reply_blocked(detail, "compContent", payload.get("dealContent")):
            raise ProcessingError("REPLY_RULE_REJECTED", REVIEW)
        # 工单自动响应（2026-12-04）：外呼人按原页默认——身份“投诉人”，姓名电话取本次读到的详情。
        payload = {"putboundIdentity": "投诉人", "customerName": _text(detail.get("comper")),
                   "callNumber": _text(detail.get("comperPhone")), "dealContent": payload.get("dealContent")}
    try:
        fields = validate_cssp(operation, detail, payload, dt.datetime.now(base.SHANGHAI_TZ))
    except ActionRuleError as exc:
        raise _rule(exc) from None
    params = {**fields["params"], "complaintId": complaint_id}
    endpoint = CSSP_OPERATIONS[operation][1]
    if auto_prompt:
        if before_send is not None:
            before_send(detail)
        # 只有同一工单变为“已响应”才通知。写后登录失效或详情消失不能归为尚未写入。
        try:
            result = _cssp(session, "post", endpoint, params=params)
            _cssp_ok(result, "韵达工单立即响应")
            if result.get("code") is None:
                raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "韵达未返回响应结果码。")
            after_detail = _cssp_detail(session, complaint_id)
        except (ProcessingError, base.TMSAuthStateError, OSError) as exc:
            if isinstance(exc, ProcessingError) and exc.code == "SOURCE_WRITE_FAILED":
                raise
            raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "立即响应提交结果不明，请到韵达核对。") from None
        if _text(after_detail.get("compStatus")) != "2":
            raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "立即响应已提交，未确认工单已响应，请到韵达核对。")
        return {"ok": True, "verified": True, "external_id": complaint_id}

    before = _cssp_history_size(session, complaint_id)
    if operation == "reply_handling":
        # replyHandling.do 以表单提交（字段 + 多个 files）。
        files = [("files", _staged(descriptor)) for descriptor in fields["files"]]
        result = _cssp(session, "post", endpoint, data=params, files=[(key, (name, data)) for key, (name, data) in files] or None)
    else:
        result = _cssp(session, "post", endpoint, params=params)
    _cssp_ok(result, f"韵达工单{CSSP_OPERATIONS[operation][0]}")
    _discard_staged(fields["files"])
    after_detail = _cssp_detail(session, complaint_id)
    if _text(after_detail.get("compStatus")) == _text(detail.get("compStatus")) and _cssp_history_size(session, complaint_id) <= before:
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "已提交，但工单的处理记录和状态都没有变化，请到原系统核对，不要重复操作。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": complaint_id}


def _cssp_user(session: Any) -> dict[str, Any]:
    identity = _cssp(session, "get", "/cssp/sys/user/getUser")
    user = (identity or {}).get("User") if isinstance(identity, dict) else None
    if not isinstance(user, dict) or not _text(user.get("userId")):
        raise ProcessingError("AUTH_REQUIRED", "韵达工单系统用户信息读取失败，请重新登录韵达。")
    return user


def _cssp_people(session: Any, key: str) -> list[dict[str, str]]:
    """转人员的人员查询（getDeptEmp：全数字按工号 empid，否则按姓名 empname；gs 为本机构）。"""
    params = {"gs": _text(_cssp_user(session).get("deptId"))}
    params["empid" if re.fullmatch(r"[0-9]+", key) else "empname"] = key
    rows = _cssp(session, "get", "/cssp/comp/loadCommon/getDeptEmp", params=params)
    items = rows.get("rows") if isinstance(rows, dict) else rows
    return [{"SITE_CODE": _text(row.get("code")), "SITE_NAME": f"{_text(row.get('name'))}({_text(row.get('code'))})"}
            for row in (items or []) if isinstance(row, dict) and _text(row.get("code"))][:20]


def _cssp_people_search(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    key = _text(payload.get("key"))
    if not re.fullmatch(r"[\w\u4e00-\u9fa5]{1,20}", key):
        raise ProcessingError("REPLY_RULE_REJECTED", "请输入姓名或工号。")
    return {"ok": True, "sites": _cssp_people(session, key)}


def _cssp_belongs_to(session: Any, complaint_id: str, waybill: str, user_code: str, user_name: str) -> bool:
    from agent.tms_runtime.monitoring_yunda import work_order_time_params

    params = {"offset": 0, "limit": 50, "listIds": waybill} if waybill else {"offset": 0, "limit": 200}
    rows = _cssp(session, "get", "/cssp/comp/sysComplaintSearch/compDealPageQuery",
                 params={**params, **work_order_time_params()})
    items = rows.get("rows") if isinstance(rows, dict) else rows
    row = next((entry for entry in (items or []) if isinstance(entry, dict) and _text(entry.get("complaintId")) == complaint_id), None)
    if row is None:
        return False
    owner = " ".join(_text(row.get(key)) for key in ("belongUser", "belongUserId", "belongUserName"))
    return user_code in owner or (bool(user_name) and user_name in owner)


def _cssp_appoint(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    from shared.original_page_actions import CSSP_APPOINT_STATUSES

    complaint_id = _text(item.get("external_id"))
    user_code = _text(payload.get("user_code"))
    if not user_code:
        raise ProcessingError("REPLY_RULE_REJECTED", "此项必填")
    detail = _cssp_detail(session, complaint_id)
    try:
        status = int(_text(detail.get("compStatus")))
    except ValueError:
        status = None
    if status not in CSSP_APPOINT_STATUSES:
        raise ProcessingError("REPLY_RULE_REJECTED", "该工单当前状态不能转人员")
    people = [person for person in _cssp_people(session, user_code) if person["SITE_CODE"] == user_code]
    if len(people) != 1:
        raise ProcessingError("REPLY_RULE_REJECTED", "本机构里找不到这个人员，请重新选择。")
    result = _cssp(session, "post", "/cssp/comp/sysCompDeal/receiveAppointUser.do", params={"userId": user_code, "complaintIds": complaint_id})
    _cssp_ok(result, "韵达工单转人员")
    name = people[0]["SITE_NAME"].rsplit("(", 1)[0]
    if not _cssp_belongs_to(session, complaint_id, _text(item.get("waybill_no")), user_code, name):
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "转人员已提交，但读回的工单归属人不是所选人员，请到原系统核对。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": complaint_id}


def _cssp_waiting(session: Any, operation: str) -> int:
    from shared.original_page_actions import CSSP_RECEIVE

    response = session.post(CSSP_ORIGIN + CSSP_RECEIVE[operation][2], headers={"Referer": CSSP_PAGE}, timeout=20, allow_redirects=False)
    text = _text(getattr(response, "text", ""))
    try:
        value = response.json()
    except ValueError:
        value = text
    if isinstance(value, dict):
        raise ProcessingError("SOURCE_QUERY_FAILED", _text(value.get("msg")) or "本站待接单量读取失败。")
    if type(value) is int:  # 原系统返回 JSON 数字；0 不能经 _text 变成空串（2026-12-06）
        return value
    try:
        return int(_text(value))
    except ValueError:
        raise ProcessingError("INVALID_RESPONSE", "韵达工单系统没有返回待接单量。") from None


def _cssp_waiting_lookup(operation: str) -> Handler:
    def handler(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "value": str(_cssp_waiting(session, operation))}
    return handler


def _cssp_receive(operation: str) -> Handler:
    def handler(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        from shared.original_page_actions import CSSP_RECEIVE, ActionRuleError, validate_receive_num

        try:
            count = validate_receive_num(payload)
        except ActionRuleError as exc:
            raise _rule(exc) from None
        before = _cssp_waiting(session, operation)
        result = _cssp(session, "post", CSSP_RECEIVE[operation][1], params={"receiveNum": count})
        _cssp_ok(result, f"韵达工单{CSSP_RECEIVE[operation][0]}")
        if _cssp_waiting(session, operation) >= before:
            raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "接单已提交，但本站待接单量没有减少，请到原系统核对，不要重复接单。")
        return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": _text(item.get("external_id"))}
    return handler


def _cssp_receive_all(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """工单自动响应（2026-12-04 用户定：先自动接单再响应）：把本站“加急工单”“普通工单”待接单量全部接到本账号，
    逐类提交后读回待接单量确认减少；没有待接单的不提交。

    2026-12-06：账号没有某类接单按钮权限（原页 v-control，来源 /cssp/sys/menu/newTree）时跳过这一类，
    与消息中心按钮同口径；否则没有“加急工单接单”权限的账号查加急量就被拒（code 805），普通接单永远跑不到。
    权限读不到时不预判，两类都试，由原系统拒绝。"""
    from shared.original_page_actions import CSSP_RECEIVE, _allowed, cssp_permissions

    try:
        permissions = cssp_permissions(_cssp(session, "get", "/cssp/sys/menu/newTree")) or None
    except ProcessingError:
        permissions = None
    received: dict[str, int] = {}
    skipped: list[str] = []
    for operation in ("urgent_receive", "receive"):
        if not _allowed(operation, permissions):
            received[operation] = 0
            skipped.append(operation)
            continue
        waiting = _cssp_waiting(session, operation)
        if waiting <= 0:
            received[operation] = 0
            continue
        result = _cssp(session, "post", CSSP_RECEIVE[operation][1], params={"receiveNum": waiting})
        _cssp_ok(result, f"韵达工单{CSSP_RECEIVE[operation][0]}")
        after = _cssp_waiting(session, operation)
        if after >= waiting:
            raise ProcessingError("WRITE_OUTCOME_UNKNOWN", f"{CSSP_RECEIVE[operation][0]}已提交，但本站待接单量没有减少，请到原系统核对。")
        received[operation] = waiting - after
    if len(skipped) == len(CSSP_RECEIVE):
        raise ProcessingError("REPLY_RULE_REJECTED", "这个韵达账号在快运工单系统里没有接单权限，请先申请“接单”权限。")
    return {"ok": True, "verified": True, "received": received, "skipped": skipped, "external_id": _text(item.get("external_id"))}


def _cui_pending(session: Any, user_id: str, waybill: str, col_id: str) -> bool:
    rows = _cssp(session, "get", "/cssp/collaboration/sysCollaborationManage/cuiPageQuery",
                 params={"offset": 0, "limit": 100, "userId": user_id, "listId": waybill})
    items = rows.get("rows") if isinstance(rows, dict) else rows
    return any(_text(row.get("colId")) == col_id for row in (items or []) if isinstance(row, dict))


def _cui_reply(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    from shared.original_page_actions import CSSP_CUI_REPLY, ActionRuleError, validate_cui_reply

    col_id = _text(item.get("colId"))
    if not col_id:
        raise ProcessingError("MISSING_REQUIRED_FIELDS", "缺少催单编号。")
    identity = _cssp(session, "get", "/cssp/sys/user/getUser")
    user_id = _text(((identity or {}).get("User") or {}).get("userId")) if isinstance(identity, dict) else ""
    if not user_id:
        raise ProcessingError("AUTH_REQUIRED", "韵达工单系统用户信息读取失败，请重新登录韵达。")
    waybill = _text(item.get("waybill_no"))
    if not _cui_pending(session, user_id, waybill, col_id):
        raise ProcessingError("REPLY_RULE_REJECTED", "这条催单已不在待回复列表，可能已经回复过。")
    try:
        fields = validate_cui_reply(payload)
    except ActionRuleError as exc:
        raise _rule(exc) from None
    result = _cssp(session, "post", CSSP_CUI_REPLY, params={**fields, "colId": col_id})
    _cssp_ok(result, "韵达催单回复")
    if _cui_pending(session, user_id, waybill, col_id):
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "催单回复已提交，但这条催单仍在待回复列表，请到原系统核对，不要重复回复。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": _text(item.get("external_id"))}


# ---------------------------------------------------------------------------------------------
# 韵达调拨件确认
# ---------------------------------------------------------------------------------------------

TRANSFER_ROOT = "https://kyinms.yunda56.com/ky_inms/public/index.php/business/replaceLogistics/ReplaceLogisticsConfirm"
TRANSFER_PAGE = f"{TRANSFER_ROOT}/index.html?page=tab"  # 与 monitoring_yunda.TRANSFER_PAGE 相同
YUNDA_SITE_URL = "https://kyinms.yunda56.com/ky_inms/public/index.php/like/getWebsite.html"


def _inms(session: Any, url: str, data: Any = None, files: Any = None) -> Any:
    response = session.post(url, data=data, files=files, headers={"Referer": TRANSFER_PAGE, "X-Requested-With": "XMLHttpRequest"},
                            timeout=30, allow_redirects=False)
    if getattr(response, "status_code", 200) in (300, 301, 302, 303, 401):
        raise ProcessingError("AUTH_REQUIRED", "韵达登录已失效，请到业务账号重新登录韵达。")
    try:
        return response.json()
    except ValueError:
        raise ProcessingError("INVALID_RESPONSE", "韵达没有返回有效数据。") from None


def _transfer_rows(session: Any, status: str) -> list[dict[str, Any]]:
    today = dt.datetime.now(base.SHANGHAI_TZ).date()
    start = today - dt.timedelta(days=30)
    rows: list[dict[str, Any]] = []
    for page in range(1, 11):
        payload = _inms(session, f"{TRANSFER_ROOT}/list.html", data={
            "start_date": start.isoformat(), "start_time": "00:00:00", "end_date": today.isoformat(), "end_time": "23:59:59",
            "Replace_Status": status, "page": page, "rows": 100})
        batch = payload.get("rows") if isinstance(payload, dict) else None
        if not isinstance(batch, list):
            raise ProcessingError("INVALID_RESPONSE", "韵达调拨件列表没有返回数据。")
        rows.extend(row for row in batch if isinstance(row, dict))
        if len(batch) < 100:
            return rows
    raise ProcessingError("TOO_MANY_ROWS", "韵达调拨件记录过多，无法确认这条记录，请到原系统处理。")


def _transfer_row(session: Any, replace_id: str, status: str = "0") -> dict[str, Any] | None:
    matches = [row for row in _transfer_rows(session, status) if _text(row.get("Replace_Id")) == replace_id]
    if len(matches) > 1:
        raise ProcessingError("INVALID_RESPONSE", "同一调拨单返回多条记录，请到原站核对。")
    return matches[0] if matches else None


def _transfer_ok(result: Any, label: str) -> None:
    if not isinstance(result, dict) or _text(result.get("status")) != "1":
        message = _text(result.get("msg")) if isinstance(result, dict) else ""
        raise ProcessingError("SOURCE_WRITE_FAILED", f"{label}失败：{message or '原系统拒绝'}")


def _transfer_accept(session: Any, item: dict[str, Any], payload: dict[str, Any], *, before_send=None) -> dict[str, Any]:
    from shared.original_page_actions import automatic_accept_block

    replace_id = _text(item.get("external_id"))
    current = _transfer_row(session, replace_id)
    if current is None:
        raise ProcessingError("PROBLEM_NOT_FOUND", "这条调拨件已不在待接单列表，请刷新后查看。")
    if payload.get("automatic") is True:
        blocked = automatic_accept_block("yunda", current)
        if blocked:
            raise ProcessingError("REPLY_RULE_REJECTED", blocked)
    if before_send is not None:
        before_send(current)
    result = _inms(session, f"{TRANSFER_ROOT}/accept.html", data={"Replace_Id[]": [replace_id]})
    _transfer_ok(result, "调拨件接单")
    if _transfer_row(session, replace_id) is not None:
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "接单已提交，但这条调拨件仍是待接单，请到原系统核对。")
    if payload.get("automatic") is True:
        accepted = _transfer_row(session, replace_id, "1")
        if (not accepted or _text(accepted.get("Replace_Status_Code")) != "1"
                or any(_text(accepted.get(k)) != _text(current.get(k))
                       for k in ("Replace_Id", "Order_Id", "Order_Source", "Replace_Site_Name", "Create_Time"))):
            raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "接单已提交，未核实同一调拨件的已接单记录，禁止重复提交。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": replace_id}


def _yunda_site_page(session: Any, keyword: str) -> dict[str, Any]:
    payload = _inms(session, YUNDA_SITE_URL, data={"keyword": keyword, "page": 1, "rows": 20})
    return _site_page(payload, "org_id", "org_name")


def _yunda_site_search(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    from shared.original_page_actions import ActionRuleError, site_search_key

    try:
        key = site_search_key(payload.get("key"))
    except ActionRuleError as exc:
        raise _rule(exc) from None
    return _yunda_site_page(session, key)


def _transfer_transfer(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    replace_id = _text(item.get("external_id"))
    site_code = _text(payload.get("site_code"))
    if not site_code:
        raise ProcessingError("REPLY_RULE_REJECTED", "转单网点不能为空")
    if _transfer_row(session, replace_id) is None:
        raise ProcessingError("PROBLEM_NOT_FOUND", "这条调拨件已不在待接单列表，请刷新后查看。")
    result = _inms(session, f"{TRANSFER_ROOT}/transfer.html", data={"Replace_Site_Code": site_code, "Replace_Id[]": [replace_id]})
    _transfer_ok(result, "调拨件转单")
    if _transfer_row(session, replace_id) is not None:
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "转单已提交，但这条调拨件仍在本网点待接单，请到原系统核对。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": replace_id}


def _transfer_abnormal(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    from shared.original_page_actions import ActionRuleError, validate_transfer_abnormal

    replace_id = _text(item.get("external_id"))
    row = _transfer_row(session, replace_id) or _transfer_row(session, replace_id, "1")
    if row is None:
        raise ProcessingError("PROBLEM_NOT_FOUND", "原系统找不到这条调拨件，请刷新后重试。")
    try:
        fields = validate_transfer_abnormal(row, payload)
    except ActionRuleError as exc:
        raise _rule(exc) from None
    _transfer_upload_images(session, replace_id, fields["images"], None)  # 异常登记图片不带 Image_Type
    result = _inms(session, f"{TRANSFER_ROOT}/save.html", data={"Replace_Id[]": [replace_id], "Abnormal_Type": fields["Abnormal_Type"],
                                                               "Abnormal_Remark": fields["Abnormal_Remark"]})
    _transfer_ok(result, "调拨件异常登记")
    _discard_staged([descriptor for _sort, descriptor in fields["images"]])
    after = _transfer_row(session, replace_id) or _transfer_row(session, replace_id, "1") or {}
    if after and _text(after.get("Abnormal_Type")) not in (fields["label"], fields["Abnormal_Type"]):
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "异常登记已提交，但读回的异常类型不一致，请到原系统核对。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": replace_id}


def _yunda_reply_often(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """韵达问题件回复页的“常用回复语”（query/getReplyOften.html，info=1 时 data 为文字列表）。"""
    response = session.post(f"{base.YUNDA_PUBLIC_ROOT}/query/getReplyOften.html",
                            headers=base._yunda_headers(f"{base.YUNDA_PUBLIC_ROOT}/query/index.html"), timeout=20)
    body = str(getattr(response, "text", "") or "")
    base._raise_if_yunda_auth_required(response, body)
    try:
        result = response.json()
    except ValueError:
        raise ProcessingError("INVALID_RESPONSE", "韵达没有返回常用回复语。") from None
    if not isinstance(result, dict) or _text(result.get("info")) != "1":
        raise ProcessingError("SOURCE_QUERY_FAILED", _text((result or {}).get("msg")) or "常用回复语读取失败。")
    replies = [_text(text) for text in (result.get("data") or []) if _text(text)]
    return {"ok": True, "replies": replies[:50]}


def _transfer_any_row(session: Any, replace_id: str) -> dict[str, Any]:
    row = _transfer_row(session, replace_id) or _transfer_row(session, replace_id, "1")
    if row is None:
        raise ProcessingError("PROBLEM_NOT_FOUND", "原系统找不到这条调拨件，请刷新后重试。")
    return row


def _transfer_upload_images(session: Any, replace_id: str, images: list[tuple[int, dict[str, Any]]], image_type: int | None) -> None:
    for sort, descriptor in images:  # 原页每格图片选中即上传并挂到这条调拨件上
        name, data = _staged(descriptor)
        fields: dict[str, Any] = {"Replace_Id": replace_id, "Image_Sort": sort}
        if image_type is not None:
            fields["Image_Type"] = image_type
        _transfer_ok(_inms(session, f"{TRANSFER_ROOT}/uploadAbnormalImage.html", data=fields, files={"file": (name, data)}), f"图片{sort}上传")


def _transfer_delay(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    from shared.original_page_actions import ActionRuleError, validate_transfer_delay

    replace_id = _text(item.get("external_id"))
    row = _transfer_any_row(session, replace_id)
    try:
        fields = validate_transfer_delay(row, payload)
    except ActionRuleError as exc:
        raise _rule(exc) from None
    _transfer_upload_images(session, replace_id, fields["images"], 2)  # 延迟发货证明图 Image_Type=2
    result = _inms(session, f"{TRANSFER_ROOT}/delay.html", data={"Replace_Id": replace_id, "Delay_Day": fields["Delay_Day"],
                                                                "Delay_Reason": fields["Delay_Reason"]})
    if not isinstance(result, dict) or _text(result.get("info")) != "1":
        raise ProcessingError("SOURCE_WRITE_FAILED", f"延迟发货失败：{_text((result or {}).get('msg')) or '原系统拒绝'}")
    _discard_staged([descriptor for _sort, descriptor in fields["images"]])
    after = _transfer_any_row(session, replace_id)
    if _text(after.get("Delay_Audit_Status")) == _text(row.get("Delay_Audit_Status")) and _text(after.get("Delay_Day")) == _text(row.get("Delay_Day")):
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "延迟发货已提交，但读回的延迟发货状态没有变化，请到原系统核对。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": replace_id}


def _yunda_salesmen(session: Any, keyword: str) -> list[dict[str, str]]:
    payload = _inms(session, "https://kyinms.yunda56.com/ky_inms/public/index.php/like/getRy.html?type=2",
                    data={"keyword": keyword, "page": 1, "rows": 20})
    rows = payload.get("rows") if isinstance(payload, dict) else None
    return [{"SITE_CODE": _text(row.get("org_id")), "SITE_NAME": _text(row.get("org_name"))}
            for row in (rows or []) if isinstance(row, dict) and _text(row.get("org_id"))][:20]


def _transfer_salesman_search(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    key = _text(payload.get("key"))
    if not re.fullmatch(r"[\w\u4e00-\u9fa5]{1,20}", key):
        raise ProcessingError("REPLY_RULE_REJECTED", "请输入业务员姓名或工号。")
    return {"ok": True, "sites": _yunda_salesmen(session, key)}


def _transfer_job(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    replace_id = _text(item.get("external_id"))
    job_code = _text(payload.get("job_code"))
    if not job_code:
        raise ProcessingError("REPLY_RULE_REJECTED", "请先选择业务员")
    row = _transfer_any_row(session, replace_id)
    if not any(person["SITE_CODE"] == job_code for person in _yunda_salesmen(session, job_code)):
        raise ProcessingError("REPLY_RULE_REJECTED", "本网点找不到这个业务员，请重新选择。")
    result = _inms(session, f"{TRANSFER_ROOT}/updateJobCode.html", data={"Replace_Id[]": [replace_id], "Job_Code": job_code})
    _transfer_ok(result, "转业务员")
    after = _transfer_any_row(session, replace_id)
    if job_code not in _text(after.get("Job_Code")) and _text(after.get("Job_Name")) == _text(row.get("Job_Name")):
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "转业务员已提交，但读回的业务员没有变化，请到原系统核对。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": replace_id}


def _transfer_detail(session: Any, replace_id: str) -> dict[str, Any]:
    result = _inms(session, f"{TRANSFER_ROOT}/detail.html", data={"Replace_Id": replace_id})
    if not isinstance(result, dict) or _text(result.get("status")) != "1" or not isinstance(result.get("data"), dict):
        raise ProcessingError("SOURCE_QUERY_FAILED", _text((result or {}).get("msg")) or "调拨件详情读取失败。")
    return result["data"]


def _transfer_reply(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    from shared.original_page_actions import ActionRuleError, validate_transfer_reply

    replace_id = _text(item.get("external_id"))
    row = _transfer_any_row(session, replace_id)
    detail = _transfer_detail(session, replace_id)
    try:
        fields = validate_transfer_reply(row, detail, payload)
    except ActionRuleError as exc:
        raise _rule(exc) from None
    before = len(detail.get("ReplyInfo") or [])
    result = _inms(session, f"{TRANSFER_ROOT}/reply.html", data={**fields, "Replace_Id": replace_id})
    _transfer_ok(result, "调拨件回复")
    if len(_transfer_detail(session, replace_id).get("ReplyInfo") or []) <= before:
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "回复已提交，但详情里的回复记录没有增加，请到原系统核对，不要重复回复。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": replace_id}


ARBITRATION_PAGE = "https://kyzc.yunda56.com:8090/kyzc/arbitrament/arbitramentSearch"


def _arbitration_messages(session: Any, decl_id: str) -> list[dict[str, Any]]:
    response = session.post(f"{ARBITRATION_PAGE}/getMessage", data={"declId": decl_id},
                            headers={"Referer": ARBITRATION_PAGE, "X-Requested-With": "XMLHttpRequest"}, timeout=20)
    try:
        result = response.json()
    except ValueError:
        raise ProcessingError("INVALID_RESPONSE", "韵达仲裁系统没有返回留言记录。") from None
    if not isinstance(result, dict) or str(result.get("code")) != "0":
        raise ProcessingError("SOURCE_QUERY_FAILED", _text((result or {}).get("msg")) or "韵达仲裁留言读取失败。")
    return [row for row in (result.get("messageList") or []) if isinstance(row, dict)]


def _arbitration_message(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    from agent.tms_runtime.monitoring_yunda import _open_arbitration_session
    from shared.original_page_actions import ActionRuleError, validate_arbitration_message

    decl_id = _text(item.get("external_id"))
    try:
        message = validate_arbitration_message(payload)
    except ActionRuleError as exc:
        raise _rule(exc) from None
    _open_arbitration_session(session)
    before = len(_arbitration_messages(session, decl_id))
    response = session.post(f"{ARBITRATION_PAGE}/saveMessage", data={"declId": decl_id, "message": message, "messageType": "message"},
                            headers={"Referer": ARBITRATION_PAGE, "X-Requested-With": "XMLHttpRequest"}, timeout=20)
    try:
        result = response.json()
    except ValueError:
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "留言已提交，但原系统没有返回结果，请到原系统核对。") from None
    if not isinstance(result, dict) or str(result.get("code")) != "0":
        raise ProcessingError("SOURCE_WRITE_FAILED", f"留言失败：{_text((result or {}).get('msg')) or '原系统拒绝'}")
    after = _arbitration_messages(session, decl_id)
    if len(after) <= before or not any(_text(row.get("message")) == message for row in after):
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "留言已提交，但留言记录里读不到这条留言，请到原系统核对。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": decl_id}


# ---------------------------------------------------------------------------------------------
# 韵达快运仲裁“继续申报”
# ---------------------------------------------------------------------------------------------

KYZC = "https://kyzc.yunda56.com:8090/kyzc"
ARBITRATION_FORM_FIELDS = (
    "abnormalNum", "addrAddress", "addrTel", "addressee", "appealCause", "baseUrl", "belongCate", "claimAmount", "closeWeight", "createDate",
    "daysDelay", "declCategory", "declId", "declType", "declareDept", "declareDeptCode", "declareId", "declareName", "declareTelephone",
    "deferredDays", "delayDays", "dutyDept", "dutyDeptCode", "exceptionEndTime", "exceptionStartTime", "exemptAssessmentDay",
    "exemptAssessmentEndTime", "firstOpenSignTime", "gdzcTransferTime", "goodName", "number", "objTyp", "orderTime", "packName",
    "postponedDaysTime", "problemDescribe", "sendAddress", "sendTel", "sender", "sign", "signState", "signingTime", "sjzcTransferTime",
    "stateContent", "supportAmount", "typeDescribe", "updatePerEmpId", "updatePerEmpName",
)


def _kyzc(session: Any, method: str, path: str, **kwargs: Any) -> Any:
    response = getattr(session, method)(KYZC + path, headers={"Referer": ARBITRATION_PAGE, "X-Requested-With": "XMLHttpRequest"},
                                        timeout=30, **kwargs)
    try:
        return response.json()
    except ValueError:
        raise ProcessingError("INVALID_RESPONSE", "韵达仲裁系统没有返回有效数据。") from None


def _kyzc_data(result: Any, label: str) -> Any:
    if not isinstance(result, dict) or str(result.get("code")) != "0":
        raise ProcessingError("SOURCE_QUERY_FAILED", f"{label}读取失败：{_text((result or {}).get('msg')) or '原系统拒绝'}")
    return result.get("data")


def _arbitration_detail(session: Any, decl_id: str) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    detail = _kyzc_data(_kyzc(session, "post", "/arbitrament/loadDetail/loadDeclareDetail", data={"declId": decl_id}), "仲裁申报")
    pictures = _kyzc_data(_kyzc(session, "post", "/arbitrament/loadDetail/loadPictureDetail", data={"declId": decl_id}), "仲裁图片")
    if not isinstance(detail, dict):
        raise ProcessingError("PROBLEM_NOT_FOUND", "韵达仲裁系统读不到这条仲裁，请刷新后重试。")
    groups = {key: [row for row in (pictures or {}).get(key) or [] if isinstance(row, dict)]
              for key in ("marina", "prove", "state", "proof", "appeal", "video", "audio")} if isinstance(pictures, dict) else {}
    return detail, groups


def _arbitration_modules(session: Any, category: str) -> dict[str, Any]:
    from urllib.parse import quote

    result = _kyzc(session, "get", f"/basic/complainType/edit/{quote(category, safe='')}")
    data = result.get("data") if isinstance(result, dict) else None
    return data if isinstance(data, dict) else (result if isinstance(result, dict) else {})


def _arbitration_lookup(operation: str) -> Handler:
    def handler(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        from agent.tms_runtime.monitoring_yunda import _open_arbitration_session

        _open_arbitration_session(session)
        get = lambda key: _text(payload.get(key))  # noqa: E731
        if operation == "detail":
            detail, groups = _arbitration_detail(session, _text(item.get("external_id")))
            files = {key: [{"fileId": _text(row.get("fileId")), "fileName": _text(row.get("fileName")),
                            "isCentreUpload": _text(row.get("isCentreUpload"))} for row in rows] for key, rows in groups.items()}
            depts = _kyzc(session, "get", "/arbitrament/arbitramentDeclare/getEncode", params={"waybillCode": _text(detail.get("waybillCode"))})
            waybill = depts.get("waybill") if isinstance(depts, dict) else None
            return {"ok": True, "values": {key: _text(detail.get(key)) for key in ARBITRATION_FORM_FIELDS + ("declTypeName", "declCategoryName", "waybillCode")},
                    "files": files, "waybill_depts": [_text(d.get("bm")) for d in (waybill or {}).get("deptIds") or [] if isinstance(d, dict)]}
        if operation in ("types", "categories"):
            data = {"declareType": "所属类型", "belong_cate": "2"} if operation == "types" else {
                "declareType": "所属类别", "sup_complain_id": get("declType"), "belong_cate": "2"}
            result = _kyzc(session, "post", "/common/select/declareType", data=data)
            rows = (result or {}).get("list") if isinstance(result, dict) else None
            return {"ok": True, "options": [{"value": _text(r.get("complainId")), "label": _text(r.get("complainName"))}
                                            for r in rows or [] if isinstance(r, dict) and _text(r.get("complainId"))]}
        if operation == "modules":
            data = _arbitration_modules(session, get("declCategory"))
            return {"ok": True, "modules": {key: _text(data.get(key)) for key in ("isBillsUpload", "isProofPicture", "isClaimLetterPicture",
                                                                                   "isStatement", "remark")}}
        key = get("key")
        if not re.fullmatch(r"[\w\u4e00-\u9fa5()（）\-]{1,30}", key):
            raise ProcessingError("REPLY_RULE_REJECTED", "请输入网点名称或编码。")
        params = {"limit": 20, "offset": 0, ("orgcode" if re.fullmatch(r"[0-9]*", key) else "orgname"): key}
        result = _kyzc(session, "get", "/common/dropList/autocompleteCompany", params=params)
        rows = result.get("rows") if isinstance(result, dict) else result
        return {"ok": True, "sites": [{"SITE_CODE": _text(r.get("bm")), "SITE_NAME": _text(r.get("mc"))}
                                      for r in rows or [] if isinstance(r, dict) and _text(r.get("bm"))][:20]}
    return handler


def _arbitration_redeclare(session: Any, item: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    from agent.tms_runtime.monitoring_yunda import _arbitration_state, _open_arbitration_session
    from shared.original_page_actions import (
        ARBITRATION_EDIT_FIELDS, ARBITRATION_GIS_CATEGORY, ARBITRATION_PICTURE_GROUPS, ActionRuleError, AttachmentError, arbitration_hidden_ids,
        arbitration_redeclare_block, arbitration_visible_groups, attachments, validate_arbitration_redeclare,
    )

    decl_id = _text(item.get("external_id"))
    _open_arbitration_session(session)
    detail, groups = _arbitration_detail(session, decl_id)
    blocked = arbitration_redeclare_block(detail, _arbitration_state(detail))
    if blocked:
        raise _rule(ActionRuleError(blocked))
    values = {key: _text(payload.get(key)) for key in ARBITRATION_EDIT_FIELDS}
    changed_category = values["declCategory"] != _text(detail.get("declCategory"))
    modules = _arbitration_modules(session, values["declCategory"]) if changed_category and values["declCategory"] else None
    visible = arbitration_visible_groups(groups, modules)
    removed = {fid for fid in _text(payload.get("remove_files")).split(",") if re.fullmatch(r"old[0-9A-Za-z_-]+", fid)}
    try:
        new_files = {key: attachments(payload.get(f"files_{key}"), "yunda", "arbitration_image") for key, *_rest in ARBITRATION_PICTURE_GROUPS}
        new_videos = attachments(payload.get("files_video"), "yunda", "arbitration_video")
        new_audios = attachments(payload.get("files_audio"), "yunda", "arbitration_audio")
        validate_arbitration_redeclare(detail, values, groups, removed, new_files, visible, groups.get("video") or [], new_videos,
                                       groups.get("audio") or [], new_audios)
    except (ActionRuleError, AttachmentError) as exc:
        raise _rule(exc) from None
    form: list[tuple[str, Any]] = [(key, _text(detail.get(key))) for key in ARBITRATION_FORM_FIELDS if key not in values]
    form += list(values.items())
    if modules is not None:
        form = [(key, value) for key, value in form if key != "typeDescribe"] + [("typeDescribe", _text(modules.get("remark")))]
    if changed_category and values["declCategory"] == ARBITRATION_GIS_CATEGORY and _text(payload.get("isGis") or "T") == "T":
        gis = _kyzc(session, "get", "/arbitrament/arbitramentDeclare/getZydzJudgeMsg", params={"waybillCode": _text(detail.get("waybillCode"))})
        if not isinstance(gis, dict) or str(gis.get("code")) != "0":
            raise ProcessingError("SOURCE_QUERY_FAILED", "接口响应异常，请稍后重试！")
        if _text(gis.get("IsGISProblem")) == "1":
            form += [("isAddressParseProblem", "T"), ("remark", _text(gis.get("PromptMsg")))]
        elif _text(payload.get("gis_confirmed")) != "1":
            raise ProcessingError("GIS_CONFIRM_REQUIRED", "非地址解析问题，是否仍然申报？")
        else:
            form += [("isAddressParseProblem", "F"), ("remark", _text(gis.get("PromptMsg")) + " 是否gis解析问题：否")]
    for fid in sorted(removed) + arbitration_hidden_ids(groups, visible):
        form.append(("marinaUpdate", fid))
    files = [(field, _staged(descriptor)) for key, _label, _flag, _limit, field in ARBITRATION_PICTURE_GROUPS for descriptor in new_files[key]]
    files += [("videoMult", _staged(descriptor)) for descriptor in new_videos] + [("audioMult", _staged(descriptor)) for descriptor in new_audios]
    # 原页以 FormData（multipart）提交：表单字段与新文件都作为分段，没有新文件时也一样。
    parts = [(key, (None, str(value))) for key, value in form] + [(field, (name, data)) for field, (name, data) in files]
    response = session.post(f"{KYZC}/arbitrament/arbitramentSearch/save", files=parts,
                            headers={"Referer": ARBITRATION_PAGE, "X-Requested-With": "XMLHttpRequest"}, timeout=60)
    try:
        result = response.json()
    except ValueError:
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "继续申报已提交，但原系统没有返回结果，请到原系统核对。") from None
    if not isinstance(result, dict) or str(result.get("code")) != "0":
        raise ProcessingError("SOURCE_WRITE_FAILED", f"继续申报失败：{_text((result or {}).get('msg')) or '原系统拒绝'}")
    _discard_staged([d for items in new_files.values() for d in items] + new_videos + new_audios)
    after, _ = _arbitration_detail(session, decl_id)
    if any(_text(after.get(key)) != values[key] for key in ("problemDescribe", "claimAmount", "declCategory")):
        raise ProcessingError("WRITE_OUTCOME_UNKNOWN", "继续申报已提交，但读回的申报内容不一致，请到原系统核对。")
    return {"ok": True, "verified": True, "result": base._safe_json(result), "external_id": decl_id}


# (platform, kind, operation) -> handler(session, item, payload)
Handler = Callable[[Any, dict[str, Any], dict[str, Any]], dict[str, Any]]
PROCESS: dict[tuple[str, str, str], Handler] = {
    ("ronghui", "problem", "mark_seen"): _problem_mark_seen,
    ("ronghui", "problem", "forward"): _problem_forward,
    **{("ronghui", "work_order", operation): (lambda op: lambda s, i, p: _work_order_process(s, op, i, p))(operation)
       for operation in ("respond", "finish", "urge", "appeal")},
    ("ronghui", "complaint_against", "reply"): _complaint_against_reply,
    ("ronghui", "complaint_against", "appeal"): _complaint_against_appeal,
    ("ronghui", "appeal", "create"): _appeal_create,
    ("ronghui", "complaint_filed", "create"): _complaint_save("create"),
    ("ronghui", "complaint_filed", "update"): _complaint_save("update"),
    ("ronghui", "complaint_filed", "cancel"): _complaint_filed_cancel,
    ("ronghui", "complaint_filed", "appeal"): _complaint_filed_appeal,
    ("ronghui", "complaint_filed", "claim"): _complaint_filed_claim,
    ("ronghui", "appeal", "delete"): _appeal_delete,
    ("ronghui", "pickup", "revoke"): _pickup_revoke,
    ("ronghui", "order", "accept"): _order_accept,
    **{("yunda", "cssp", operation): (lambda op: lambda s, i, p: _cssp_process(s, op, i, p))(operation)
       for operation in ("prompt_resp", "first_reply", "reply_handling", "claim", "statement", "extend", "turn_site")},
    ("yunda", "cssp_cui", "reply"): _cui_reply,
    ("yunda", "cssp", "appoint"): _cssp_appoint,
    ("yunda", "cssp", "receive"): _cssp_receive("receive"),
    ("yunda", "cssp", "urgent_receive"): _cssp_receive("urgent_receive"),
    ("yunda", "cssp", "receive_all"): _cssp_receive_all,
    ("yunda", "transfer", "accept"): _transfer_accept,
    ("yunda", "transfer", "transfer"): _transfer_transfer,
    ("yunda", "transfer", "abnormal"): _transfer_abnormal,
    ("yunda", "transfer", "delay"): _transfer_delay,
    ("yunda", "transfer", "job"): _transfer_job,
    ("yunda", "transfer", "reply"): _transfer_reply,
    ("yunda", "arbitration", "message"): _arbitration_message,
    ("yunda", "arbitration", "redeclare"): _arbitration_redeclare,
}
LOOKUP: dict[tuple[str, str, str], Handler] = {
    ("ronghui", "problem", "contact"): _problem_contact,
    ("ronghui", "site", "search"): _site_search,
    ("ronghui", "appeal_form", "process_types"): _appeal_form_lookup("process_types"),
    **{("ronghui", "complaint_form", operation): _complaint_form_lookup(operation)
       for operation in ("bill", "process_types", "categories", "types", "type_info", "subjects", "existing", "czc_site", "collars",
                         "side_sites", "sites", "depts", "employees")},
    ("ronghui", "appeal_form", "appeal_types"): _appeal_form_lookup("appeal_types"),
    ("yunda", "site", "search"): _yunda_site_search,
    ("yunda", "problem", "reply_often"): _yunda_reply_often,
    ("yunda", "cssp", "people"): _cssp_people_search,
    ("yunda", "transfer", "salesman"): _transfer_salesman_search,
    **{("yunda", "arbitration_form", operation): _arbitration_lookup(operation)
       for operation in ("detail", "types", "categories", "modules", "duty_depts")},
    ("yunda", "cssp", "receive_count"): _cssp_waiting_lookup("receive"),
    ("yunda", "cssp", "urgent_receive_count"): _cssp_waiting_lookup("urgent_receive"),
}


def run(platform: str, action: str, session: Any, params: dict[str, Any], *, before_send=None) -> dict[str, Any]:
    payload = params.get("payload") if isinstance(params.get("payload"), dict) else {}
    item = params.get("item") if isinstance(params.get("item"), dict) else {}
    key = (platform, _text(params.get("kind")), _text(params.get("operation")))
    handler = (PROCESS if action == "process" else LOOKUP).get(key)
    if handler is None:
        raise ProcessingError("UNSUPPORTED_ACTION", f"不支持的处理动作：{'/'.join(key)}")
    if before_send is None:
        result = handler(session, item, payload)
    elif action != "process" or payload.get("automatic") is not True:
        raise ProcessingError("REPLY_RULE_REJECTED", "不支持此自动操作。")
    elif key in {("ronghui", "order", "accept"), ("yunda", "transfer", "accept")}:
        result = handler(session, item, payload, before_send=before_send)
    elif key == ("ronghui", "work_order", "respond"):
        result = _work_order_process(session, key[2], item, payload, before_save=lambda row, *_: before_send(row))
    elif key == ("yunda", "cssp", "prompt_resp") and payload.get("contact") == "complainant":
        result = _cssp_process(session, key[2], item, payload, before_send=before_send)
    else:
        raise ProcessingError("REPLY_RULE_REJECTED", "不支持此自动操作。")
    json.dumps(result, ensure_ascii=False)  # results must stay plain JSON
    return result


__all__ = ["LOOKUP", "PROCESS", "ProcessingError", "run"]
