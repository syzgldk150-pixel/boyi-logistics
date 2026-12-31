"""Yunda's existing station quotations. No quote calculation, editing or approval."""
from __future__ import annotations

import json

from agent.tms_runtime.report_table import require, table, unique
from agent.tms_runtime.yunda_service_reports import ServiceReport

HOST = "ky-djjf.yunda56.com"
ORIGIN = "https://" + HOST
CALLBACK = "/kydjjf/sso/callback"
LANDING = "/kydjjf/"
RESOURCE = "kyfee_price_BRCH_DEVI_list"
LIST = ServiceReport("网点与分部定价（已有报价）", "财务管理/费用申请及分部调账&定价/网点与分部定价",
                     host=HOST, path=f"/kydjjf/ui/view/feeMaintain/{RESOURCE}.html")
ENTRY = ORIGIN + LIST.path + "?actionId=" + RESOURCE
_QUERY = "kyfee_site_main_s_searchData"
_SEARCH = "/actions/site_main/searchData.do"
_FIELDS = (
    ("audit_status_name", "审核状态"), ("quote_s_main_name", "报价名称"), ("c_item_name", "费用项目"),
    ("o_name", "所属网点"), ("quote_type", "报价类型"), ("service_type", "服务方式"),
    ("product_type", "产品类型"), ("reserve_7_type", "物品品类"), ("created_time", "创建时间"),
    ("minEndDate", "失效时间"), ("modified_time", "修改时间"), ("audit_time", "审核时间"),
)
_CONDITION = {"quote_s_main_name": "", "send_site_name": "", "dispatch_site_name": "",
              "start_date": "", "end_date": "", "search_type": "0", "citId": "", "auditStatus": ""}
_SIZE = 15


def _success(response):
    require(response.status_code == 200 and not response.is_redirect, code="PLATFORM_REJECTED")
    obj = json.loads(response.content.decode("utf-8-sig"), parse_float=str)
    require(isinstance(obj, dict) and type(obj.get("errorCode")) is int and obj["errorCode"] == 0
            and not obj.get("error") and obj.get("ok", True) is True and obj.get("success", True) is True
            and "code" not in obj, code="PLATFORM_REJECTED")
    return obj


def read(reader, page, query):
    require(page.url == ENTRY and "waybill_no" not in query and "date_from" not in query
            and "date_to" not in query, code="REPORT_NOT_ALLOWED")
    html = page.content.decode("utf-8-sig")
    require(all(marker in html for marker in
                ("网点与分部定价", "kyfee_site_main_list", RESOURCE, _QUERY, _SEARCH,
                 "audit_status_name", "o_name", "minEndDate", "search_type")),
            code="PLATFORM_PAGE_CHANGED")
    headers = {"Origin": ORIGIN, "Referer": ENTRY, "X-Requested-With": "XMLHttpRequest",
               "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"}
    # The menu can remain visible even after its own query button has been revoked.
    access = _success(reader.session.post(
        ORIGIN + "/kydjjf/actions/common/user/getResources.do", headers=headers,
        params={"actionId": "system_getResources", "resource_id": RESOURCE, "ssid": "null"},
        allow_redirects=False, timeout=reader.budget.remaining()))
    actions = access.get("data")
    require(isinstance(actions, list) and all(isinstance(d, dict) for d in actions)
            and access.get("msg") in (None, ""), code="PLATFORM_REJECTED")
    button = unique(d for d in actions if d.get("id") == _QUERY)
    require(button.get("name") == "查询" and button.get("url") == _SEARCH, code="REPORT_NOT_ALLOWED")

    result = _success(reader.session.post(
        ORIGIN + "/kydjjf" + _SEARCH, headers=headers, params={"actionId": _QUERY, "ssid": "null"},
        data={"search_condition": json.dumps(_CONDITION, separators=(",", ":")),
              "page": query["page"], "rows": _SIZE},
        allow_redirects=False, timeout=reader.budget.remaining()))
    require(result.get("msg") == "操作成功" and result.get("data") is None, code="PLATFORM_REJECTED")
    rows, total = result.get("rows"), result.get("total")
    require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows)
            and all(type(result.get(k)) is int for k in ("total", "total_pages", "page_count", "current_page"))
            and total >= 0 and result["current_page"] == query["page"] - 1 and result["page_count"] == len(rows)
            and result["total_pages"] == (total + _SIZE - 1) // _SIZE)
    require(all(row.get("o_name") == reader.scope["orgName"] for row in rows), code="ACCOUNT_PLATFORM_MISMATCH")
    for row in rows:
        require(row.get("returnSearchType") == _CONDITION["search_type"]
                and isinstance(row.get("quote_s_main_id"), str) and row["quote_s_main_id"].strip()
                and all(field in row for field, _ in _FIELDS) and row.get("quote_s_main_name"))
    require(len({row["quote_s_main_id"] for row in rows}) == len(rows))
    require(reader.identity() == reader.scope, code="AUTH_REQUIRED")
    return table(query, _FIELDS, rows, total, size=_SIZE)
