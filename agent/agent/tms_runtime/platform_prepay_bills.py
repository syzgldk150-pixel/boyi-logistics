"""融辉/韵达预付款对账单：按平台原样即时读取（只读，不入库）。

2026-11-18 在 ECS 用真实登录态只读核实：

- 融辉“预付款管理 / 结算明细查询”（MiniUI 页面）。必须先打开菜单给出的 widget 页，
  再带 ``authenticationKey``/``pageId`` 请求头调用 ``/dataQuery/findPageByCallId``，否则平台回
  “非法的请求”。四个表格：余额 ``FIND_BALANCE_ACCOUNT_INFO``（accountDatagrid）、统计
  ``FIND_BALANCE_QRY_TJ_WST``（datagridTJ，汇总数据）、统计行双击 ``FIND_BALANCE_QRY_TJ_DETAIL``
  （datagridTJDetails，带该行 CENTER_NAME_CODE/SITE_NAME_CODE/BALANCE_TYPE）、明细查询
  ``FIND_BALANCE_QRY_WST_WITH_SITE``（datagrid）。日期口径 ``DATE_TYPE`` 为 BALANCE_DATE（结算日期）
  或 FINANCE_DATE（账单日期），区间放在 ``DATE`` 与同名口径字段。列标题与顺序取自当次页面。
- 韵达“快运预付款系统”（KY_YFK）的报表在 ky-appept 模板系统：GET ``export/logins`` 经 ky-sso
  OAuth 跳转建立会话；``financialSysAuthor/getAuth`` 给出 userId；列 ``selectDynamicFileds``；
  “交易明细及汇总查询”三个页签走 ``dynamicPcTabInterface/selectInterface``（三层 JSON 字符串，
  最长 31 天）；“分部预付款 / 账户余额(二级网点)”走 ``selectFiledsData``（下拉条件空值为一个空格）。
  下钻由列的 ``skipData`` 定义，取值来自所点行，与平台页面一致。

金额与其它字段原样返回（JSON 小数保留原文字符串），不换算、不汇总。统计查询另附 ``groups``：
每个统计行（中心、网点、结算类型）按平台“双击统计行”的明细接口读出的笔数（明细总条数 ``total``）与
最近结算日期（明细“结算日期”列的最大值，列取自当次页面“明细数据”表格的定义，与所选日期口径无关；
明细超过可读范围时为空并注明），金额仍以统计行原值为准。
"""

from __future__ import annotations

import base64
import datetime as dt
import html as html_lib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse, urlsplit
from zoneinfo import ZoneInfo

from agent.tms_runtime.mcp_contracts import BEST_BILL_KEYS, RONGHUI_BILL_KEYS, YUNDA_BILL_KEYS
from agent.tms_runtime.account_manager import get_account_manager
from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.direct_execution import call_blocking
from agent.tms_runtime.platform_waybill_print import RONGHUI_MENU_URL, RONGHUI_ORIGIN, _read_user_info, _walk_menu
from agent.tms_runtime.session_broker import get_session_broker
from agent.tms_runtime import yunda_branch_reports
from shared.finance.prepayment_detail import entry_key, movement
from shared.finance.yunda_source import BILL_ACTION
from shared.finance.platform_bills import (
    BEST_ACTIONS,
    DEFAULT_PAGE_SIZE,
    MAX_SPAN_DAYS,
    PAGE_SIZES,
    RONGHUI_ACTIONS,
    RONGHUI_DATE_TYPES,
    YUNDA_ACTIONS,
    YUNDA_FILTER_KEYS,
    YUNDA_WAYBILL_ACTION,
    YUNDA_WAYBILL_BATCH,
    bill_account_ids,
    valid_yunda_number,
)

CHINA_TZ = ZoneInfo("Asia/Shanghai")
DATE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}")
CODE_PATTERN = re.compile(r"[0-9A-Za-z_-]{1,30}")
MAX_PAGES = 20
# 统计查询每个结算类型最多读这么多页明细（每页 500 行）来求最近结算日；笔数始终取平台 total。
GROUP_DETAIL_PAGES = 6

RONGHUI_MENU = ("预付款管理", "结算明细查询")
RONGHUI_QUERY_URL = f"{RONGHUI_ORIGIN}/dataQuery/findPageByCallId"
# action -> (页面表格 id, 调用 id)
RONGHUI_GRIDS = {
    "balance": ("accountDatagrid", "FIND_BALANCE_ACCOUNT_INFO"),
    "summary": ("datagridTJ", "FIND_BALANCE_QRY_TJ_WST"),
    "summary_detail": ("datagridTJDetails", "FIND_BALANCE_QRY_TJ_DETAIL"),
    "detail": ("datagrid", "FIND_BALANCE_QRY_WST_WITH_SITE"),
}

YUNDA_APPEPT = "https://ky-appept.yunda56.com/export/"
YUNDA_APP_VALUE = "KY_YFK"
YUNDA_TRADE_MENU = "ac_trade_sum_query"
YUNDA_BRANCH_MENU = "account_amount_fb"
YUNDA_TRADE_TABS = {"summary": "ac_trade_sum_query", "daily": "ac_trade_sum_day", "detail": "ac_trade_detail_es"}
YUNDA_WAYBILL_MENU = "trade_bill_es"
YUNDA_MENU_PARAMS = {YUNDA_TRADE_MENU: {"initSearch": 1}, YUNDA_BRANCH_MENU: {"workType": "branch", "initSearch": 1},
                     YUNDA_WAYBILL_MENU: {"all": 1}, **yunda_branch_reports.MENU_PARAMS}
YUNDA_WAYBILL_FIELDS = {"shipment_id": "运单号", "serial_no": "交易流水", "trade_time": "交易时间",
                        "trade_type_name": "交易类型", "setlm_exp": "交易金额", "project_parent_name": "一级费用项目",
                        "project_sub_name": "二级费用项目"}
YUNDA_BRANCH_CONDITIONS = {"auth_type": " ", "branch_status": " ", "send_status": " ", "account_status": " ",
                           "account": "", "super_branch_code": "", "branch_code": ""}


class PlatformBillError(DirectBusinessError):
    pass


def _loads(text: str) -> Any:
    """Parse platform JSON keeping decimals as their original text."""
    return json.loads(text, parse_float=str)


def _now() -> str:
    return dt.datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")


# --------------------------------------------------------------------------- input


def _text(params: dict[str, Any], key: str, default: str = "") -> str:
    value = params.get(key, default)
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", f"对账单查询参数 {key} 无效。")
    return str(value).strip()


def _dates(params: dict[str, Any]) -> tuple[str, str]:
    start, end = _text(params, "start"), _text(params, "end")
    if not DATE_PATTERN.fullmatch(start) or not DATE_PATTERN.fullmatch(end):
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "请选择开始和结束日期。")
    try:
        first, last = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    except ValueError as exc:
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "日期无效。") from exc
    if last < first:
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "结束日期不能早于开始日期。")
    if (last - first).days + 1 > MAX_SPAN_DAYS:
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", f"平台一次最多查询 {MAX_SPAN_DAYS} 天，请缩短日期范围。")
    return start, end


def _paging(params: dict[str, Any]) -> tuple[int, int]:
    try:
        page = int(_text(params, "page", "1") or 1)
        size = int(_text(params, "page_size", str(DEFAULT_PAGE_SIZE)) or DEFAULT_PAGE_SIZE)
    except ValueError as exc:
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "页码无效。") from exc
    if not 1 <= page <= 10000 or size not in PAGE_SIZES:
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "页码或每页条数无效。")
    return page, size


def validate_query(params: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "对账单查询格式无效。")
    platform = _text(params, "platform")
    allowed_keys = {"ronghui": RONGHUI_BILL_KEYS, "yunda": YUNDA_BILL_KEYS, "best": BEST_BILL_KEYS}
    if platform not in allowed_keys:
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "平台无效。")
    if set(params) - allowed_keys[platform]:
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "对账单查询包含不支持的参数。")
    account_id = _text(params, "account_id")
    if account_id not in bill_account_ids(platform):
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "该账号不在对账单取数账号范围内。")
    action = _text(params, "action")
    query: dict[str, Any] = {"platform": platform, "account_id": account_id, "action": action}
    if platform == "best":
        if action not in BEST_ACTIONS:
            raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "百世对账单查询类型无效。")
        if action != "balance":
            query["start"], query["end"] = _dates(params)
        if action == "detail":
            query["page"], query["page_size"] = _paging(params)
        return query
    if platform == "ronghui":
        if action not in RONGHUI_ACTIONS:
            raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "融辉对账单查询类型无效。")
        if action != "balance":
            query["start"], query["end"] = _dates(params)
            date_type = _text(params, "date_type", "BALANCE_DATE")
            if date_type not in RONGHUI_DATE_TYPES:
                raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "日期口径无效。")
            query["date_type"] = date_type
        if action in ("summary_detail", "detail"):
            query["page"], query["page_size"] = _paging(params)
        if action == "summary_detail":
            center, site, kind = _text(params, "center_code"), _text(params, "site_code"), _text(params, "balance_type")
            if not CODE_PATTERN.fullmatch(center) or not CODE_PATTERN.fullmatch(site) or not 0 < len(kind) <= 60:
                raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "统计行的网点或结算类型无效。")
            query.update(center_code=center, site_code=site, balance_type=kind)
        return query
    if action == BILL_ACTION:
        try:
            return yunda_branch_reports.validate(params, query, _dates, _paging)
        except (TypeError, ValueError) as exc:
            raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "请核对韵达分部报表、账期和运单号。") from exc
    if action == YUNDA_WAYBILL_ACTION:
        numbers = params.get("waybills")
        if (set(params) != {"platform", "account_id", "action", "waybills"} or not isinstance(numbers, list)
                or not 1 <= len(numbers) <= YUNDA_WAYBILL_BATCH
                or not all(valid_yunda_number(n) for n in numbers)
                or len(set(numbers)) != len(numbers)):
            raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "请核对完整的韵达运单号。")
        return {**query, "waybills": numbers}
    if action not in YUNDA_ACTIONS or "waybills" in params:
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "韵达对账单查询类型无效。")
    query["page"], query["page_size"] = _paging(params)
    if action == "branches":
        return query
    query["start"], query["end"] = _dates(params)
    filters = params.get("filters") or {}
    if not isinstance(filters, dict) or set(filters) - YUNDA_FILTER_KEYS:
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "韵达查询条件无效。")
    clean: dict[str, str] = {}
    for key, value in filters.items():
        if value is None:
            continue
        if not isinstance(value, (str, int)) or isinstance(value, bool) or len(str(value)) > 100:
            raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", f"韵达查询条件 {key} 无效。")
        clean[key] = str(value)
    query["filters"] = clean
    return query


# --------------------------------------------------------------------------- Ronghui


def ronghui_widget(node):
    if (node.get("children") or not isinstance(node.get("url"), str) or not node["url"] or node.get("disabled")
            or node.get("hidden") or node.get("enable") is False or node.get("visible") is False):
        return None
    url = urljoin(RONGHUI_ORIGIN, node["url"])
    parsed = urlsplit(url)
    params = parse_qs(parsed.query, keep_blank_values=True)
    if (parsed.scheme != "https" or parsed.netloc != urlsplit(RONGHUI_ORIGIN).netloc
            or parsed.path != "/widget/home" or parsed.fragment
            or any(len(params.get(key, [])) != 1 or not params[key][0] for key in ("pageId", "authenticationKey"))):
        return None
    return {"url": url, "authentication_key": params["authenticationKey"][0], "page_id": params["pageId"][0]}


def _ronghui_page(session: Any, timeout_sec: int) -> dict[str, str]:
    response = session.get(RONGHUI_MENU_URL, headers={"X-Requested-With": "XMLHttpRequest"},
                           timeout=timeout_sec, allow_redirects=False)
    if response.status_code != 200:
        raise PlatformBillError("AUTH_REQUIRED", "融辉菜单未正常打开，请核对账号登录。")
    try:
        nodes = response.json().get("result", {}).get("data")
    except ValueError:
        nodes = None
    if not isinstance(nodes, list):
        raise PlatformBillError("AUTH_REQUIRED", "融辉账号登录已失效，请到“业务账号”重新登录。")
    pages = [page for node, path in _walk_menu(nodes) if path[-2:] == RONGHUI_MENU and (page := ronghui_widget(node))]
    if len(pages) != 1:
        raise PlatformBillError("PLATFORM_PAGE_UNAVAILABLE", "该融辉账号没有唯一的“预付款管理 / 结算明细查询”菜单。")
    page, = pages
    widget = session.get(page["url"], timeout=timeout_sec, allow_redirects=False)
    if widget.status_code != 200:
        raise PlatformBillError("PLATFORM_PAGE_UNAVAILABLE", "融辉“结算明细查询”页面未正常打开，请检查账号登录。")
    return {**page, "html": widget.text}


_TAG = re.compile(r"<div\b([^>]*)>")
_ATTR = re.compile(r'([A-Za-z_:-]+)="([^"]*)"')


def ronghui_columns(page_html: str, grid_id: str) -> list[dict[str, str]]:
    """Columns of one MiniUI datagrid exactly as the page declares them (visible ones, in order)."""
    start = page_html.find(f'id="{grid_id}"')
    if start < 0:
        raise PlatformBillError("PLATFORM_PAGE_CHANGED", "融辉“结算明细查询”页面已变化，需重新核对后才能读取。")
    stop = page_html.find('viewtype="', start)
    segment = page_html[start: stop if stop > start else len(page_html)]
    columns, seen = [], set()
    for tag in _TAG.finditer(segment):
        attrs = dict(_ATTR.findall(tag.group(1)))
        field, header = attrs.get("field", ""), html_lib.unescape(attrs.get("header", "")).strip()
        if not field or not header or attrs.get("visible") == "false" or field in seen:
            continue
        seen.add(field)
        columns.append({"field": field, "title": header})
    if not columns:
        raise PlatformBillError("PLATFORM_PAGE_CHANGED", "融辉“结算明细查询”页面已变化，需重新核对后才能读取。")
    return columns


def _ronghui_rows(session: Any, page: dict[str, str], call_id: str, form: dict[str, Any], timeout_sec: int) -> dict[str, Any]:
    headers = {"Accept": "application/json, text/javascript, */*; q=0.01", "X-Requested-With": "XMLHttpRequest",
               "Origin": RONGHUI_ORIGIN, "Referer": page["url"],
               "authenticationKey": page["authentication_key"], "pageId": page["page_id"]}
    # Two original report grids use different list endpoints. Never accept a caller-supplied URL.
    endpoint = {
        "FIND_BILL_DISP_NEW": RONGHUI_ORIGIN + "/billstock/findBillDispPage",
        "FIND_SITE_COME_DATA": RONGHUI_TYPE_LIST_URL + "?id=FIND_SITE_COME_DATA",
    }.get(call_id, f"{RONGHUI_QUERY_URL}?id={call_id}")
    response = session.post(endpoint, headers=headers, data=form, timeout=timeout_sec, allow_redirects=False)
    if getattr(response, "is_redirect", False):
        raise PlatformBillError("AUTH_REQUIRED", "融辉查询发生跳转，请核对账号登录状态。")
    response.raise_for_status()
    payload = _loads(response.text)
    if call_id == "FIND_SITE_COME_DATA" and isinstance(payload, list):
        # findAllByCallId returns the complete list, with no pagination metadata.
        start = form["pageIndex"] * form["pageSize"]
        return {"rows": payload[start:start + form["pageSize"]], "total": len(payload), "footer": {}}
    if not isinstance(payload, dict):
        raise ValueError("ronghui response is not an object")
    if payload.get("success") is False:
        reason = str(payload.get("message") or "").strip() or "未说明原因"
        raise PlatformBillError("PLATFORM_REJECTED", f"融辉拒绝了查询：{reason}")
    rows, total = payload.get("data"), payload.get("total")
    if not isinstance(rows, list) or not isinstance(total, int) or isinstance(total, bool):
        raise ValueError("ronghui response lacks data/total")
    info = payload.get("totalInfo") if isinstance(payload.get("totalInfo"), dict) else {}
    # totalInfo.COUNT 只是行数（已由 total 给出），其余键才是平台合计。
    return {"rows": rows, "total": total, "footer": {key: value for key, value in info.items() if key != "COUNT"}}


def _latest_date(rows: list[Any], field: str) -> str | None:
    dates = [str(row.get(field) or "")[:10] for row in rows if isinstance(row, dict)]
    dates = [item for item in dates if DATE_PATTERN.fullmatch(item)]
    return max(dates) if dates else None


SETTLEMENT_DATE_TITLE = "结算日期"


def ronghui_groups(session: Any, page: dict[str, str], rows: list[Any], form: dict[str, Any],
                   timeout_sec: int) -> list[dict[str, Any]]:
    """笔数（明细总条数）与最近结算日期 for each statistics row, read the way the page drills into it."""
    grid, call_id = RONGHUI_GRIDS["summary_detail"]
    fields = [column["field"] for column in ronghui_columns(page["html"], grid) if column["title"] == SETTLEMENT_DATE_TITLE]
    if len(fields) != 1:
        raise PlatformBillError("PLATFORM_PAGE_CHANGED", "融辉“明细数据”表格没有唯一的“结算日期”列，页面已变化，需重新核对。")
    date_field = fields[0]
    groups, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = (str(row.get("CENTER_NAME_CODE") or ""), str(row.get("SITE_NAME_CODE") or ""), str(row.get("BALANCE_TYPE") or ""))
        if key in seen or not key[2]:
            continue
        seen.add(key)
        detail_form = {**form, "CENTER_NAME_CODE": key[0], "SITE_NAME_CODE": key[1], "TURN_NAME_CODE": "", "BALANCE_TYPE": key[2]}
        read: list[Any] = []
        total = 0
        for index in range(GROUP_DETAIL_PAGES):
            part = _ronghui_rows(session, page, call_id, {**detail_form, "pageIndex": index, "pageSize": 500}, timeout_sec)
            read.extend(part["rows"])
            total = part["total"]
            if len(read) >= total or not part["rows"]:
                break
        complete = len(read) >= total
        groups.append({"center_code": key[0], "site_code": key[1], "balance_type": key[2], "count": total,
                       "latest_date": _latest_date(read, date_field) if complete else None,
                       "latest_note": "" if complete else "明细超过可读范围，未求最近结算日期"})
    return groups


# MiniUI sorts the rows in the browser. Two adjacent requests for 20 rows can
# repeat transactions and omit others even if total and the first page are unchanged.
_RH_GRID_SIZE = 2000


def _ronghui_detail(session, page, form, query, site, site_name, timeout_sec):
    date_type = query["date_type"]
    deadline = time.monotonic() + timeout_sec
    call = RONGHUI_GRIDS["detail"][1]
    entries = {}
    identities = set()

    def collect(first, last):
        span = json.dumps({"start": f"{first} 00:00:00", "end": f"{last} 23:59:59"})
        payload = {**form, "pageIndex": 0, "pageSize": _RH_GRID_SIZE, "DATE": span, date_type: span}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PlatformBillError("PLATFORM_UNREACHABLE", "融辉整表核对超时，请缩短日期范围。")
        block = _ronghui_rows(session, page, call, payload, remaining)
        total, rows = block["total"], block["rows"]
        if total < 0 or len(rows) != min(total, _RH_GRID_SIZE):
            raise ValueError("incomplete settlement entries")
        footer = block["footer"]
        if total > _RH_GRID_SIZE:
            start, end = dt.date.fromisoformat(first), dt.date.fromisoformat(last)
            if start == end:
                raise PlatformBillError("PLATFORM_DATA_TOO_LARGE", "融辉单日明细超出原站单页上限，无法核对完整流水。")
            # Disjoint, full calendar days only. Never concatenate unstable source pages.
            mid = start + dt.timedelta(days=(end - start).days // 2)
            del block, rows
            time.sleep(0.4)
            left, _ = collect(first, mid.isoformat())
            time.sleep(0.4)
            right, _ = collect((mid + dt.timedelta(days=1)).isoformat(), last)
            if left + right != total:
                raise ValueError("settlement count changed during query")
        else:
            for row in rows:
                if (not isinstance(row, dict) or str(row.get("SITE_NAME_CODE")) != site
                        or not site_name or row.get("SITE_NAME") != site_name):
                    raise PlatformBillError("ACCOUNT_PLATFORM_MISMATCH", "融辉明细网点与登录网点不一致。")
                stamp, number = entry_key("ronghui", row, first, last, date_type=date_type)
                movement("ronghui", row)
                row_id = row.get("ROW_ID")
                if (type(row_id) not in (int, str) or not str(row_id).strip() or str(row_id) in identities
                        or number in entries):
                    raise ValueError("invalid or repeated settlement transaction")
                identities.add(str(row_id))
                entries[number] = ((stamp, number), row)
        return total, footer

    total, footer = collect(query["start"], query["end"])
    page_no, size = query["page"], query["page_size"]
    offset = (page_no - 1) * size
    if offset and offset >= total:
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "页码超出本次明细范围，请从第一页重新查询。")
    ordered = sorted(entries.values(), key=lambda pair: pair[0], reverse=True)
    return [row for _, row in ordered[offset:offset + size]], total, footer


def ronghui_bills(session_profile: str, query: dict[str, Any], *, timeout_sec: int) -> dict[str, Any]:
    with get_session_broker(session_profile).open_capability_session("ronghui_home", validate=False) as session:
        return _read_ronghui_bills(session, query, timeout_sec)


def _read_ronghui_bills(session, query, timeout_sec):
    page = _ronghui_page(session, timeout_sec)
    info = _read_user_info(session)
    site_code, site_name = str(info.get("loginSiteCode") or ""), str(info.get("loginSiteName") or "")
    if not site_code:
        raise PlatformBillError("AUTH_REQUIRED", "融辉账号登录信息缺少网点编号，请到“业务账号”重新登录。")
    action = query["action"]
    grid_id, call_id = RONGHUI_GRIDS[action]
    if call_id not in page["html"]:
        raise PlatformBillError("PLATFORM_PAGE_CHANGED", "融辉“结算明细查询”页面已变化，需重新核对后才能读取。")
    columns = ronghui_columns(page["html"], grid_id)
    form: dict[str, Any] = {}
    if action == "balance":
        form = {"SITE_NAME_CODE": site_code}
    else:
        span = json.dumps({"start": f"{query['start']} 00:00:00", "end": f"{query['end']} 23:59:59"})
        form = {"DATE_TYPE": query["date_type"], "DATE": span, query["date_type"]: span}
        if action == "summary":
            form.update(CENTER_NAME_CODE="", SITE_NAME_CODE="", TURN_NAME_CODE="", BALANCE_TYPE="")
        elif action == "summary_detail":
            form.update(CENTER_NAME_CODE=query["center_code"], SITE_NAME_CODE=query["site_code"],
                        TURN_NAME_CODE="", BALANCE_TYPE=query["balance_type"])
        else:
            form.update(CODE="", SOURCE_TYPE="", CONFIRM_STATUS="", CONFIRM_STATUSNEW="", SITE_NAME_CODE=site_code)
    if action in ("balance", "summary"):
        # 统计与余额行数很少，一次读全（平台单页最多 500 行）。
        rows: list[Any] = []
        total, footer = 0, {}
        for index in range(MAX_PAGES):
            part = _ronghui_rows(session, page, call_id, {**form, "pageIndex": index, "pageSize": 500}, timeout_sec)
            rows.extend(part["rows"])
            total, footer = part["total"], part["footer"] or footer
            if len(rows) >= total or not part["rows"]:
                break
        if len(rows) < total:
            raise PlatformBillError("PLATFORM_DATA_TOO_LARGE", "融辉统计行数超出可读取范围，请缩短日期范围。")
        page_no, size = 1, max(len(rows), 1)
        if action == "summary":
            groups = ronghui_groups(session, page, rows, form, timeout_sec)
    elif action == "detail":
        page_no, size = query["page"], query["page_size"]
        rows, total, footer = _ronghui_detail(session, page, form, query, site_code, site_name, timeout_sec)
    else:
        page_no, size = query["page"], query["page_size"]
        part = _ronghui_rows(session, page, call_id, {**form, "pageIndex": page_no - 1, "pageSize": size}, timeout_sec)
        rows, total, footer = part["rows"], part["total"], part["footer"]
    current = _read_user_info(session)
    if str(current.get("loginSiteCode") or "") != site_code or str(current.get("loginSiteName") or "") != site_name:
        raise PlatformBillError("ACCOUNT_PLATFORM_MISMATCH", "融辉登录网点在查询期间发生变化，请重新核对。")
    result = {"site_code": site_code, "site_name": site_name, "columns": columns, "rows": rows,
              "total": total, "page": page_no, "page_size": size, "footer": footer}
    if action == "summary":
        result["groups"] = groups
    return result


# --------------------------------------------------------------------------- Yunda


class _Appept:
    def __init__(self, session: Any, menu_code: str, timeout_sec: int, application=YUNDA_APP_VALUE):
        self.session, self.menu_code, self.timeout = session, menu_code, timeout_sec
        param = base64.b64encode(json.dumps(YUNDA_MENU_PARAMS[menu_code], separators=(",", ":")).encode()).decode()
        response = session.get(f"{YUNDA_APPEPT}logins?templateCode={menu_code}"
                               f"&applicationCode=PCTab@SYS:{application}@PARAM:{param}", timeout=timeout_sec)
        landed = urlparse(response.url)
        if landed.netloc != "ky-appept.yunda56.com" or not landed.path.startswith("/export/public/"):
            raise PlatformBillError("AUTH_REQUIRED", "韵达账号登录已失效，请到“业务账号”重新登录。")
        self._bind(response.url)

    @classmethod
    def from_menu(cls, session, menu_code, page, timeout_sec):
        """Use the already validated account-menu landing without starting a second SSO chain."""
        address = urlparse(page.url)
        if (address.scheme, address.netloc, address.path) != ("https", "ky-appept.yunda56.com", "/export/public/index.html"):
            raise PlatformBillError("AUTH_REQUIRED", "韵达财务报表登录页未通过核对。")
        instance = cls.__new__(cls)
        instance.session, instance.menu_code, instance.timeout = session, menu_code, timeout_sec
        instance._bind(page.url)
        return instance

    def _bind(self, referer):
        self.headers = {"X-Requested-With": "XMLHttpRequest", "Referer": referer,
                        "Origin": "https://ky-appept.yunda56.com"}
        auth = self._payload(self.session.get(f"{YUNDA_APPEPT}author/financialSysAuthor/getAuth",
                                              headers=self.headers, timeout=self.timeout))
        data = _loads(auth) if isinstance(auth, str) else auth
        self.user_id = str((data or {}).get("username") or "") if isinstance(data, dict) else ""
        if not self.user_id:
            raise PlatformBillError("AUTH_REQUIRED", "韵达预付款系统未返回登录身份，请到“业务账号”重新登录。")

    @staticmethod
    def _payload(response: Any) -> Any:
        response.raise_for_status()
        body = _loads(response.text)
        if not isinstance(body, dict):
            raise ValueError("yunda response is not an object")
        if body.get("success") not in (True, "true"):
            reason = body.get("dataMap") if isinstance(body.get("dataMap"), str) else body.get("msg")
            raise PlatformBillError("PLATFORM_REJECTED", f"韵达拒绝了查询：{str(reason or '未说明原因').strip()}")
        return body.get("dataMap")

    def post(self, path: str, message: dict[str, Any]) -> Any:
        response = self.session.post(f"{YUNDA_APPEPT}{path}", headers=self.headers, timeout=self.timeout,
                                     files={"message": (None, json.dumps(message, ensure_ascii=False))})
        data = self._payload(response)
        return _loads(data) if isinstance(data, str) else data

    def columns(self, message: dict[str, Any]) -> list[dict[str, Any]]:
        data = self.post("author/dynamicPcTabBasic/selectDynamicFileds", message)
        if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
            raise ValueError("yunda columns missing")
        return yunda_columns(data["rows"])


def _skip_keys(column: dict[str, Any]) -> list[str]:
    skip = column.get("skipData")
    if isinstance(skip, str) and skip.strip():
        skip = _loads(skip)
    return [str(key) for key in skip] if isinstance(skip, dict) else []


def yunda_columns(rows: list[Any]) -> list[dict[str, Any]]:
    """Visible template columns in order; drill links keep the platform's target tab and parameter keys."""
    columns: list[dict[str, Any]] = []

    def add(item: dict[str, Any], prefix: str = "") -> None:
        children = [child for child in item.get("childList") or [] if isinstance(child, dict)]
        title = str(item.get("title") or "").strip()
        if children:
            for child in children:
                add(child, f"{prefix}{title}/")
            return
        field = str(item.get("field") or "")
        if not field or str(item.get("fieldHide")) == "1":
            return
        column: dict[str, Any] = {"field": field, "title": prefix + (title or field)}
        targets = item.get("skipTab")
        if isinstance(targets, str) and targets.strip():
            targets = _loads(targets)
        if str(item.get("skipFieldStatus")) == "1" and isinstance(targets, list) and targets:
            target = targets[0] if isinstance(targets[0], dict) else {}
            if target.get("skip_tab"):
                column["drill"] = {"tab": str(target["skip_tab"]), "keys": _skip_keys(item)}
        columns.append(column)

    for item in rows:
        if isinstance(item, dict):
            add(item)
    if not columns:
        raise ValueError("yunda template has no columns")
    return columns


def _yunda_table(data: Any) -> dict[str, Any]:
    """``selectInterface``: {"rows": "<{success, dataMap: '<{total, footer, rows}>'}>"}."""
    inner = data.get("rows") if isinstance(data, dict) else None
    inner = _loads(inner) if isinstance(inner, str) else inner
    if not isinstance(inner, dict):
        raise ValueError("yunda interface response missing")
    if inner.get("success") not in (True, "true"):
        reason = inner.get("dataMap") if isinstance(inner.get("dataMap"), str) else inner.get("msg")
        raise PlatformBillError("PLATFORM_REJECTED", f"韵达拒绝了查询：{str(reason or '未说明原因').strip()}")
    table = inner.get("dataMap")
    table = _loads(table) if isinstance(table, str) else table
    return _checked_table(table)


def _checked_table(table: Any) -> dict[str, Any]:
    if not isinstance(table, dict) or not isinstance(table.get("rows"), list):
        raise ValueError("yunda table missing rows")
    total = table.get("total")
    if isinstance(total, str) and total.isdigit():
        total = int(total)
    if not isinstance(total, int) or isinstance(total, bool):
        raise ValueError("yunda table missing total")
    footer = table.get("footer")
    return {"rows": table["rows"], "total": total, "footer": footer if isinstance(footer, list) else []}


def _yunda_waybill_bills(session, numbers: list[str], timeout_sec: int) -> dict[str, Any]:
    """Read the whole selection. A wallet transaction may pay for many different waybills."""
    menu = YUNDA_WAYBILL_MENU
    deadline = time.monotonic() + timeout_sec
    app = _Appept(session, menu, timeout_sec)
    day = _now()[:10]
    size = 500
    base = {"menu_code": menu, "template_code": menu, "userId": app.user_id, "APPVALUE": YUNDA_APP_VALUE,
            "model_code_name": "", "interface_skip": 1, "rows": size, "page": 1, "wayBill": ",".join(numbers),
            "queryType": "1", "timeType": "1", "start_time": day + " 00:00:00", "endTime": day + " 23:59:59",
            "super_branch": "", "branch": "", "project_id": "", "projectIdText": "", "project_er": "",
            "projectErText": "", "remark_info": "", "data_source": " ", "tradeType": " ", **YUNDA_MENU_PARAMS[menu]}
    columns = app.columns(base)
    for key, title in YUNDA_WAYBILL_FIELDS.items():
        if [c["title"] for c in columns if c["field"] == key] != [title]:
            raise ValueError("yunda waybill detail columns changed")
    result, seen, accounts = [], set(), set()
    total = None
    for page in range(1, 41):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PlatformBillError("PLATFORM_UNREACHABLE", "韵达逐票查询超时，请稍后重新拉取。")
        app.timeout = remaining
        table = _yunda_table(app.post("author/dynamicPcTabInterface/selectInterface", {
            "menu_code": menu, "tab_code": menu, "APPVALUE": YUNDA_APP_VALUE, "userId": app.user_id,
            "interface_skip": 1, "message": json.dumps({**base, "page": page}, ensure_ascii=False)}))
        if total is None:
            total = table["total"]
        if (not 0 <= total <= 40 * size or total != table["total"]
                or len(table["rows"]) != min(size, total - len(result))):
            raise ValueError("inconsistent yunda waybill pagination")
        for row in table["rows"]:
            if not isinstance(row, dict) or row.get("shipment_id") not in numbers:
                raise ValueError("unrequested yunda waybill")
            account = row.get("account")
            serial = row.get("serial_no")
            if not isinstance(account, str) or not account.strip() or not isinstance(serial, str) or not serial:
                raise ValueError("missing wallet or transaction identity")
            accounts.add(account)
            key = (serial, row["shipment_id"])
            if key in seen or len(accounts) != 1:
                raise ValueError("ambiguous yunda waybill transaction")
            seen.add(key)
            # Never expose the account name, other customers, or the repeated group trade_amount.
            result.append({k: row.get(k) for k in YUNDA_WAYBILL_FIELDS})
        if len(result) == total:
            return {"rows": result, "total": total, "waybills": numbers}
    raise ValueError("incomplete yunda waybill detail")


def yunda_bills(session_profile: str, query: dict[str, Any], *, timeout_sec: int) -> dict[str, Any]:
    session = get_session_broker(session_profile).open_capability_session("yunda_inms", validate=False)
    if query["action"] == BILL_ACTION:
        with closing(session):
            menu, _, application = yunda_branch_reports.REPORT[query["report"]]
            app = _Appept(session, menu, timeout_sec, application)
            return yunda_branch_reports.read(app, query, interface=_yunda_table, basic=_checked_table)
    if query["action"] == YUNDA_WAYBILL_ACTION:
        with closing(session):
            return _yunda_waybill_bills(session, query["waybills"], timeout_sec)
    action, page, size = query["action"], query["page"], query["page_size"]
    if action == "branches":
        app = _Appept(session, YUNDA_BRANCH_MENU, timeout_sec)
        message = {"menu_code": YUNDA_BRANCH_MENU, "template_code": YUNDA_BRANCH_MENU, "userId": app.user_id,
                   "APPVALUE": YUNDA_APP_VALUE, "model_code_name": "", "interface_skip": 0, "page": page, "rows": size,
                   **YUNDA_BRANCH_CONDITIONS, **YUNDA_MENU_PARAMS[YUNDA_BRANCH_MENU]}
        columns = app.columns(message)
        table = _checked_table(app.post("author/dynamicPcTabBasic/selectFiledsData", message))
    else:
        app = _Appept(session, YUNDA_TRADE_MENU, timeout_sec)
        tab = YUNDA_TRADE_TABS[action]
        message = {"menu_code": YUNDA_TRADE_MENU, "template_code": tab, "userId": app.user_id,
                   "APPVALUE": YUNDA_APP_VALUE, "model_code_name": "", "interface_skip": 1, "page": page, "rows": size,
                   "start_time": query["start"], "end_time": query["end"], **query["filters"], "initSearch": 1}
        columns = app.columns(message)
        table = _yunda_table(app.post("author/dynamicPcTabInterface/selectInterface", {
            "menu_code": YUNDA_TRADE_MENU, "tab_code": tab, "APPVALUE": YUNDA_APP_VALUE, "userId": app.user_id,
            "interface_skip": 1, "message": json.dumps(message, ensure_ascii=False)}))
    return {"user_id": app.user_id, "columns": columns, "rows": table["rows"], "total": table["total"],
            "page": page, "page_size": size, "footer": table["footer"]}


# --------------------------------------------------------------------------- 派件账单


# 原站按运单查询每批上限 2000 单，每页 500 行。每批沿用分页保护，读不全则整次失败。
SETTLEMENT_CODE_BATCH = 2000
SETTLEMENT_MAX_PAGES = 40


def ronghui_settlement_rows(session_profile: str, codes: list[str], *, timeout_sec: int) -> dict[str, Any]:
    """按运单号读大祥 S 站全部结算明细，批次共用同一页面，不传日期条件。"""
    from shared.finance.delivery_bills import STATION_NAME, parse_codes
    from shared.finance.errors import FinanceValidationError

    # 到货表筛出的单量不受上传文件大小限制，先全局去重再分批。
    try:
        wanted_codes = parse_codes(codes, max_codes=None)
    except FinanceValidationError as exc:
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "派件账单运单号无效。") from exc
    if not wanted_codes or any(not isinstance(code, str) or not code.strip() for code in codes):
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "派件账单运单号不能为空。")
    session = get_session_broker(session_profile).open_capability_session("ronghui_home", validate=False)
    page = _ronghui_page(session, timeout_sec)
    info = _read_user_info(session)
    site_code = str(info.get("loginSiteCode") or "")
    if str(info.get("loginSiteName") or "").strip() != STATION_NAME:
        raise PlatformBillError("PLATFORM_DATA_INVALID", "融辉当前登录网点不是邵阳大祥S站，请核对业务账号。")
    if not site_code:
        raise PlatformBillError("AUTH_REQUIRED", "融辉账号登录信息缺少网点编号，请到“业务账号”重新登录。")
    grid_id, call_id = RONGHUI_GRIDS["detail"]
    if call_id not in page["html"]:
        raise PlatformBillError("PLATFORM_PAGE_CHANGED", "融辉“结算明细查询”页面已变化，需重新核对后才能读取。")
    fields = {column["field"] for column in ronghui_columns(page["html"], grid_id)}
    needed = {"BILL_CODE", "BALANCE_TYPE", "BALANCE_CUR_MONEY_TEXT", "BALANCE_DATE", "SETTLEMENT_WEIGHT", "PIECE_NUMBER"}
    if not needed <= fields:
        raise PlatformBillError("PLATFORM_PAGE_CHANGED", "融辉“结算明细查询”缺少运单编号、结算类型、金额等列，页面已变化，需重新核对。")
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for pos in range(0, len(wanted_codes), SETTLEMENT_CODE_BATCH):
        batch = wanted_codes[pos:pos + SETTLEMENT_CODE_BATCH]
        wanted = set(batch)
        form = {"searchOrderType": "BILL_CODE", "CODE": "\n".join(batch), "BILL_CODE": ",".join(batch),
                "SOURCE_TYPE": "", "CONFIRM_STATUS": "", "CONFIRM_STATUSNEW": "", "SITE_NAME_CODE": site_code}
        offset = len(rows)
        total = None
        for index in range(SETTLEMENT_MAX_PAGES):
            part = _ronghui_rows(session, page, call_id, {**form, "pageIndex": index, "pageSize": 500}, timeout_sec)
            if total is None:
                total = part["total"]
            if total != part["total"] or total < 0:
                raise PlatformBillError("PLATFORM_DATA_INVALID", "融辉结算明细总行数异常或已变化，请重新查询。")
            for row in part["rows"]:
                if (not isinstance(row, dict) or str(row.get("BILL_CODE") or "").strip().upper() not in wanted
                        or str(row.get("SITE_NAME_CODE") or "") != site_code):
                    raise PlatformBillError("PLATFORM_DATA_INVALID", "融辉结算明细返回的运单号或网点与查询不符。")
                order = str(row.get("BALANCE_ORDER") or "").strip()
                if not order or order in seen:
                    raise PlatformBillError("PLATFORM_DATA_INVALID", "融辉结算流水号缺失或重复，请重新查询。")
                seen.add(order)
                rows.append(row)
            if len(rows) - offset >= total or not part["rows"]:
                break
        if len(rows) - offset != total:
            raise PlatformBillError("PLATFORM_DATA_INVALID", "融辉结算明细与平台总行数不符，请重新查询。")
    return {"site_code": site_code, "site_name": str(info.get("loginSiteName") or ""), "rows": rows, "total": len(rows)}


# 原站“结算明细查询”页“结算类型”下拉的数据源（2026-12-06 线上核实：419 个类型，与结算明细的结算类型同名）。
RONGHUI_TYPE_LIST_CALL = "FIND_BALANCE_ADD_BAC_TYPE_WST"
RONGHUI_TYPE_LIST_URL = f"{RONGHUI_ORIGIN}/dataQuery/findAllByCallId"
BALANCE_TYPES_RECENT_DAYS = 92


def ronghui_balance_types(session_profile: str, start: str, end: str, *, timeout_sec: int) -> dict[str, Any]:
    """融辉结算类型（只读）：原站完整列表＋这段结算日期里本网点每个类型的合计金额（原站“结算统计”）。

    派送费规则勾选增值费时选对应的结算类型用：名字与结算明细一字不差；列表里有、但近期没结过钱的类型
    （如“付木架服务费”，拆托实际登记在“付其他费用”）要让人看得出来，所以同时给近期合计。
    """
    session = get_session_broker(session_profile).open_capability_session("ronghui_home", validate=False)
    page = _ronghui_page(session, timeout_sec)
    info = _read_user_info(session)
    site_code = str(info.get("loginSiteCode") or "")
    if not site_code:
        raise PlatformBillError("AUTH_REQUIRED", "融辉账号登录信息缺少网点编号，请到“业务账号”重新登录。")
    summary_call = RONGHUI_GRIDS["summary"][1]
    if RONGHUI_TYPE_LIST_CALL not in page["html"] or summary_call not in page["html"]:
        raise PlatformBillError("PLATFORM_PAGE_CHANGED", "融辉“结算明细查询”页面已变化，结算类型需重新核对后才能读取。")
    headers = {"Accept": "application/json, text/javascript, */*; q=0.01", "X-Requested-With": "XMLHttpRequest",
               "Origin": RONGHUI_ORIGIN, "Referer": page["url"],
               "authenticationKey": page["authentication_key"], "pageId": page["page_id"]}
    response = session.post(f"{RONGHUI_TYPE_LIST_URL}?id={RONGHUI_TYPE_LIST_CALL}", headers=headers, data={},
                            timeout=timeout_sec)
    response.raise_for_status()
    listed = _loads(response.text)
    if not isinstance(listed, list) or not listed or not all(isinstance(item, dict) and "BALANCE_TYPE" in item for item in listed):
        raise ValueError("ronghui balance type list is not a list of types")
    # 原站个别类型名前后带空格（如“ 付代取件服务费”），与结算明细一样去掉前后空格再比对。
    types = list(dict.fromkeys(str(item.get("BALANCE_TYPE") or "").strip() for item in listed))
    types = [kind for kind in types if kind]
    span = json.dumps({"start": f"{start} 00:00:00", "end": f"{end} 23:59:59"})
    form = {"DATE_TYPE": "BALANCE_DATE", "DATE": span, "BALANCE_DATE": span,
            "CENTER_NAME_CODE": "", "SITE_NAME_CODE": "", "TURN_NAME_CODE": "", "BALANCE_TYPE": ""}
    part = _ronghui_rows(session, page, summary_call, {**form, "pageIndex": 0, "pageSize": 500}, timeout_sec)
    if part["total"] > len(part["rows"]):
        raise PlatformBillError("PLATFORM_DATA_TOO_LARGE", "融辉结算统计行数超出可读取范围。")
    recent: dict[str, Decimal] = {}
    for row in part["rows"]:
        if not isinstance(row, dict) or "BALANCE_TYPE" not in row or "BALANCE_CUR_MONEY" not in row:
            raise ValueError("ronghui summary row lacks type/amount")
        if str(row.get("SITE_NAME_CODE") or site_code) != site_code:
            continue
        kind = str(row.get("BALANCE_TYPE") or "").strip()
        try:
            amount = Decimal(str(row.get("BALANCE_CUR_MONEY") or "0"))
        except InvalidOperation:
            raise ValueError("ronghui summary amount is not a number") from None
        if kind and amount.is_finite():
            recent[kind] = recent.get(kind, Decimal("0")) + amount
    for kind in recent:
        if kind not in types:
            types.append(kind)
    return {"types": types, "recent": {kind: format(amount, "f") for kind, amount in recent.items()},
            "recent_start": start, "recent_end": end}


async def delivery_bill_balance_types_async(params: dict[str, Any], timeout_sec: int) -> dict[str, Any]:
    """只读业务接口 ``delivery-bill-balance-types``：大祥S站账号读融辉结算类型列表与最近三个月各类型合计。"""
    from shared.finance.delivery_bills import SETTLEMENT_ACCOUNT_ID

    if not isinstance(params, dict) or set(params) != {"account_id"} or params.get("account_id") != SETTLEMENT_ACCOUNT_ID:
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "融辉结算类型查询参数无效。")
    read_timeout = min(int(timeout_sec), 40)
    today = dt.datetime.now(CHINA_TZ).date()
    start = (today - dt.timedelta(days=BALANCE_TYPES_RECENT_DAYS)).isoformat()

    def read() -> dict[str, Any]:
        profile = _platform_call("ronghui", lambda: _session_profile("ronghui", SETTLEMENT_ACCOUNT_ID))
        result = _platform_call("ronghui", lambda: ronghui_balance_types(
            profile, start, today.isoformat(), timeout_sec=read_timeout))
        return {**result, "fetched_at": _now()}

    return await call_blocking(read, timeout_sec=timeout_sec)


def _delivery_methods(profile: str, site_code: str, codes: list[str], deadline: float) -> dict[str, dict[str, str]]:
    """核对缺到货记录或原免派费单的当前配送方式。每个线程独立使用同一网点的会话，不解密客户信息。"""
    import requests

    from agent.tms_runtime.scripts import ronghui_tms_tracking as tracking
    from shared.finance.delivery_bills import STATION_NAME

    def read_group(group: list[str]) -> dict[str, dict[str, str]]:
        with get_session_broker(profile).open_capability_session("ronghui_home", validate=False) as session:
            return read_methods(session, group)

    def read_methods(session: requests.Session, group: list[str]) -> dict[str, dict[str, str]]:
        results = {}
        info = _read_user_info(session)
        if str(info.get("loginSiteCode") or "") != site_code or str(info.get("loginSiteName") or "").strip() != STATION_NAME:
            raise PlatformBillError("PLATFORM_DATA_INVALID", "读取配送方式时登录网点发生变化，请重新查询。")
        headers = tracking._tracking_page_headers(RONGHUI_ORIGIN + "/widget/home")
        for code in group:
            remaining = deadline - time.monotonic()
            if remaining < 1:
                results[code] = {"error": "补查配送方式超时，请分批重试。"}
                continue
            try:
                response = session.post(tracking.BILL_DETAIL_URL, data={"billCode": code}, headers=headers,
                                        allow_redirects=False, timeout=min(remaining, 12))
                response.raise_for_status()
                payload = response.json()
                data = payload.get("result") if isinstance(payload, dict) and payload.get("success") is True else None
                rows = data.get("data") if isinstance(data, dict) else None
                if not isinstance(rows, list):
                    raise ValueError("invalid waybill response")
            except (requests.RequestException, ValueError):
                results[code] = {"error": "融辉运单详情查询失败，请重试。"}
                continue
            if len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("BILL_CODE") != code:
                results[code] = {"error": "融辉未返回唯一匹配的运单，请核对配送方式。"}
                continue
            method = rows[0].get("DISPATCH_MODE")
            if not isinstance(method, str) or not method.strip():
                results[code] = {"error": "融辉运单详情缺少配送方式，请核对。"}
                continue
            results[code] = {"delivery_method": method.strip()}
        return results

    if not codes:
        return {}
    if len(codes) == 1:
        return read_group(codes)
    workers = min(4, len(codes))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        groups = pool.map(read_group, (codes[i::workers] for i in range(workers)))
        return {code: result for group in groups for code, result in group.items()}


async def delivery_bill_settlements_async(params: dict[str, Any], timeout_sec: int) -> dict[str, Any]:
    """派件账单只允许大祥 S 站，按单号读取，禁止日期查询或空单号查询。"""
    from shared.finance.delivery_bills import DELIVERY_FEE_TYPE, SETTLEMENT_ACCOUNT_ID, parse_codes
    from shared.finance.errors import FinanceValidationError

    if not isinstance(params, dict) or set(params) - {"method_check_codes"} != {"account_id", "codes"} \
            or params.get("account_id") != SETTLEMENT_ACCOUNT_ID:
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "派件账单结算明细查询参数无效。")
    try:
        checks = parse_codes(params.get("method_check_codes"), max_codes=None) or []
        if checks and not set(checks).issubset(parse_codes(params["codes"], max_codes=None) or []):
            raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "补查配送方式的单号超出查询范围。")
    except FinanceValidationError as exc:
        raise PlatformBillError("INVALID_PLATFORM_BILL_QUERY", "补查配送方式的单号无效。") from exc
    deadline = time.monotonic() + timeout_sec - 1

    def read() -> dict[str, Any]:
        profile = _platform_call("ronghui", lambda: _session_profile("ronghui", SETTLEMENT_ACCOUNT_ID))
        part = _platform_call("ronghui", lambda: ronghui_settlement_rows(
            profile, params["codes"], timeout_sec=min(int(timeout_sec), 40)))
        if checks:
            paid = {str(row["BILL_CODE"]).strip().upper() for row in part["rows"]
                    if str(row.get("BALANCE_TYPE") or "").strip() == DELIVERY_FEE_TYPE
                    and str(row.get("BL_DEL") or "").strip() in {"否", ""}}
            candidates = [code for code in checks if code in paid]
            part["delivery_methods"] = _platform_call("ronghui", lambda: _delivery_methods(
                profile, part["site_code"], candidates, deadline))
        return {"account_id": SETTLEMENT_ACCOUNT_ID, **part, "fetched_at": _now()}

    return await call_blocking(read, timeout_sec=timeout_sec)


# --------------------------------------------------------------------------- business entry


def _platform_call(platform: str, action):
    import requests

    from agent.tms_runtime.errors import TMSAuthStateError

    name = {"ronghui": "融辉", "yunda": "韵达", "best": "百世"}[platform]
    try:
        return action()
    except DirectBusinessError:
        raise
    except TMSAuthStateError as exc:
        raise PlatformBillError(exc.code, f"{name}账号登录状态不可用：{exc}") from exc
    except requests.RequestException as exc:
        raise PlatformBillError("PLATFORM_UNREACHABLE", f"{name}接口请求失败（{type(exc).__name__}），请稍后重试。") from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise PlatformBillError("PLATFORM_DATA_INVALID", f"{name}返回的数据格式与核实时不一致，请稍后重试或联系维护。") from exc


def _session_profile(platform: str, account_id: str) -> str:
    descriptor = get_account_manager().require_active_binding_descriptor(account_id)
    if descriptor["system"] != platform or not descriptor["session_profile"]:
        raise PlatformBillError("ACCOUNT_PLATFORM_MISMATCH", "对账单账号与平台不一致。")
    return descriptor["session_profile"]


async def platform_prepay_bills_async(params: dict[str, Any], timeout_sec: int) -> dict[str, Any]:
    query = validate_query(params)
    platform = query["platform"]
    read_timeout = min(int(timeout_sec), 40)

    def read() -> dict[str, Any]:
        profile = _platform_call(platform, lambda: _session_profile(platform, query["account_id"]))
        from agent.tms_runtime.best_prepay_bills import best_bills

        reader = {"ronghui": ronghui_bills, "yunda": yunda_bills, "best": best_bills}[platform]
        result = _platform_call(platform, lambda: reader(profile, query, timeout_sec=read_timeout))
        current = _platform_call(platform, lambda: _session_profile(platform, query["account_id"]))
        if current != profile:
            raise PlatformBillError("ACCOUNT_PLATFORM_MISMATCH", "查询期间业务账号绑定已变更，请重新核对。")
        return {"platform": platform, "account_id": query["account_id"], "action": query["action"],
                "fetched_at": _now(), **result}

    return await call_blocking(read, timeout_sec=timeout_sec)
