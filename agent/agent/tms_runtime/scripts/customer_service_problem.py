"""Unified customer-service problem item adapter for Ronghui and Yunda."""

from __future__ import annotations

import base64
import datetime as dt
import json
import mimetypes
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urljoin, urlparse

from shared import read_performance as metrics
from shared.customer_problem_policy import ronghui_problem_role_matches
from shared.original_page_attachments import (
    AttachmentError, attachments as checked_attachments, check_upload, problem_image_path,
    problem_image_type, ronghui_descriptor, ronghui_problem_picture,
)
from agent.tms_runtime.account_contracts import PRICE_SESSION_PROFILE
from agent.tms_runtime.yunda_report_catalog import ISSUE_DEFAULTS
from agent.tms_runtime.scripts.receipts_sync import _resolve_login_site_code_from_user_info
from agent.tms_runtime.scripts.ronghui_problem_upload import verify_registered_problem_item

try:
    from agent.tms_runtime.errors import TMSAuthStateError
except Exception:  # pragma: no cover - keeps direct script tests lightweight.
    class TMSAuthStateError(RuntimeError):
        def __init__(self, code: str, message: str):
            super().__init__(message)
            self.code = str(code or "AUTH_REQUIRED").strip() or "AUTH_REQUIRED"


RONGHUI_ORIGIN = "https://tms.ronghuiwl.com"
RONGHUI_MENU_URL = f"{RONGHUI_ORIGIN}/menuTreeExtend/loadMenu"
RONGHUI_INDEX_URL = f"{RONGHUI_ORIGIN}/module/index?mv=index"
RONGHUI_FIND_ALL_URL = f"{RONGHUI_ORIGIN}/dataQuery/findAllByCallId"
RONGHUI_SAVE_TABLES_URL = f"{RONGHUI_ORIGIN}/dataOperation/saveTables"
RONGHUI_UPLOAD_URL = f"{RONGHUI_ORIGIN}/file/upload?sysFileUploadId=ALL"
RONGHUI_PROBLEM_PIC_SCAN_CALL_ID = "FIND_PIC_SCAN_BY_BILL_CODE"
RONGHUI_QUERY_TIMEOUT_SECONDS = 120

YUNDA_ORIGIN = "https://kyproblem.yunda56.com"
YUNDA_PUBLIC_ROOT = f"{YUNDA_ORIGIN}/ky_problem/public/index.php"
YUNDA_QUERY_LIST_URL = f"{YUNDA_PUBLIC_ROOT}/query/list.html"
YUNDA_QUERY_DETAIL_URL = f"{YUNDA_PUBLIC_ROOT}/query/listDetail.html"
YUNDA_QUERY_READ_URL = f"{YUNDA_PUBLIC_ROOT}/query/Read.html"
YUNDA_QUERY_REPLY_URL = f"{YUNDA_PUBLIC_ROOT}/query/replyInfo.html"
YUNDA_ISSUE_LIST_URL = f"{YUNDA_PUBLIC_ROOT}/issue/list.html"
YUNDA_ISSUE_SAVE_URL = f"{YUNDA_PUBLIC_ROOT}/issue/save.html"
YUNDA_UPLOAD_URL = f"{YUNDA_PUBLIC_ROOT}/issue/uploadImg.html"
SHANGHAI_TZ = dt.timezone(dt.timedelta(hours=8), name="Asia/Shanghai")
YUNDA_ISSUE_DEFAULT_LOOKBACK_DAYS = 2

SUPPORTED_PLATFORMS = {"ronghui", "yunda"}
SUPPORTED_ACTIONS = {"query", "detail", "mark_read", "reply", "publish", "upload_attachment", "fetch_attachment",
                     "process", "lookup"}
RONGHUI_QUERY_MENU_BY_DIRECTION = {
    "registered": "登记问题件查询",
    "sent": "登记问题件查询",
    "receive": "收到问题件查询",
    "received": "收到问题件查询",
    "inbox": "收到问题件查询",
}
RONGHUI_PUBLISH_MENU_TEXT = "问题件录入"

RONGHUI_QUERY_DIRECTIONS = {
    "登记问题件查询": "registered",
    "收到问题件查询": "received",
}
YUNDA_PUBLISHED_DIRECTIONS = {"issue", "publish", "published", "sent"}

SENSITIVE_RESULT_KEYS = {
    "password",
    "cookie",
    "cookies",
    "token",
    "authorization",
    "authenticationkey",
    "authentication_key",
    "pageid",
    "page_id",
    "sso_uid",
    "kyflag",
    "q",
}


class CustomerServiceProblemError(RuntimeError):
    def __init__(self, code: str, message: str, *, status: str = "failed"):
        super().__init__(message)
        self.code = str(code or "CUSTOMER_SERVICE_PROBLEM_ERROR").strip() or "CUSTOMER_SERVICE_PROBLEM_ERROR"
        self.status = str(status or "failed").strip() or "failed"


def get_session_broker(profile_name: str):
    from agent.tms_runtime.session_broker import get_session_broker as build_broker

    return build_broker(profile_name)


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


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


_UNREPLIED_STATUS_RE = re.compile(r"(未回复|未回|待回复|暂无回复|无回复)")
_EMPTY_REPLY_TEXTS = {"0", "-", "无", "暂无", "暂无回复", "无回复"}


def _has_problem_reply(row: dict[str, Any], reply_text: str) -> bool:
    count_text = _first_text(row, "reply_count", "REPLY_COUNT")
    if count_text:
        try:
            if float(count_text) > 0:
                return True
        except ValueError:
            pass
    text = _clean_text(reply_text)
    if not text or text in _EMPTY_REPLY_TEXTS or _UNREPLIED_STATUS_RE.search(text):
        return False
    return True


def _display_problem_status(status: str, row: dict[str, Any], reply_text: str) -> str:
    text = _clean_text(status)
    if _has_problem_reply(row, reply_text) and (not text or _UNREPLIED_STATUS_RE.search(text)):
        return "已回复"
    return text


def _coerce_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(float(value))
    except (TypeError, ValueError):
        parsed = default
    return min(max(parsed, minimum), maximum)


def _bool_param(value: Any, *, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on", "y"}:
        return True
    if text in {"0", "false", "no", "off", "n", ""}:
        return False
    return bool(value)


def _safe_json(value: Any) -> Any:
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if str(key).strip().lower() in SENSITIVE_RESULT_KEYS:
                continue
            result[str(key)] = _safe_json(item)
        return result
    if isinstance(value, list):
        return [_safe_json(item) for item in value]
    return value


def _error_result(code: str, message: str, *, status: str = "failed", platform: str = "", action: str = "") -> dict[str, Any]:
    return {
        "ok": False,
        "status": status,
        "error_code": _clean_text(code) or "CUSTOMER_SERVICE_PROBLEM_ERROR",
        "message": _clean_text(message) or "客服问题件处理失败。",
        "platform": platform,
        "action": action,
    }


def _row_list(payload: Any) -> list | None:
    """Preserve the difference between an empty source list and an unknown envelope."""
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return None
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    for candidate in (
        payload.get("rows"),
        payload.get("data"),
        payload.get("list"),
        payload.get("records"),
        data.get("rows"),
        data.get("list"),
        data.get("records"),
        data.get("items"),
    ):
        if isinstance(candidate, list):
            return candidate
    return None


def _extract_rows(payload: Any) -> list[dict[str, Any]]:
    return [row for row in (_row_list(payload) or []) if isinstance(row, dict)]


def _extract_declared_total(payload: Any) -> int | None:
    if isinstance(payload, dict):
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        for value in (payload.get("total"), data.get("total"), payload.get("count"), data.get("count")):
            if value in (None, ""):
                continue
            try:
                parsed = int(str(value).strip())
            except (TypeError, ValueError):
                continue
            if parsed < 0:
                continue
            return parsed
    return None


def _extract_total(payload: Any, rows: list[dict[str, Any]]) -> int:
    declared = _extract_declared_total(payload)
    return declared if declared is not None else len(rows)


def _js_unescape(value: str) -> str:
    if not value:
        return ""

    def replace_unicode(match: re.Match[str]) -> str:
        return chr(int(match.group(1), 16))

    text = re.sub(r"%u([0-9A-Fa-f]{4})", replace_unicode, str(value))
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
        decoded = _js_unescape(raw)
        payload = json.loads(decoded)
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _session_profile(platform: str, params: dict[str, Any]) -> str:
    profile = _clean_text(params.get("session_profile"))
    if profile:
        return profile
    return "yunda" if platform == "yunda" else PRICE_SESSION_PROFILE


def _build_session(platform: str, params: dict[str, Any]) -> Any:
    broker = get_session_broker(_session_profile(platform, params))
    # The selected Ronghui/Yunda target response is authoritative for this
    # read.  Do not run the unrelated provider-wide validation matrix first.
    return broker.build_requests_session(validate=False)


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


def _normalize_direction(value: Any, *, platform: str) -> str:
    text = _clean_text(value).lower()
    if not text:
        return "received" if platform == "ronghui" else "query"
    to_me_direction = "received" if platform == "ronghui" else "query"
    my_published_direction = "registered" if platform == "ronghui" else "published"
    aliases = {
        "published_to_me": to_me_direction,
        "published-to-me": to_me_direction,
        "to_me": to_me_direction,
        "to-me": to_me_direction,
        "发布给我的": to_me_direction,
        "my_published": my_published_direction,
        "my-published": my_published_direction,
        "published_by_me": my_published_direction,
        "published-by-me": my_published_direction,
        "我发布的": my_published_direction,
        "receive": "received",
        "received": "received",
        "inbox": "received",
        "收到": "received",
        "registered": "registered",
        "sent": "registered" if platform == "ronghui" else "sent",
        "登记": "registered",
        "query": "query",
        "published": "published",
        "publish": "published",
        "issue": "published",
    }
    return aliases.get(text, text)


def normalize_problem_rows(platform, rows, *, account_id, account_label, source_direction):
    # Compatibility readers reuse the source implementation. Signed collectors
    # receive raw business fields and run their installed generation's parser.
    from shared.ronghui_customer_problem_fields import (
        CustomerServiceProblemError as ParseError,
        normalize_problem_rows as normalize,
    )
    try:
        return normalize(_normalize_platform(platform), [_safe_json(row) for row in rows],
            account_id=account_id, account_label=account_label, source_direction=source_direction)
    except ParseError as exc:
        raise CustomerServiceProblemError(exc.code, str(exc)) from exc


def _safe_business_item(params: dict[str, Any]) -> dict[str, Any]:
    item = params.get("item")
    return item if isinstance(item, dict) else {}


def _safe_payload(params: dict[str, Any]) -> dict[str, Any]:
    payload = params.get("payload")
    return payload if isinstance(payload, dict) else {}


def build_ronghui_save_tables_envelope(operation_key: str, row: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = row if isinstance(row, list) else [row]
    return [
        {
            "beforeAction": None,
            "operationKey": _clean_text(operation_key),
            "afterAction": None,
            "idFields": [],
            "data": rows,
        }
    ]


def _extract_between(text: str, start_token: str, end_token: str) -> str:
    start = text.find(start_token)
    if start == -1:
        return ""
    start += len(start_token)
    end = text.find(end_token, start)
    if end == -1:
        return ""
    return text[start:end]


def _walk_menu(nodes: list[dict[str, Any]], path: str = ""):
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        text = _clean_text(node.get("text") or node.get("name") or node.get("title"))
        new_path = f"{path}/{text}" if path and text else text or path
        yield node, new_path
        children = node.get("children") or node.get("items") or []
        if isinstance(children, list):
            yield from _walk_menu(children, new_path)


def _menu_nodes(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, str):
        text = payload.strip()
        if not text:
            return []
        try:
            return _menu_nodes(json.loads(text))
        except Exception:
            return []
    if not isinstance(payload, dict):
        return []
    raw_result = payload.get("result")
    if isinstance(raw_result, (list, str)):
        return _menu_nodes(raw_result)
    result = raw_result if isinstance(raw_result, dict) else {}
    candidates = (
        result.get("data"),
        payload.get("data"),
        payload.get("rows"),
        result.get("children"),
        payload.get("children"),
        result.get("items"),
        payload.get("items"),
        result.get("menus"),
        payload.get("menus"),
    )
    for data in candidates:
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        if isinstance(data, str):
            nested = _menu_nodes(data)
            if nested:
                return nested
        if isinstance(data, dict):
            nested = _menu_nodes(data)
            if nested:
                return nested
    if any(key in payload for key in ("text", "name", "title")):
        return [payload]
    return []


def _response_json(response: Any, *, label: str) -> Any:
    if hasattr(response, "raise_for_status"):
        response.raise_for_status()
    try:
        return response.json()
    except Exception as exc:
        body = _clean_text(getattr(response, "text", ""))
        raise CustomerServiceProblemError("INVALID_RESPONSE", f"{label} 接口返回非 JSON：{body[:120]}") from exc


def _ronghui_menu_headers() -> dict[str, str]:
    return {
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Origin": RONGHUI_ORIGIN,
        "Referer": RONGHUI_INDEX_URL,
        "X-Requested-With": "XMLHttpRequest",
    }


_menu_read = ContextVar("ronghui_menu_read", default=None)


@contextmanager
def menu_read_scope(session: Any):
    """Reuse a menu only inside a single account's read-only request."""
    token = _menu_read.set((session, {}))
    try:
        yield
    finally:
        _menu_read.reset(token)


def _resolve_ronghui_page_context(session: Any, menu_text: str) -> dict[str, str]:
    scope = _menu_read.get()
    cache = scope[1] if scope and scope[0] is session else {}
    if menu_text not in cache:
        cache[menu_text] = _load_ronghui_page_context(session, menu_text, cache)
    return cache[menu_text]


def _load_ronghui_menu(session: Any) -> list[dict[str, Any]]:
    if hasattr(session, "request"):
        response = metrics.measured_read(session.request, "POST", RONGHUI_MENU_URL, headers=_ronghui_menu_headers(), timeout=20)
    else:
        response = metrics.measured_read(session.post, RONGHUI_MENU_URL, headers=_ronghui_menu_headers(), timeout=20)
    return _menu_nodes(_response_json(response, label="融辉菜单"))


def _load_ronghui_page_context(session: Any, menu_text: str, cache: dict) -> dict[str, str]:
    if None not in cache:
        nodes = _load_ronghui_menu(session)
        if nodes:
            cache[None] = nodes
    candidates: list[tuple[str, str]] = []
    for node, path in _walk_menu(cache.get(None, [])):
        text = _clean_text(node.get("text") or node.get("name") or node.get("title"))
        url = _clean_text(node.get("url") or node.get("href"))
        if not url or "/widget/home" not in url:
            continue
        if text == menu_text or path.endswith(f"/{menu_text}"):
            candidates.append((url, path))
    unique_urls = []
    for url, path in candidates:
        full_url = urljoin(RONGHUI_ORIGIN, url)
        if full_url not in unique_urls:
            unique_urls.append(full_url)
    if not unique_urls:
        raise CustomerServiceProblemError("PAGE_CONTEXT_NOT_FOUND", f"融辉菜单未找到：{menu_text}")
    if len(unique_urls) > 1:
        raise CustomerServiceProblemError("AMBIGUOUS_PAGE_CONTEXT", f"融辉菜单匹配到多个 {menu_text} 页面，停止猜测。")

    page_url = unique_urls[0]
    page_response = metrics.measured_read(session.get, page_url, timeout=20)
    if hasattr(page_response, "raise_for_status"):
        page_response.raise_for_status()
    html = str(getattr(page_response, "text", "") or "")
    query = parse_qs(urlparse(page_url).query, keep_blank_values=True)
    authentication_key = _clean_text((query.get("authenticationKey") or [""])[0])
    page_id = _clean_text((query.get("pageId") or [""])[0])
    authentication_key = authentication_key or _extract_between(html, 'authenticationKey:"', '"')
    page_id = page_id or _extract_between(html, 'pageId:"', '"')
    if not authentication_key or not page_id:
        raise CustomerServiceProblemError("PAGE_CONTEXT_INCOMPLETE", f"融辉 {menu_text} 页面缺少 authenticationKey/pageId。")
    return {
        "menu_text": menu_text,
        "url": page_url,
        "html": html,
        "authentication_key": authentication_key,
        "page_id": page_id,
    }


def _ronghui_headers(page_context: dict[str, str], *, content_type: str | None = None) -> dict[str, str]:
    headers = {
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Origin": RONGHUI_ORIGIN,
        "Referer": page_context.get("url") or f"{RONGHUI_ORIGIN}/widget/home",
        "X-Requested-With": "XMLHttpRequest",
        "authenticationKey": _clean_text(page_context.get("authentication_key")),
        "pageId": _clean_text(page_context.get("page_id")),
    }
    if content_type:
        headers["Content-Type"] = content_type
    return headers


RONGHUI_PROBLEM_GRID_FIELDS = (
    "GUID",
    "BILL_CODE",
    "PROBLEM_CAUSE",
    "REVERSION",
    "REGISTER_DATE",
    "REGISTER_SAVE_DATE",
    "BL_CHECKOK",
)


def _ronghui_grid_candidate_score(html: str, start: int, end: int) -> int:
    tag_start = html.rfind("<", 0, start)
    tag_end = html.find(">", end)
    local = html[tag_start : tag_end + 1] if tag_start >= 0 and tag_end >= end else html[start:end]
    window = html[max(0, start - 900) : min(len(html), end + 900)]
    local_lower = local.lower()
    score = 0
    if re.search(r"\bid\s*=\s*(['\"])datagrid\1", local, re.I):
        score += 100
    if re.search(r"\bname\s*=\s*(['\"])datagrid\1", local, re.I):
        score += 80
    if re.search(r"mini\.get\(\s*(['\"])datagrid\1\s*\)", local):
        score += 80
    if "mini-datagrid" in local_lower or "type=\"datagrid\"" in local_lower or "type='datagrid'" in local_lower:
        score += 15
    score += sum(8 for field in RONGHUI_PROBLEM_GRID_FIELDS if field in window)
    return score


def _select_ronghui_grid_url(page_context: dict[str, str]) -> str:
    html = str(page_context.get("html") or "")
    candidates: list[tuple[str, int]] = []
    for match in re.finditer(r"(?P<quote>['\"])(?P<url>(?:https?://tms\.ronghuiwl\.com)?/dataQuery/findPageByCallId\?id=[^'\"]+)(?P=quote)", html):
        candidates.append((urljoin(RONGHUI_ORIGIN, match.group("url")), _ronghui_grid_candidate_score(html, match.start(), match.end())))
    for match in re.finditer(r"(?:url|data-url)\s*[:=]\s*(?P<quote>['\"])(?P<url>[^'\"]*findPageByCallId\?id=[^'\"]+)(?P=quote)", html):
        candidates.append((urljoin(RONGHUI_ORIGIN, match.group("url")), _ronghui_grid_candidate_score(html, match.start(), match.end())))
    by_url: dict[str, int] = {}
    for item, score in candidates:
        item = item.replace("\\/", "/")
        by_url[item] = max(by_url.get(item, 0), score)
    if not by_url:
        raise CustomerServiceProblemError("GRID_URL_NOT_FOUND", f"融辉 {page_context.get('menu_text')} 页面未解析到 grid 查询 URL。")
    if len(by_url) == 1:
        return next(iter(by_url))

    scored = sorted(by_url.items(), key=lambda item: item[1], reverse=True)
    top_url, top_score = scored[0]
    runner_up = scored[1][1]
    if top_score > 0 and top_score > runner_up:
        return top_url
    raise CustomerServiceProblemError(
        "AMBIGUOUS_GRID_URL",
        f"融辉 {page_context.get('menu_text')} 页面出现多个 grid URL，未找到唯一主问题件 datagrid。",
    )


def _date_range(filters: dict[str, Any]) -> tuple[str, str, str]:
    today = dt.datetime.now(SHANGHAI_TZ).date()
    start = _clean_text(filters.get("date_from") or filters.get("start_date") or today.strftime("%Y/%m/%d")).replace("-", "/")
    end = _clean_text(filters.get("date_to") or filters.get("end_date") or today.strftime("%Y/%m/%d")).replace("-", "/")
    start_time = _clean_text(filters.get("start_time") or "00:00:00")
    end_time = _clean_text(filters.get("end_time") or "23:59:59")
    start_text = f"{start} {start_time}"
    end_text = f"{end} {end_time}"
    range_value = json.dumps({"start": start_text, "end": end_text}, ensure_ascii=False, separators=(",", ":"))
    return start_text, end_text, range_value


def _resolve_ronghui_login_site_code(session: Any, filters: dict[str, Any]) -> str:
    explicit = _clean_text(
        filters.get("LOGIN_SITE_CODE")
        or filters.get("login_site_code")
        or filters.get("loginSiteCode")
        or filters.get("site_code")
    )
    if explicit:
        return explicit
    user_info = _read_user_info_cookie(session)
    return _resolve_login_site_code_from_user_info(user_info)


def build_ronghui_query_payload(filters: dict[str, Any], *, direction: str, login_site_code: str = "") -> dict[str, Any]:
    filters = filters if isinstance(filters, dict) else {}
    _start, _end, range_text = _date_range(filters)
    page_size = _coerce_int(filters.get("page_size") or filters.get("rows"), default=50, minimum=1, maximum=200)
    raw_page_index = filters.get("pageIndex")
    if raw_page_index not in (None, ""):
        page_index = _coerce_int(raw_page_index, default=0, minimum=0, maximum=9999)
    else:
        page_number = _coerce_int(filters.get("page"), default=1, minimum=1, maximum=10000)
        page_index = max(page_number - 1, 0)
    send_site_code = _clean_text(filters.get("SEND_SITE_CODE") or filters.get("send_site_code"))
    if not send_site_code and direction != "registered":
        send_site_code = _clean_text(login_site_code)
    common = {
        "searchBillType": _clean_text(filters.get("searchBillType") or "BILL_CODE"),
        "searchOrderInput": _clean_text(filters.get("q") or filters.get("waybill_no") or filters.get("BILL_CODE")),
        "searchDateType": _clean_text(filters.get("searchDateType") or "REGISTER_DATE"),
        "SEARCH_DATE_RANGE": range_text,
        "REGISTER_DATE": range_text,
        "BL_RETURN": _clean_text(filters.get("BL_RETURN")),
        "SEND_SITE_CODE": send_site_code,
        "SEND_SITE": _clean_text(filters.get("SEND_SITE") or filters.get("send_site")),
        "LOGIN_SITE_CODE": _clean_text(
            filters.get("LOGIN_SITE_CODE")
            or filters.get("login_site_code")
            or filters.get("loginSiteCode")
            or login_site_code
        ),
        "pageIndex": page_index,
        "pageSize": page_size,
        "sortField": _clean_text(filters.get("sortField")),
        "sortOrder": _clean_text(filters.get("sortOrder")),
        "totalColumns": _clean_text(filters.get("totalColumns") or "[]"),
    }
    if common["searchOrderInput"] and common["searchBillType"] == "BILL_CODE":
        # searchOrderInput is the MiniUI text box. The actual list predicate is BILL_CODE.
        common["BILL_CODE"] = common["searchOrderInput"]
    if direction == "registered":
        common.update(
            {
                "BL_REPLY": _clean_text(filters.get("BL_REPLY") or filters.get("is_replied")),
                "REGISTER_SITE_CODE": _clean_text(filters.get("REGISTER_SITE_CODE") or filters.get("register_site_code")),
                "REGISTER_SITE": _clean_text(filters.get("REGISTER_SITE") or filters.get("register_site")),
                "REGISTER_MAN_CODE": _clean_text(filters.get("REGISTER_MAN_CODE") or filters.get("register_man_code")),
            }
        )
    else:
        common.update(
            {
                "IS_REPLY": _clean_text(filters.get("IS_REPLY") or filters.get("is_replay") or filters.get("is_reply")),
                "BL_CHECKOK": _clean_text(filters.get("BL_CHECKOK") or filters.get("check_status")),
                "REGISTER_SITE_CODE": _clean_text(filters.get("REGISTER_SITE_CODE") or filters.get("register_site_code")),
                "REGISTER_SITE": _clean_text(filters.get("REGISTER_SITE") or filters.get("register_site")),
            }
        )
    return common


def _raise_if_source_failed(payload: Any, *, label: str, code: str = "SOURCE_QUERY_FAILED") -> None:
    if not isinstance(payload, dict):
        return
    if payload.get("success") is False or str(payload.get("success")).lower() == "false":
        message = _clean_text(payload.get("message") or payload.get("msg") or "原系统返回失败。")
        raise CustomerServiceProblemError(code, f"{label}失败：{message}")


def _ronghui_query(session: Any, params: dict[str, Any]) -> dict[str, Any]:
    filters = params.get("filters") if isinstance(params.get("filters"), dict) else {}
    direction = _normalize_direction(filters.get("direction") or params.get("direction"), platform="ronghui")
    menu_text = RONGHUI_QUERY_MENU_BY_DIRECTION.get(direction)
    if not menu_text:
        raise CustomerServiceProblemError("INVALID_DIRECTION", f"融辉不支持的问题件方向：{direction}")
    page_context = _resolve_ronghui_page_context(session, menu_text)
    grid_url = _clean_text(filters.get("grid_url")) or _select_ronghui_grid_url(page_context)
    login_site_code = _resolve_ronghui_login_site_code(session, filters)
    if not login_site_code:
        raise CustomerServiceProblemError(
            "LOGIN_SITE_CODE_MISSING",
            "融辉登录态缺少当前网点编号，已停止问题件查询以避免扩大查询范围。",
        )
    query_payload = build_ronghui_query_payload(
        filters,
        direction=RONGHUI_QUERY_DIRECTIONS.get(menu_text, direction),
        login_site_code=login_site_code,
    )
    scoped = filters.get("current_site_only") is True
    if scoped:
        info = _read_user_info_cookie(session)
        site = _first_text(info, "loginSiteName")
        role = "REGISTER_SITE" if direction == "registered" else "SEND_SITE"
        if (not site or _resolve_login_site_code_from_user_info(info) != login_site_code
                or not query_payload.get("BILL_CODE") or query_payload["BILL_CODE"] != filters.get("waybill_no")
                or params.get("raw_source") is True):
            raise CustomerServiceProblemError("ACCOUNT_PLATFORM_MISMATCH", "无法核实融辉当前网点或指定单号。")
        query_payload.update({role: site, role + "_CODE": login_site_code})
    response = metrics.measured_read(
        session.post, grid_url,
        data=query_payload,
        headers=_ronghui_headers(page_context, content_type="application/x-www-form-urlencoded; charset=UTF-8"),
        timeout=RONGHUI_QUERY_TIMEOUT_SECONDS, allow_redirects=False,
    )
    if getattr(response, "is_redirect", False):
        raise CustomerServiceProblemError("AUTH_REQUIRED", "融辉问题件查询要求重新登录。")
    payload = _response_json(response, label="融辉问题件查询")
    _raise_if_source_failed(payload, label="融辉问题件查询")
    raw_rows = _extract_rows(payload)
    if scoped:
        current = _read_user_info_cookie(session)
        if (_first_text(current, "loginSiteName") != site or _resolve_login_site_code_from_user_info(current) != login_site_code
                or _row_list(payload) != raw_rows or _extract_declared_total(payload) != len(raw_rows)
                or not all(ronghui_problem_role_matches(row, role, site=site, code=login_site_code) for row in raw_rows)):
            raise CustomerServiceProblemError("SOURCE_DATA_INVALID", "未核实融辉当前网点、问题件方向或完整记录。")
    if query_payload.get("BILL_CODE") and any(
            str(row.get("BILL_CODE") or "") != query_payload["BILL_CODE"] for row in raw_rows):
        raise CustomerServiceProblemError("SOURCE_DATA_INVALID", "融辉返回的问题件不属于指定单号。")
    if params.get("raw_source") is True:
        rows = [{"platform": "ronghui", "source_direction": direction,
                 "external_id": _first_text(row, "GUID"), "raw_fields": _safe_json(row)}
                for row in raw_rows]
    else:
        # 操作场账号下属网点的问题件不计入（shared/customer_problem_policy.py），消息中心另按发布网点筛选。
        from shared.customer_problem_policy import operation_center_problem_included

        login_site = _first_text(_read_user_info_cookie(session), "loginSiteName")
        kept_rows = [row for row in raw_rows if operation_center_problem_included(row, login_site=login_site)]
        site_hidden = len(raw_rows) - len(kept_rows)
        rows = normalize_problem_rows(
            "ronghui",
            kept_rows,
            account_id=_clean_text(params.get("account_id")),
            account_label=_clean_text(params.get("account_label")),
            source_direction=RONGHUI_QUERY_DIRECTIONS.get(menu_text, direction),
        )
        if RONGHUI_QUERY_DIRECTIONS.get(menu_text, direction) == "received":
            # The reply form the original page would show for each row (shared/problem_reply_rules.py).
            from shared.original_page_actions import problem_forward_spec
            from shared.problem_reply_rules import ronghui_reply_form

            today = dt.datetime.now(SHANGHAI_TZ).date()
            for row in rows:
                row["reply_form"] = {**ronghui_reply_form(row.get("raw") or {}, login_site, today), "contact_lookup": True,
                                     "mark_seen": True, "forward": problem_forward_spec(row.get("raw") or {}, login_site)}
    declared_total = _extract_declared_total(payload)
    stats = {
        # 平台声明的总数（含被网点口径去掉的行），分页按它翻完；去掉的行数单独给出。
        "total": declared_total if declared_total is not None else len(raw_rows),
        "returned": len(rows),
        "total_authoritative": declared_total is not None,
    }
    if params.get("raw_source") is not True:
        stats["site_hidden"] = site_hidden
    if scoped:
        stats["current_site_only"] = True
    return {
        "ok": True,
        "rows": rows,
        "source_site_code": login_site_code,
        "stats": stats,
    }


def _save_ronghui_tables(session: Any, page_context: dict[str, str], envelope: list[dict[str, Any]]) -> dict[str, Any]:
    params_json = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
    response = session.post(
        RONGHUI_SAVE_TABLES_URL,
        files={"params": (None, params_json)},
        headers=_ronghui_headers(page_context),
        timeout=60,
    )
    if hasattr(response, "raise_for_status"):
        response.raise_for_status()
    if not getattr(response, "content", b""):
        return {"success": False, "message": "原系统保存接口返回空响应。"}
    try:
        return response.json()
    except Exception:
        return {"success": False, "message": _clean_text(getattr(response, "text", ""))[:500]}


def _require_external_id(item: dict[str, Any], *, platform: str) -> str:
    external_id = _first_text(item, "external_id", "GUID", "prob_main_id")
    if not external_id:
        raise CustomerServiceProblemError("MISSING_EXTERNAL_ID", f"{platform} 问题件缺少 external_id。")
    return external_id


def _ronghui_query_menu_text_for_item(item: dict[str, Any], params: dict[str, Any]) -> str:
    filters = params.get("filters") if isinstance(params.get("filters"), dict) else {}
    direction = _normalize_direction(
        item.get("source_direction") or params.get("direction") or filters.get("direction"),
        platform="ronghui",
    )
    return RONGHUI_QUERY_MENU_BY_DIRECTION.get(direction) or RONGHUI_QUERY_MENU_BY_DIRECTION["received"]


def _filename_from_source_path(source_path: str) -> str:
    parsed = urlparse(_clean_text(source_path))
    path = unquote(parsed.path or _clean_text(source_path))
    return Path(path).name or "problem-attachment"


def _fetch_ronghui_problem_attachments(
    session: Any,
    item: dict[str, Any],
    page_context: dict[str, str],
    *,
    verify_detail: bool = False,
) -> list[dict[str, Any]]:
    external_id = _require_external_id(item, platform="ronghui")
    response = session.post(
        RONGHUI_FIND_ALL_URL,
        params={"id": RONGHUI_PROBLEM_PIC_SCAN_CALL_ID},
        data={"OUT_GUID": external_id, "PIC_TYPE": "3"},
        headers=_ronghui_headers(page_context, content_type="application/x-www-form-urlencoded; charset=UTF-8"),
        timeout=30,
    )
    payload = _response_json(response, label="融辉问题件图片查询")
    _raise_if_source_failed(payload, label="融辉问题件图片查询", code="SOURCE_ATTACHMENT_QUERY_FAILED")
    rows = _row_list(payload)
    if verify_detail and (
        rows is None or (not isinstance(payload, list) and _extract_declared_total(payload) != len(rows))
        or any(not isinstance(row, dict) or not isinstance(row.get("SAVE_POS"), str) or not row["SAVE_POS"].strip()
               or ("OUT_GUID" in row and row["OUT_GUID"] != external_id)
               or ("PIC_TYPE" in row and str(row["PIC_TYPE"]) != "3")
               or (item.get("waybill_no") and "BILL_CODE" in row and row["BILL_CODE"] != item["waybill_no"])
               for row in rows)
    ):
        raise CustomerServiceProblemError("SOURCE_ATTACHMENT_QUERY_FAILED", "无法核实融辉问题件的图片清单。")
    attachments: list[dict[str, Any]] = []
    for row in _extract_rows(payload):
        save_pos = _first_text(row, "SAVE_POS")
        if not save_pos:
            continue
        filename = _first_text(row, "FILE_NAME") or _filename_from_source_path(save_pos)
        attachments.append(
            {
                "path": save_pos,
                "filename": filename,
                "is_image": True,
                "source": RONGHUI_PROBLEM_PIC_SCAN_CALL_ID,
                "raw": _safe_json(row),
            }
        )
    return attachments


def _ronghui_detail(session_or_params: Any, params: dict[str, Any] | None = None) -> dict[str, Any]:
    session = None if params is None else session_or_params
    params = session_or_params if params is None else params
    item = _safe_business_item(params)
    _require_external_id(item, platform="ronghui")
    details: list[dict[str, Any]] = [_safe_json(item.get("raw") or {})]
    if session is not None:
        page_context = _resolve_ronghui_page_context(session, _ronghui_query_menu_text_for_item(item, params))
        attachments = _fetch_ronghui_problem_attachments(session, item, page_context, verify_detail=True)
        if attachments:
            details.append({"attachments": attachments})
    return {"ok": True, "item": _safe_json(item), "details": details}


def _ronghui_problem_row(session: Any, item: dict[str, Any], external_id: str, waybill_no: str) -> dict[str, Any]:
    """The “收到问题件查询” row of this problem (by waybill and registration day, matched by GUID)."""
    day = _clean_text(item.get("registered_at"))[:10]
    today = dt.datetime.now(SHANGHAI_TZ).date()
    start = day if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) else (today - dt.timedelta(days=30)).isoformat()
    result = _ronghui_query(session, {"filters": {"direction": "received", "q": waybill_no, "date_from": start,
                                                  "date_to": day or today.isoformat(), "page_size": 50},
                                      "raw_source": True})
    matches = [row["raw_fields"] for row in result["rows"] if _first_text(row["raw_fields"], "GUID") == external_id]
    if len(matches) != 1:
        raise CustomerServiceProblemError("PROBLEM_NOT_FOUND", "原系统收到问题件中找不到这条问题件，请刷新后重试。")
    return matches[0]


def _ronghui_full_problem_row(session: Any, page_context: dict[str, str], row: dict[str, Any], external_id: str) -> dict[str, Any]:
    """The whole row as the original page re-reads it before saving (``FIND_TAB_PROBLEM_BY_BILL_CODE1``)."""
    response = session.post(
        f"{RONGHUI_ORIGIN}/dataQuery/findPageByCallId", params={"id": "FIND_TAB_PROBLEM_BY_BILL_CODE1"},
        data={"BILL_CODE": row.get("BILL_CODE"), "TYPE": row.get("TYPE"), "REGISTER_DATE": row.get("REGISTER_DATE")},
        headers=_ronghui_headers(page_context, content_type="application/x-www-form-urlencoded; charset=UTF-8"),
        timeout=RONGHUI_QUERY_TIMEOUT_SECONDS,
    )
    payload = _response_json(response, label="融辉问题件读取")
    _raise_if_source_failed(payload, label="融辉问题件读取")
    matches = [candidate for candidate in _extract_rows(payload)
               if _first_text(candidate, "GUID") == external_id
               and _clean_text(candidate.get("REGISTER_DATE")) == _clean_text(row.get("REGISTER_DATE"))]
    if len(matches) != 1:
        raise CustomerServiceProblemError("PROBLEM_NOT_FOUND", "原系统读不到这条问题件的完整信息，请刷新后重试。")
    return matches[0]


def _guard_automatic_reply(platform: str, item: dict, payload: dict, row: dict) -> None:
    """Only the trusted template connector supplies the snapshot. No marker reaches the carrier."""
    if payload.get("automatic") is not True:
        return
    from shared.automatic_service_rules import REVIEW, automatic_reply_blocked

    if platform == "ronghui":
        field, kind, bill = "PROBLEM_CAUSE", _first_text(row, "TYPE"), _first_text(row, "BILL_CODE")
    else:
        field, kind, bill = "prob_text", _first_text(row, "prob_type", "issue_type"), _first_text(row, "ship_no", "LogisticsId")
    if (not bill or bill != _clean_text(item.get("waybill_no")) or not kind or kind != payload.get("expected_type")
            or _clean_text(row.get(field)) != payload.get("expected_text")
            or automatic_reply_blocked(row, field, payload.get("reply_text"))):
        raise CustomerServiceProblemError("REPLY_RULE_REJECTED", REVIEW)


def _ronghui_reply(session: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Reply as “收到问题件查询” 保存 does: same checks, the whole row written back, then read back."""
    from shared.problem_reply_rules import (
        ReplyRuleError, build_ronghui_reply_row, ronghui_bill_status_block, validate_ronghui_reply,
    )

    item = _safe_business_item(params)
    payload = _safe_payload(params)
    if payload.get("attachments") not in (None, []):
        raise CustomerServiceProblemError("REPLY_RULE_REJECTED", "融辉收到的问题件不支持回复附件，只有发布问题件时可以上传图片。")
    external_id = _require_external_id(item, platform="ronghui")
    waybill_no = _first_text(item, "waybill_no", "BILL_CODE")
    if not waybill_no:
        raise CustomerServiceProblemError("MISSING_REQUIRED_FIELDS", "融辉回复必须包含单号。")
    user_info = _read_user_info_cookie(session)
    login_site = _first_text(user_info, "loginSiteName")
    if not login_site or not _first_text(user_info, "loginEmpName"):
        raise CustomerServiceProblemError("LOGIN_INFO_MISSING", "融辉账号登录信息不完整，请到业务账号重新登录。")
    row = _ronghui_problem_row(session, item, external_id, waybill_no)
    _guard_automatic_reply("ronghui", item, payload, row)
    today = dt.datetime.now(SHANGHAI_TZ).date()
    try:
        fields = validate_ronghui_reply(row, login_site, payload, today)
    except ReplyRuleError as exc:
        raise CustomerServiceProblemError("REPLY_RULE_REJECTED", str(exc)) from None
    page_context = _resolve_ronghui_page_context(session, RONGHUI_QUERY_MENU_BY_DIRECTION["received"])
    headers = _ronghui_headers(page_context, content_type="application/x-www-form-urlencoded; charset=UTF-8")
    statuses = _response_json(session.post(RONGHUI_FIND_ALL_URL, params={"id": "FIND_BILL_STATUS_ON_PROBLEM"},
                                            data={"BILL_CODE": waybill_no}, headers=headers, timeout=60),
                              label="融辉运单状态")
    _raise_if_source_failed(statuses, label="融辉运单状态")
    blocked = ronghui_bill_status_block(row, statuses if isinstance(statuses, list) else _extract_rows(statuses))
    if blocked:
        raise CustomerServiceProblemError("REPLY_RULE_REJECTED", blocked)
    full_row = _ronghui_full_problem_row(session, page_context, row, external_id)
    _guard_automatic_reply("ronghui", item, payload, full_row)
    saved = build_ronghui_reply_row(full_row, fields, user_info, dt.datetime.now(SHANGHAI_TZ))
    result = _save_ronghui_tables(session, page_context, build_ronghui_save_tables_envelope("TAB_PROBLEM_UPT", saved))
    _raise_if_source_failed(result, label="融辉回复", code="SOURCE_REPLY_FAILED")
    after = _ronghui_full_problem_row(session, page_context, row, external_id)
    if _clean_text(after.get("REVERSION")) != fields["REVERSION"] or _clean_text(after.get("BL_CHECKOK")) != "1":
        raise CustomerServiceProblemError("WRITE_OUTCOME_UNKNOWN", "融辉回复已提交，但读回的回复内容或处理状态不一致，请到原系统核对，不要重复回复。")
    return {"ok": True, "result": _safe_json(result), "external_id": external_id, "verified": True}


def _ronghui_mark_read(session: Any, params: dict[str, Any]) -> dict[str, Any]:
    item = _safe_business_item(params)
    payload = _safe_payload(params)
    external_id = _require_external_id(item, platform="ronghui")
    update_fields = payload.get("update_fields")
    if not isinstance(update_fields, dict) or not update_fields:
        raise CustomerServiceProblemError(
            "CAPTURE_REQUIRED",
            "融辉标记已读需要原页真实 update_fields；未抓到字段前不猜测 BL_SEE/查看状态。",
            status="capture_required",
        )
    row = {"GUID": external_id, **update_fields}
    page_context = _resolve_ronghui_page_context(session, RONGHUI_QUERY_MENU_BY_DIRECTION["received"])
    result = _save_ronghui_tables(session, page_context, build_ronghui_save_tables_envelope("TAB_PROBLEM_UPT", row))
    return {"ok": bool(result.get("success", True)), "result": _safe_json(result), "external_id": external_id}


def _fetch_ronghui_guid(session: Any, page_context: dict[str, str]) -> str:
    response = session.post(
        f"{RONGHUI_FIND_ALL_URL}?id=FIND_GUID",
        data={},
        headers=_ronghui_headers(page_context, content_type="application/x-www-form-urlencoded; charset=UTF-8"),
        timeout=30,
    )
    payload = _response_json(response, label="融辉 FIND_GUID")
    _raise_if_source_failed(payload, label="融辉问题件编号查询")
    rows = _extract_rows(payload)
    guid = _first_text(rows[0], "GUID") if len(rows) == 1 else ""
    if not guid:
        raise CustomerServiceProblemError("MISSING_GUID", "融辉 FIND_GUID 未返回唯一的问题件编号。")
    return guid


def _ronghui_publish_pictures_match(session, query_context, row, images) -> bool:
    # 本次新生成的 GUID 只应关联本次上传的图片，原页有时只返回 PIC_TYPE、文件名和 SAVE_POS。
    attachments = _fetch_ronghui_problem_attachments(session, {"external_id": row["GUID"]}, query_context)
    if len(attachments) != len(images):
        return False
    paths = {image["file_path"] for image in images}
    for attachment in attachments:
        raw = attachment["raw"]
        if (str(raw.get("PIC_TYPE")) != "3" or raw.get("OUT_GUID", row["GUID"]) != row["GUID"]
                or raw.get("BILL_CODE", row["BILL_CODE"]) != row["BILL_CODE"]):
            return False
        paths.discard(problem_image_path(attachment["path"]))
    return not paths


def _publish_ronghui_with_images(session, page_context, row, user_info, images):
    login = {
        "site_name": row["REGISTER_SITE"], "site_code": row["REGISTER_SITE_CODE"],
        "user_name": _first_text(user_info, "loginUserName", "loginEmpName"),
        "user_id": _first_text(user_info, "loginUserId", "loginEmpCode"),
    }
    if not all(login.values()) or not row["REGISTER_MAN"] or not row["REGISTER_MAN_CODE"]:
        raise CustomerServiceProblemError("LOGIN_INFO_MISSING", "融辉登记人员或网点信息不完整，问题件未发布。")
    query_context = _resolve_ronghui_page_context(session, RONGHUI_QUERY_MENU_BY_DIRECTION["registered"])
    pictures = [
        ronghui_problem_picture(row["BILL_CODE"], row["GUID"], image["file_path"], image["file_name"],
                               row["REGISTER_DATE"], login)
        for image in images
    ]
    # 沿用司机问题件的同一次保存，图片行在前，登记行在后。发送后任何异常只回查，不重发。
    envelope = build_ronghui_save_tables_envelope("TAB_PIC_SCAN_ADD", pictures)
    envelope += build_ronghui_save_tables_envelope("TAB_PROBLEM_ADD", row)
    issues = []
    try:
        result = _save_ronghui_tables(session, page_context, envelope)
        if not isinstance(result, dict) or result.get("success") is not True:
            issues.append("保存接口未确认成功")
    except Exception:
        issues.append("未收到有效的保存回执")
    try:
        verify_registered_problem_item(session, expected=row, login_context=login, page_context=query_context)
    except Exception:
        issues.append("未能核实问题件登记记录")
    try:
        if not _ronghui_publish_pictures_match(session, query_context, row, images):
            issues.append("未能核对全部发布图片")
    except Exception:
        issues.append("问题件图片回查失败")
    if issues:
        raise CustomerServiceProblemError(
            "WRITE_OUTCOME_UNKNOWN", "融辉" + "，".join(issues) + "，请到登记问题件查询核对，不要重复发布。"
        )
    return {"ok": True, "verified": True, "external_id": row["GUID"],
            "result": {"success": True, "verified_images": len(pictures)}}


def _ronghui_publish(session: Any, params: dict[str, Any]) -> dict[str, Any]:
    payload = _safe_payload(params)
    bill_code = _clean_text(payload.get("bill_code") or payload.get("BILL_CODE"))
    problem_cause = _clean_text(payload.get("problem_cause") or payload.get("PROBLEM_CAUSE"))
    problem_type = _clean_text(payload.get("problem_type") or payload.get("TYPE"))
    owner_problem_type = _clean_text(payload.get("owner_problem_type") or payload.get("OWNER_PROBELM_TYPE"))
    notice_site_code = _clean_text(payload.get("notice_site_code") or payload.get("SEND_SITE_CODE"))
    notice_site = _clean_text(payload.get("notice_site") or payload.get("SEND_SITE"))
    missing = [
        name
        for name, value in {
            "bill_code": bill_code,
            "problem_cause": problem_cause,
            "problem_type": problem_type,
            "owner_problem_type": owner_problem_type,
            "notice_site_code": notice_site_code,
            "notice_site": notice_site,
        }.items()
        if not value
    ]
    if missing:
        raise CustomerServiceProblemError("MISSING_REQUIRED_FIELDS", f"融辉发布问题件缺少字段：{', '.join(missing)}")
    try:
        images = checked_attachments(payload.get("attachments"), "ronghui", "problem_publish")
    except AttachmentError as exc:
        raise CustomerServiceProblemError("ATTACHMENT_REJECTED", str(exc)) from None
    page_context = _resolve_ronghui_page_context(session, RONGHUI_PUBLISH_MENU_TEXT)
    guid = _fetch_ronghui_guid(session, page_context)
    user_info = _read_user_info_cookie(session)
    row = {
        "GUID": guid,
        "BILL_CODE": bill_code,
        "SEND_SITE_CODE": notice_site_code,
        "SEND_SITE": notice_site,
        "PROBLEM_CAUSE": problem_cause,
        "TYPE": problem_type,
        "OWNER_PROBELM_TYPE": owner_problem_type,
        "REGISTER_SITE_CODE": _first_text(user_info, "loginSiteCode"),
        "REGISTER_SITE": _first_text(user_info, "loginSiteName"),
        "REGISTER_MAN_CODE": _first_text(user_info, "loginEmpCode", "loginUserId"),
        "REGISTER_MAN": _first_text(user_info, "loginEmpName", "loginUserName"),
        "REGISTER_MAN_DEPT": _first_text(user_info, "loginEmpDeptName"),
        "REGISTER_DATE": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "DATA_FROM": "K13",
    }
    if images:
        return _publish_ronghui_with_images(session, page_context, row, user_info, images)
    result = _save_ronghui_tables(session, page_context, build_ronghui_save_tables_envelope("TAB_PROBLEM_ADD", row))
    return {"ok": bool(result.get("success", True)), "result": _safe_json(result), "external_id": guid}


def _upload_ronghui_attachment(session: Any, params: dict[str, Any]) -> dict[str, Any]:
    payload = _safe_payload(params)
    file_path = _clean_text(payload.get("file_path") or params.get("file_path"))
    if not file_path:
        raise CustomerServiceProblemError("MISSING_FILE", "缺少上传文件路径。")
    path = Path(file_path)
    if not path.exists() or not path.is_file():
        raise CustomerServiceProblemError("FILE_NOT_FOUND", f"上传文件不存在：{path}")
    purpose = _clean_text(payload.get("purpose"))
    if purpose == "problem_reply":
        raise CustomerServiceProblemError("ATTACHMENT_REJECTED", "融辉收到的问题件不支持回复附件。")
    file_name = path.name
    mime_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    if purpose == "problem_publish":
        from PIL import Image

        file_name = _clean_text(payload.get("file_name"))
        try:
            check_upload("ronghui", purpose, file_name, path.stat().st_size)
            mime_type = problem_image_type(file_name)
            with Image.open(path, formats=("JPEG", "PNG", "GIF")) as image:
                if Image.MIME.get(image.format) != mime_type:
                    raise AttachmentError("图片内容与扩展名不一致。")
                image.verify()
        except AttachmentError as exc:
            raise CustomerServiceProblemError("ATTACHMENT_REJECTED", str(exc)) from None
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            raise CustomerServiceProblemError("ATTACHMENT_REJECTED", "图片已损坏或无法读取，请重新选择。") from None
    page_context = _resolve_ronghui_page_context(session, RONGHUI_PUBLISH_MENU_TEXT)
    # 投诉方“申诉详情”“理赔资料补充”的图片格按原页走 sysFileUploadId=IMG，其余页面走 ALL。
    upload_url = RONGHUI_UPLOAD_URL.replace("=ALL", "=IMG") if _clean_text(payload.get("purpose")) == "complaint_image" else RONGHUI_UPLOAD_URL
    try:
        with path.open("rb") as handle:
            response = session.post(
                upload_url,
                files={"file": (file_name, handle, mime_type)},
                headers=_ronghui_headers(page_context),
                timeout=60,
            )
        result = _response_json(response, label="融辉附件上传")
    finally:
        if _bool_param(payload.get("delete_after_upload"), default=True):
            try:
                path.unlink()
            except OSError:
                pass
    try:
        attachment = ronghui_descriptor(result)
        if purpose == "problem_publish":
            if len(result["data"]) != 1:
                raise AttachmentError("融辉未返回唯一的上传图片。")
            checked_attachments([attachment], "ronghui", purpose)
    except AttachmentError as exc:
        raise CustomerServiceProblemError("SOURCE_UPLOAD_FAILED", f"融辉附件上传失败：{exc}") from None
    return {"ok": True, "result": _safe_json(result), "attachment": attachment}


def _yunda_origin_date_parts(filters: dict[str, Any]) -> tuple[str, str, str, str]:
    def split_date_time(value: Any, *, default_time: str) -> tuple[str, str]:
        text = _clean_text(value).replace("/", "-")
        if not text:
            return "", ""
        if " " in text:
            date_part, time_part = text.split(None, 1)
            return date_part.strip(), time_part.strip()
        return text, default_time

    start_date, inferred_start_time = split_date_time(
        filters.get("start_date") or filters.get("date_from"),
        default_time="00:00:00",
    )
    end_date, inferred_end_time = split_date_time(
        filters.get("end_date") or filters.get("date_to"),
        default_time="23:59:59",
    )
    return (
        start_date,
        _clean_text(filters.get("start_time")) or inferred_start_time,
        end_date,
        _clean_text(filters.get("end_time")) or inferred_end_time,
    )


def build_yunda_query_payload(filters: dict[str, Any]) -> dict[str, Any]:
    filters = filters if isinstance(filters, dict) else {}
    page = _coerce_int(filters.get("page"), default=1, minimum=1, maximum=9999)
    rows = _coerce_int(filters.get("rows") or filters.get("page_size"), default=50, minimum=1, maximum=200)
    start_date, start_time, end_date, end_time = _yunda_origin_date_parts(filters)
    return {
        "LogisticsId": _clean_text(filters.get("LogisticsId") or filters.get("q") or filters.get("waybill_no")),
        "bl_attachment_status": _clean_text(filters.get("bl_attachment_status")),
        "check_status": _clean_text(filters.get("check_status")),
        "damage_degree": _clean_text(filters.get("damage_degree")),
        "damage_link": _clean_text(filters.get("damage_link")),
        "damage_type": _clean_text(filters.get("damage_type")),
        "end_date": end_date,
        "end_time": end_time,
        "is_replay": _clean_text(filters.get("is_replay") or filters.get("is_reply")),
        "issuer_site": _clean_text(filters.get("issuer_site")),
        "page": page,
        "prob_status": _clean_text(filters.get("prob_status")),
        "problem_type": _clean_text(filters.get("problem_type")),
        "problem_type_classes": _clean_text(filters.get("problem_type_classes")),
        "reply_by": _clean_text(filters.get("reply_by")),
        "rows": rows,
        "scan_source": _clean_text(filters.get("scan_source")),
        "source": _clean_text(filters.get("source")),
        "start_date": start_date,
        "start_time": start_time,
        "sum_site": _clean_text(filters.get("sum_site")),
        "sum_type": _clean_text(filters.get("sum_type")),
        "time": _clean_text(filters.get("time")),
        "udf012": _clean_text(filters.get("udf012")),
        "udf015": _clean_text(filters.get("udf015")),
        "udf016": _clean_text(filters.get("udf016")),
    }


def _yunda_issue_today() -> dt.date:
    return dt.datetime.now(SHANGHAI_TZ).date()


def build_yunda_issue_list_payload(filters: dict[str, Any]) -> dict[str, Any]:
    filters = filters if isinstance(filters, dict) else {}
    page = _coerce_int(filters.get("page"), default=1, minimum=1, maximum=9999)
    rows = _coerce_int(filters.get("rows") or filters.get("page_size"), default=50, minimum=1, maximum=200)
    start_date, start_time, end_date, end_time = _yunda_origin_date_parts(filters)
    if not start_date and not end_date:
        today = _yunda_issue_today()
        start_date = (
            today - dt.timedelta(days=YUNDA_ISSUE_DEFAULT_LOOKBACK_DAYS)
        ).isoformat()
        start_time = "00:00:00"
        end_date = today.isoformat()
        end_time = "23:59:59"
    elif not start_date or not end_date:
        raise CustomerServiceProblemError(
            "INVALID_DATE_RANGE",
            "韵达发布问题件查询必须同时提供开始和结束日期。",
        )
    # 空字符串会被原页当作实际筛选条件，造成“已发布”列表漏单。
    # 日期列表和统一报表共用原页初始化值，精确单号走 _yunda_matching_problems。
    payload = dict(ISSUE_DEFAULTS)
    for key in (*payload, "bl_attachment"):
        value = filters.get(key)
        if value is not None and str(value).strip():
            payload[key] = str(value).strip()
    payload.update(start_date=start_date, start_time=start_time, end_date=end_date, end_time=end_time,
                   page=page, rows=rows)
    number = _first_text(filters, "ship_no", "q", "waybill_no")
    if number:
        payload["shipNo[]"] = number
    return payload


def _yunda_headers(referer: str = "") -> dict[str, str]:
    return {
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Origin": YUNDA_ORIGIN,
        "Referer": referer or f"{YUNDA_PUBLIC_ROOT}/query/index.html",
        "X-Requested-With": "XMLHttpRequest",
    }


def _compact_yunda_payload(data: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in data.items() if value is not None and not (isinstance(value, str) and value == "")}


def _raise_if_yunda_auth_required(response: Any, body: str) -> None:
    status_code = int(getattr(response, "status_code", 0) or 0)
    if status_code in {301, 302, 401, 403}:
        raise TMSAuthStateError("AUTH_REQUIRED", "韵达登录态已失效，请重新登录韵达账号。")
    headers = getattr(response, "headers", {}) or {}
    content_type = str(headers.get("content-type") or headers.get("Content-Type") or "").lower()
    response_url = str(getattr(response, "url", "") or "").lower()
    location = str(headers.get("location") or headers.get("Location") or "").lower()
    lower_body = str(body or "").lower()
    login_url = any(marker in response_url or marker in location for marker in ("ky-sso", "/login", "login.html"))
    password_form = any(marker in lower_body for marker in ('type="password"', "type='password'", 'name="password"', "name='password'"))
    sso_redirect = re.search(
        r"(?:window\.)?location(?:\.href)?\s*=\s*['\"][^'\"]*(?:ky-sso|sso\.yunda56\.com)[^'\"]*(?:login|passport)",
        lower_body,
    )
    explicit_login = "login-form" in lower_body or "loginform" in lower_body or "密码登录" in str(body or "")
    if "text/html" in content_type and (login_url or password_form or sso_redirect or explicit_login):
        raise TMSAuthStateError("AUTH_REQUIRED", "韵达登录态已失效，请重新登录韵达账号。")
    if status_code == 200 and not str(body or "").strip():
        raise TMSAuthStateError("AUTH_REQUIRED", "韵达接口返回空响应，请重新登录韵达账号。")


def _yunda_post_json(
    session: Any,
    url: str,
    data: dict[str, Any],
    *,
    referer: str,
    label: str,
    preserve_empty: bool = False,
) -> Any:
    request_data = dict(data) if preserve_empty else _compact_yunda_payload(data)
    response = metrics.measured_read(
        session.post, url,
        data=request_data,
        allow_redirects=False,
        headers=_yunda_headers(referer),
        timeout=30,
    )
    body = str(getattr(response, "text", "") or "")
    _raise_if_yunda_auth_required(response, body)
    if hasattr(response, "raise_for_status"):
        response.raise_for_status()
    try:
        return response.json()
    except Exception:
        raise CustomerServiceProblemError("INVALID_RESPONSE", f"韵达{label}接口返回非 JSON。") from None


def _yunda_matching_problems(session, filters, direction, number):
    """Use the native single-waybill mode, then verify the original business period and inbox."""
    from agent.tms_runtime.yunda_number_filter import PROBLEMS, PUBLISHED, intersect_problems

    published = direction in YUNDA_PUBLISHED_DIRECTIONS
    selector = PUBLISHED if published else PROBLEMS
    label = "发布列表" if published else "查询列表"
    url = YUNDA_ISSUE_LIST_URL if published else YUNDA_QUERY_LIST_URL
    referer = f"{YUNDA_PUBLIC_ROOT}/{'issue' if published else 'query'}/index.html"
    first, start, last, end = _yunda_origin_date_parts(filters)
    if not first and not last:
        today = _yunda_issue_today()
        first, last = (today - dt.timedelta(days=YUNDA_ISSUE_DEFAULT_LOOKBACK_DAYS)).isoformat(), today.isoformat()
        start, end = "00:00:00", "23:59:59"
    try:
        since, until = dt.datetime.fromisoformat(first + " " + start), dt.datetime.fromisoformat(last + " " + end)
        if since > until:
            raise ValueError
        form = selector.payload(number)
    except (ValueError, TypeError):
        raise CustomerServiceProblemError("INVALID_QUERY", "请核对韵达单号及完整起止日期。") from None

    def read(form):
        result = _yunda_post_json(session, url, form, referer=referer, label=label)
        return _checked_yunda_problem_list(result)

    try:
        rows, total = read(form)
        matches = selector.select(rows, total, number, first, last)
        matches = [row for row in matches if since <= dt.datetime.fromisoformat(row["created_time"]) <= until]
        if not published and matches:
            # The waybill-only lookup includes both directions. Intersect with the confirmed "sent to me"
            # list. The original page ignores or misinterprets issuer_site when combined with LogisticsId[].
            directed = build_yunda_query_payload({"date_from": first, "date_to": last, "start_time": start,
                                                  "end_time": end, "issuer_site": "1", "time": "1", "rows": 200})
            allowed, count = read(directed)
            matches = intersect_problems(matches, number, allowed, count, directed["rows"])
    except (ValueError, TypeError):
        raise CustomerServiceProblemError(
            "SOURCE_DATA_INVALID", "无法核实问题件单号、日期、收件方向或完整条数，请缩小日期范围。"
        ) from None
    size = _coerce_int(filters.get("rows") or filters.get("page_size"), default=50, minimum=1, maximum=200)
    offset = (_coerce_int(filters.get("page"), default=1, minimum=1, maximum=9999) - 1) * size
    if offset and offset >= len(matches):
        raise CustomerServiceProblemError("PAGE_OUT_OF_BOUNDS", "指定页超出查询结果范围。")
    return {"rows": matches[offset:offset + size], "total": len(matches)}


def _checked_yunda_problem_list(result):
    from agent.tms_runtime.scripts.yunda_send_waybills import _complete_page_shape

    if (not isinstance(result, dict) or str(result.get("code", 200)) not in {"0", "200"}
            or any(part.get("error") or any(k in part and str(part[k]).lower() != "true" for k in ("success", "ok"))
                   for part in (result, result.get("data")) if isinstance(part, dict))):
        raise CustomerServiceProblemError("SOURCE_QUERY_FAILED", "韵达问题件列表查询失败。")
    return _complete_page_shape(result)


def _yunda_query(session: Any, params: dict[str, Any]) -> dict[str, Any]:
    filters = params.get("filters") if isinstance(params.get("filters"), dict) else {}
    direction = _normalize_direction(filters.get("direction") or params.get("direction"), platform="yunda")
    source_site_code = None
    number = _first_text(filters, "waybill_no", "q", "ship_no", "LogisticsId")
    if params.get("raw_source") is True or number:
        from agent.tms_runtime.yunda_business_identity import read_yunda_business_identity

        try:
            identity = read_yunda_business_identity(session)
            source_site_code = identity["websiteCode"]
        except ValueError as exc:
            raise CustomerServiceProblemError(
                "SOURCE_ORGANIZATION_UNVERIFIED",
                "韵达当前登录账号的网点身份无法核验，已停止采集。",
            ) from exc
    if direction in YUNDA_PUBLISHED_DIRECTIONS:
        url = YUNDA_ISSUE_LIST_URL
        referer = f"{YUNDA_PUBLIC_ROOT}/issue/index.html"
        payload = build_yunda_issue_list_payload(filters)
        source_direction = "published"
        label = "发布列表"
        preserve_empty = True
    else:
        url = YUNDA_QUERY_LIST_URL
        referer = f"{YUNDA_PUBLIC_ROOT}/query/index.html"
        payload = build_yunda_query_payload(filters)
        if source_site_code is not None:
            # Native query page: 1 = published to me; 0 = my publications.
            # The published direction uses its native issue list separately.
            payload["issuer_site"] = "1"
        source_direction = "query"
        label = "查询列表"
        preserve_empty = False
    if number:
        supported = {"waybill_no", "q", "LogisticsId", "ship_no", "direction", "date_from", "date_to", "page",
                     "start_date", "end_date", "start_time", "end_time", "rows", "page_size"}
        requested = {_clean_text(filters[k]) for k in ("waybill_no", "q", "LogisticsId", "ship_no") if filters.get(k)}
        if len(requested) != 1 or any(v and k not in supported for k, v in filters.items()):
            raise CustomerServiceProblemError("INVALID_QUERY", "按单号查询只支持单一主单号、方向和日期范围。")
        data = _yunda_matching_problems(session, filters, direction, number)
        if read_yunda_business_identity(session) != identity:
            raise CustomerServiceProblemError("ACCOUNT_PLATFORM_MISMATCH", "查询期间韵达登录网点发生变化。")
    else:
        data = _yunda_post_json(
            session, url, payload, referer=referer, label=label, preserve_empty=preserve_empty,
        )
    raw_rows = _extract_rows(data)
    if params.get("raw_source") is True:
        _raise_if_source_failed(data, label="韵达问题件查询")
        declared_total = _extract_declared_total(data)
        if (not isinstance(data, dict) or not isinstance(data.get("rows"), list)
                or declared_total is None or any(not isinstance(row, dict) for row in data["rows"])):
            raise CustomerServiceProblemError("INVALID_RESPONSE", "韵达问题件列表缺少记录或权威总数。")
        rows = []
        for row in raw_rows:
            external_id = _first_text(row, "prob_main_id")
            if not external_id:
                raise CustomerServiceProblemError("MISSING_EXTERNAL_ID", "韵达问题件缺少原始问题件编号。")
            rows.append({"platform": "yunda", "source_direction": source_direction,
                         "external_id": external_id, "raw_fields": _safe_json(row)})
        return {"ok": True, "rows": rows, "source_site_code": source_site_code,
                "stats": {"total": declared_total, "returned": len(rows), "total_authoritative": True}}
    else:
        rows = normalize_problem_rows(
            "yunda",
            raw_rows,
            account_id=_clean_text(params.get("account_id")),
            account_label=_clean_text(params.get("account_label")),
            source_direction=source_direction,
        )
        if source_direction == "query":
            from shared.problem_reply_rules import yunda_reply_form

            for row in rows:
                row["reply_form"] = yunda_reply_form(row.get("raw") or {})
    stats = {"total": _extract_total(data, raw_rows), "returned": len(rows)}
    if number:
        stats["total_authoritative"] = True
    return {"ok": True, "rows": rows, "stats": stats}


def _yunda_detail(session: Any, params: dict[str, Any]) -> dict[str, Any]:
    item = _safe_business_item(params)
    external_id = _require_external_id(item, platform="yunda")
    data = _yunda_post_json(
        session,
        YUNDA_QUERY_DETAIL_URL,
        {"prob_main_id": external_id},
        referer=f"{YUNDA_PUBLIC_ROOT}/query/index.html",
        label="详情",
    )
    return {"ok": True, "external_id": external_id, "details": _safe_json(_extract_rows(data) or data)}


def _yunda_mark_read(session: Any, params: dict[str, Any]) -> dict[str, Any]:
    item = _safe_business_item(params)
    external_id = _require_external_id(item, platform="yunda")
    data = _yunda_post_json(
        session,
        YUNDA_QUERY_READ_URL,
        {"prob_main_id": external_id},
        referer=f"{YUNDA_PUBLIC_ROOT}/query/index.html",
        label="标记已读",
    )
    return {"ok": True, "external_id": external_id, "result": _safe_json(data)}


def _yunda_problem_detail(session: Any, external_id: str) -> dict[str, Any]:
    detail = _yunda_post_json(session, YUNDA_QUERY_DETAIL_URL, {"prob_main_id": external_id},
                              referer=f"{YUNDA_PUBLIC_ROOT}/query/index.html", label="详情")
    if not isinstance(detail, dict) or _clean_text(detail.get("prob_main_id")) != external_id:
        raise CustomerServiceProblemError("PROBLEM_NOT_FOUND", "韵达问题件详情读取失败，请刷新后重试。")
    return detail


def _yunda_reply_texts(detail: dict[str, Any]) -> list[str]:
    replies = detail.get("reply") if isinstance(detail.get("reply"), list) else []
    return [_clean_text(entry.get("reply_text")) for entry in replies if isinstance(entry, dict)]


def _yunda_reply(session: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Reply as ``query/reply.html`` 保存 does, after reading the detail; then read the reply back."""
    from shared.problem_reply_rules import ReplyRuleError, validate_yunda_reply

    item = _safe_business_item(params)
    payload = _safe_payload(params)
    external_id = _require_external_id(item, platform="yunda")
    detail = _yunda_problem_detail(session, external_id)
    _guard_automatic_reply("yunda", item, payload, detail)
    try:
        data = validate_yunda_reply(detail, payload)
    except ReplyRuleError as exc:
        raise CustomerServiceProblemError("REPLY_RULE_REJECTED", str(exc)) from None
    before = _yunda_reply_texts(detail).count(data["reply_text"])
    from shared.original_page_attachments import AttachmentError, attachments, yunda_file_arr

    try:
        data["file_arr"] = yunda_file_arr(attachments(payload.get("attachments"), "yunda", "problem_reply"))
    except AttachmentError as exc:
        raise CustomerServiceProblemError("REPLY_RULE_REJECTED", str(exc)) from None
    result = _yunda_post_json(
        session,
        YUNDA_QUERY_REPLY_URL,
        data,
        referer=f"{YUNDA_PUBLIC_ROOT}/query/reply.html?prob_main_id={external_id}",
        label="回复",
        preserve_empty=True,
    )
    if not isinstance(result, dict) or result.get("info") not in (True, 1, "1"):
        message = _clean_text(result.get("msg") if isinstance(result, dict) else "") or "保存失败"
        raise CustomerServiceProblemError("SOURCE_REPLY_FAILED", f"韵达回复失败：{message}")
    after = _yunda_reply_texts(_yunda_problem_detail(session, external_id)).count(data["reply_text"])
    if after <= before:
        raise CustomerServiceProblemError("WRITE_OUTCOME_UNKNOWN", "韵达回复已提交，但读回详情里没有这条回复，请到原系统核对，不要重复回复。")
    return {"ok": True, "external_id": external_id, "result": _safe_json(result), "verified": True}


def _yunda_issue_snapshot(session, waybill, first):
    """The issue form's ship_no is a write field. Its exact list filter is shipNo[]."""
    from agent.tms_runtime.yunda_number_filter import PUBLISHED

    result = _yunda_post_json(session, YUNDA_ISSUE_LIST_URL, PUBLISHED.payload(waybill),
                              referer=f"{YUNDA_PUBLIC_ROOT}/issue/index.html", label="已发布问题件")
    try:
        rows, total = _checked_yunda_problem_list(result)
        matching = PUBLISHED.select(rows, total, waybill, first.isoformat(), _yunda_issue_today().isoformat())
        return {str(row["prob_main_id"]): row for row in matching}
    except (ValueError, TypeError):
        raise CustomerServiceProblemError("SOURCE_DATA_INVALID", "无法核实韵达该运单的已有登记记录。") from None


def _matches_yunda_publication(detail, payload, identity, images):
    external_id = _clean_text(detail.get("prob_main_id"))
    if (not external_id or _clean_text(detail.get("ship_no")) != payload["ship_no"]
            or _clean_text(detail.get("prob_type_id")) != payload["classes_type"]
            or _clean_text(detail.get("site_id")) != identity["orgName"]
            or _clean_text(detail.get("prob_text")) != payload["prob_text"]):
        return False
    sites, files = detail.get("site"), detail.get("attachment")
    if not isinstance(sites, list) or not isinstance(files, list):
        return False
    if any(not isinstance(row, dict) or _clean_text(row.get("problem_main_id")) != external_id for row in sites):
        return False
    if sorted(_clean_text(row.get("site_id")) for row in sites) != sorted(payload["site_id"]):
        return False
    if any(not isinstance(row, dict) or _clean_text(row.get("prob_main_id")) != external_id
           or row.get("problem_reply_id") is not None or _clean_text(row.get("is_image")) != "1" for row in files):
        return False
    actual = [(_clean_text(r.get("attachment_path")), _clean_text(r.get("new_name")), _clean_text(r.get("old_name")))
              for r in files]
    expected = [(r["file_path"], r["new_name"], r["old_name"]) for r in images]
    return sorted(actual) == sorted(expected)


def _yunda_publish(session: Any, params: dict[str, Any]) -> dict[str, Any]:
    from agent.tms_runtime.yunda_business_identity import read_yunda_business_identity
    from shared.original_page_attachments import yunda_file_arr

    payload = _safe_payload(params)
    sites = payload.get("site_id")
    required = ("ship_no", "classes_type", "prob_text")
    if (not set(payload) <= {*required, "site_id", "attachments"}
            or not all(isinstance(payload.get(k), str) and payload[k].strip() == payload[k] and payload[k]
                       for k in required)
            or not re.fullmatch(r"(?:[0-9]{9}|[0-9]{12})", payload["ship_no"])
            or not re.fullmatch(r"[1-9][0-9]{0,8}", payload["classes_type"])
            or len(payload["prob_text"].encode("utf-16-le")) > 1000
            or not isinstance(sites, list) or not 1 <= len(sites) <= 3
            or not all(isinstance(v, str) and re.fullmatch(r"[1-9][0-9]{0,11}", v) for v in sites)
            or len(sites) != len(set(sites))):
        raise CustomerServiceProblemError("MISSING_REQUIRED_FIELDS", "请核对韵达单号、类型编码、内容和通知网点。")
    if payload["classes_type"] in {"570", "572"}:
        raise CustomerServiceProblemError("EXTRA_FIELDS_REQUIRED", "此类问题件还需填写原站专用字段，请到原站核对。")
    try:
        images = checked_attachments(payload.get("attachments"), "yunda", "problem_publish")
    except AttachmentError as error:
        raise CustomerServiceProblemError("ATTACHMENT_REJECTED", str(error)) from None
    identity = read_yunda_business_identity(session, with_org_name=True)
    first = _yunda_issue_today() - dt.timedelta(days=1)
    before = _yunda_issue_snapshot(session, payload["ship_no"], first)
    if any(_clean_text(row.get("prob_text")) == payload["prob_text"] for row in before.values()):
        raise CustomerServiceProblemError("DUPLICATE_PUBLICATION", "该单近期已有相同内容的登记，未重复发布。")
    # Match jQuery's normal form serialization. Never accept a caller-supplied file_arr or a URL.
    data = {key: payload[key] for key in required}
    data["site_id[]"] = sites
    for i, entry in enumerate(yunda_file_arr(images)):
        for k, value in entry.items():
            data[f"file_arr[{i}][{k}]"] = value
    if read_yunda_business_identity(session, with_org_name=True) != identity:
        raise CustomerServiceProblemError("ACCOUNT_PLATFORM_MISMATCH", "提交前登录网点变化，请重新核对。")
    try:
        saved = session.post(YUNDA_ISSUE_SAVE_URL, data=data, timeout=30, allow_redirects=False,
                             headers=_yunda_headers(f"{YUNDA_PUBLIC_ROOT}/issue/index.html"))
        ack = saved.json() if saved.status_code == 200 else None
        if (not isinstance(ack, dict) or str(ack.get("success")).lower() == "false"
                or _clean_text(ack.get("info")) != "1"):
            raise ValueError
        after = _yunda_issue_snapshot(session, payload["ship_no"], first)
        new_id, = after.keys() - before.keys()
        detail = _yunda_problem_detail(session, new_id)
        if (str(detail.get("success")).lower() == "false" or _clean_text(detail.get("prob_main_id")) != new_id
                or not _matches_yunda_publication(detail, payload, identity, images)
                or read_yunda_business_identity(session, with_org_name=True) != identity):
            raise ValueError
    except Exception:
        raise CustomerServiceProblemError(
            "WRITE_OUTCOME_UNKNOWN", "韵达登记或附件回读未通过，请到问题件发布页核对，勿重复提交。"
        ) from None
    return {"ok": True, "external_id": new_id, "verified": True,
            "result": {"success": True, "verified_images": len(images)}}


def _upload_yunda_attachment(session: Any, params: dict[str, Any]) -> dict[str, Any]:
    payload = _safe_payload(params)
    file_path = _clean_text(payload.get("file_path") or params.get("file_path"))
    if not file_path:
        raise CustomerServiceProblemError("MISSING_FILE", "缺少上传文件路径。")
    path = Path(file_path)
    if not path.exists() or not path.is_file():
        raise CustomerServiceProblemError("FILE_NOT_FOUND", f"上传文件不存在：{path}")
    from shared.original_page_attachments import STAGED_PURPOSES

    if _clean_text(payload.get("purpose")) in STAGED_PURPOSES:
        # 快运工单回复、调拨件异常图片随处理动作一起提交给原平台：这里只暂存（original_page_processing.stage_file）。
        from agent.tms_runtime.scripts.original_page_processing import stage_file

        try:
            attachment = stage_file(path, _clean_text(payload.get("file_name")) or path.name)
        finally:
            if _bool_param(payload.get("delete_after_upload"), default=True):
                path.unlink(missing_ok=True)
        return {"ok": True, "result": {"staged": True}, "attachment": attachment}
    publish = _clean_text(payload.get("purpose")) == "problem_publish"
    filename = _clean_text(payload.get("file_name")) if publish else path.name
    mime_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    if publish:
        try:
            check_upload("yunda", "problem_publish", filename, path.stat().st_size)
            with path.open("rb") as source:
                if _sniff_image_content_type(source.read(24)) != problem_image_type(filename):
                    raise AttachmentError("图片内容与扩展名不一致。")
        except AttachmentError as error:
            if _bool_param(payload.get("delete_after_upload"), default=True):
                path.unlink(missing_ok=True)
            raise CustomerServiceProblemError("ATTACHMENT_REJECTED", str(error)) from None
    try:
        with path.open("rb") as handle:
            response = session.post(
                YUNDA_UPLOAD_URL,
                files={"file": (filename, handle, mime_type)},
                **({"allow_redirects": False} if publish else {}),
                headers=_yunda_headers(f"{YUNDA_PUBLIC_ROOT}/issue/index.html"),
                timeout=60,
            )
        body = str(getattr(response, "text", "") or "")
        _raise_if_yunda_auth_required(response, body)
        if hasattr(response, "raise_for_status"):
            response.raise_for_status()
        try:
            result = response.json()
        except Exception:
            if publish:
                raise ValueError from None
            result = {"raw": body[:500]}
    except Exception:
        if publish:
            raise CustomerServiceProblemError(
                "WRITE_OUTCOME_UNKNOWN", "未确认韵达图片上传结果，请在原站核对，勿重复上传。"
            ) from None
        raise
    finally:
        if _bool_param(payload.get("delete_after_upload"), default=True):
            try:
                path.unlink()
            except OSError:
                pass
    from shared.original_page_attachments import yunda_descriptor

    try:
        attachment = yunda_descriptor(result)
        if publish:
            if attachment["old_name"] != filename:
                raise AttachmentError("原站图片名称与上传名称不符，请核对。")
            checked_attachments([attachment], "yunda", "problem_publish")
    except AttachmentError as exc:
        if publish:
            raise CustomerServiceProblemError(
                "WRITE_OUTCOME_UNKNOWN", "不能确认韵达图片回执，请在原站核对，勿重复上传。"
            ) from None
        raise CustomerServiceProblemError("SOURCE_UPLOAD_FAILED", f"韵达附件上传失败：{exc}") from None
    return {"ok": True, "result": {"success": True} if publish else _safe_json(result), "attachment": attachment}


def _sniff_image_content_type(payload: bytes) -> str:
    if not payload:
        return ""
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if payload.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if payload.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if payload.startswith(b"BM"):
        return "image/bmp"
    if payload.startswith(b"RIFF") and payload[8:12] == b"WEBP":
        return "image/webp"
    return ""


def _looks_like_image(payload: bytes) -> bool:
    return bool(_sniff_image_content_type(payload))


def _normalize_attachment_source_url(platform: str, source_url: Any) -> str:
    raw = _clean_text(source_url).replace("&amp;", "&").replace("\\/", "/").replace("\\", "/")
    if not raw:
        raise CustomerServiceProblemError("MISSING_ATTACHMENT_URL", "附件图片地址为空。")
    if re.search(r"[\s\"'<>]", raw):
        raise CustomerServiceProblemError("INVALID_ATTACHMENT_URL", "附件图片地址格式无效。")
    if raw.startswith("//"):
        raw = f"https:{raw}"
    origin = RONGHUI_ORIGIN if platform == "ronghui" else YUNDA_ORIGIN
    if platform == "yunda" and (raw.startswith("/base/") or re.match(r"^(base|query|issue)/", raw, flags=re.I)):
        raw = urljoin(f"{YUNDA_PUBLIC_ROOT}/", raw.lstrip("/"))
    elif raw.startswith("/"):
        raw = urljoin(origin, raw)
    elif not re.match(r"^https?://", raw, flags=re.I):
        raw = urljoin(f"{origin}/", raw)

    parsed = urlparse(raw)
    allowed_host = urlparse(origin).netloc
    if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() != allowed_host.lower():
        raise CustomerServiceProblemError("INVALID_ATTACHMENT_URL", "附件图片地址不属于当前平台原站。")
    sensitive_keys = {key.lower() for key in parse_qs(parsed.query).keys()} & SENSITIVE_RESULT_KEYS
    if sensitive_keys:
        raise CustomerServiceProblemError("SENSITIVE_ATTACHMENT_URL", "附件图片地址包含登录态参数，已拒绝代理。")
    return raw


def _fetch_problem_attachment(session: Any, params: dict[str, Any]) -> dict[str, Any]:
    platform = _normalize_platform(params.get("platform"))
    payload = _safe_payload(params)
    source_url = _normalize_attachment_source_url(platform, payload.get("source_url") or params.get("source_url"))
    headers = {"Accept": "image/*,*/*", "User-Agent": "Mozilla/5.0"}
    headers["Referer"] = f"{YUNDA_PUBLIC_ROOT}/query/index.html" if platform == "yunda" else RONGHUI_INDEX_URL
    response = session.get(source_url, headers=headers, timeout=30)
    content_type = str((getattr(response, "headers", {}) or {}).get("Content-Type") or "").split(";", 1)[0].strip()
    body_text = ""
    try:
        body_text = str(getattr(response, "text", "") or "")
    except Exception:
        body_text = ""
    if platform == "yunda" and not content_type.startswith("image/"):
        _raise_if_yunda_auth_required(response, body_text)
    if hasattr(response, "raise_for_status"):
        response.raise_for_status()
    payload_bytes = bytes(getattr(response, "content", b"") or b"")
    if len(payload_bytes) > 10 * 1024 * 1024:
        raise CustomerServiceProblemError("ATTACHMENT_TOO_LARGE", "附件图片超过 10MB，已停止预览。")
    if not _looks_like_image(payload_bytes):
        raise CustomerServiceProblemError("INVALID_ATTACHMENT_CONTENT", "原站附件返回的不是图片内容。")
    # Ignore upstream MIME: only a raster type derived from magic bytes is
    # safe to return to Console.  SVG/XML is deliberately not supported.
    content_type = _sniff_image_content_type(payload_bytes)
    filename = Path(urlparse(source_url).path).name or "problem-attachment"
    return {
        "ok": True,
        "source_url": source_url,
        "content_type": content_type,
        "filename": filename,
        "body_base64": base64.b64encode(payload_bytes).decode("ascii"),
    }


def _dispatch_action(platform: str, action: str, session: Any, params: dict[str, Any], *, before_send=None) -> dict[str, Any]:
    if before_send is not None and action != "process":
        raise CustomerServiceProblemError("REPLY_RULE_REJECTED", "操作范围不匹配。")
    if action in {"process", "lookup"}:
        # 原页处理动作（工单、投诉、问题件转发等），规则在 shared/original_page_actions.py。
        from agent.tms_runtime.scripts import original_page_processing

        return original_page_processing.run(platform, action, session, params, before_send=before_send)
    if platform == "ronghui":
        if action == "query":
            return _ronghui_query(session, params)
        if action == "detail":
            return _ronghui_detail(session, params)
        if action == "reply":
            return _ronghui_reply(session, params)
        if action == "mark_read":
            return _ronghui_mark_read(session, params)
        if action == "publish":
            return _ronghui_publish(session, params)
        if action == "upload_attachment":
            return _upload_ronghui_attachment(session, params)
        if action == "fetch_attachment":
            return _fetch_problem_attachment(session, params)
    if platform == "yunda":
        if action == "query":
            return _yunda_query(session, params)
        if action == "detail":
            return _yunda_detail(session, params)
        if action == "reply":
            return _yunda_reply(session, params)
        if action == "mark_read":
            return _yunda_mark_read(session, params)
        if action == "publish":
            return _yunda_publish(session, params)
        if action == "upload_attachment":
            return _upload_yunda_attachment(session, params)
        if action == "fetch_attachment":
            return _fetch_problem_attachment(session, params)
    raise CustomerServiceProblemError("UNSUPPORTED_ACTION", f"不支持的客服问题件动作：{platform}/{action}")


def run_once(params: dict[str, Any] | None = None, *, before_send=None) -> dict[str, Any]:
    params = params if isinstance(params, dict) else {}
    platform = _normalize_platform(params.get("platform"))
    action = _clean_text(params.get("action") or "query").lower()
    if platform not in SUPPORTED_PLATFORMS:
        return _error_result("UNSUPPORTED_PLATFORM", f"不支持的平台：{params.get('platform')}", platform=platform, action=action)
    if action not in SUPPORTED_ACTIONS:
        return _error_result("UNSUPPORTED_ACTION", f"不支持的动作：{action}", platform=platform, action=action)
    try:
        session = _build_session(platform, params)
        if before_send is None:
            result = _dispatch_action(platform, action, session, params)
        else:
            result = _dispatch_action(platform, action, session, params, before_send=before_send)
        result.update(
            {
                "platform": platform,
                "action": action,
                "account_id": _clean_text(params.get("account_id")),
                "account_label": _clean_text(params.get("account_label")),
            }
        )
        return _safe_json(result)
    except TMSAuthStateError as exc:
        return _error_result(
            getattr(exc, "code", "AUTH_REQUIRED") or "AUTH_REQUIRED",
            str(exc) or "登录态已失效。",
            status="auth_required",
            platform=platform,
            action=action,
        )
    except CustomerServiceProblemError as exc:
        return _error_result(exc.code, str(exc), status=exc.status, platform=platform, action=action)
    except Exception as exc:
        return _error_result(type(exc).__name__, str(exc), platform=platform, action=action)
