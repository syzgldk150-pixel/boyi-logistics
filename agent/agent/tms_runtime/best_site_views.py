"""Narrow BEST site views. Do not expose staff, contact, vehicle or address fields."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import re

from agent.tms_runtime.best_list_pages import _in_range
from agent.tms_runtime.best_prepay_bills import _json
from agent.tms_runtime.report_table import Report, require, table
from agent.tms_runtime.session_best_adapter import BEST_SITE_CALLBACK, BEST_SITE_PATH, _best_context, _site_scope


@dataclass(frozen=True, kw_only=True)
class SiteView(Report):
    path: str
    route: str


NETWORK = SiteView(
    name="网络表查询（本站）", menu="日常工具/信息查询/网络表查询", path="/tools/infoQuery/netListQuery",
    route="/ltlv5-war/web/site/siteWithSubSites",
)
DRIVERS = SiteView(
    name="司机管理（登记数）", menu="日常工具/网点派车/司机管理", path="/tools/siteDispatchCar/driverManagement",
    route="/ltlv5-war/web/siteDriverRequest/pageList",
)
TASKS = SiteView(
    name="派件任务单（返回条数）", menu="基础服务/派签/派件任务单", path="/baseService/signFor/dispatchCarQuery",
    route="/ltlv5-war/web/dispatchTask/searchDispatchTask", basis="任务创建日期（仅核对本次返回条数）",
)
DISPATCH_TASKS = SiteView(
    name="派件排车（任务返回条数）", menu="设置/考勤管理（老）/派件排车", path="/settings/attendManage/dispatchCarList",
    route=TASKS.route, basis="创建日期（原页截至次日零点，仅核对返回条数）",
)
VIEWS = (NETWORK, DRIVERS, TASKS, DISPATCH_TASKS)
COUNT_VIEWS = frozenset(s.name for s in (DRIVERS, TASKS, DISPATCH_TASKS))


def _network(reader):
    site_info = reader.request("GET", BEST_SITE_PATH, "/", _best_context, params={"jsonpCallback": BEST_SITE_CALLBACK})
    require(_site_scope(site_info, require_company=True) == reader.scope, code="AUTH_REQUIRED")
    site = site_info["siteVo"]
    name, code = site.get("name"), site.get("code")
    require(isinstance(name, str) and name.strip() and isinstance(code, str)
            and re.fullmatch(r"[A-Za-z0-9-]{1,30}", code), code="AUTH_REQUIRED")
    # The V5 search box resolves a name to an ID. Use only the current, verified ID.
    body = reader.request("POST", NETWORK.route, NETWORK.path, _json,
                          json={"siteId": str(reader.scope[0]), "fourCantonId": None})
    data = body.get("vo")
    require(isinstance(data, dict) and isinstance(data.get("site"), dict))
    row = data["site"]
    require(str(row.get("id")) == reader.scope[0] and row.get("code") == code and row.get("name") == name
            and site.get("parentSiteId") and str(row.get("parentId")) == str(site["parentSiteId"]),
            code="ACCOUNT_PLATFORM_MISMATCH")
    require(row.get("status") == "ENABLE" and row.get("siteAttr") == "JOIN", code="PLATFORM_PAGE_CHANGED")
    require(all(isinstance(row.get(k), str) and row[k].strip() for k in ("typeName", "parentName"))
            and type(row.get("parentDistance")) is int and row["parentDistance"] >= 0)
    leave = row.get("latestLeaveTime")
    require(isinstance(leave, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2} \d\d:\d\d:\d\d", leave))
    when = datetime.fromisoformat(leave).strftime("%H:%M")
    columns = (("name", "网点名称"), ("code", "网点编码"), ("status", "网点状态"), ("siteAttr", "加盟类型"),
               ("typeName", "网点类型"), ("latestLeaveTime", "接件最晚离岗时间"), ("parentName", "上级网点"),
               ("parentDistance", "距上级网点距离(米)"))
    return columns, {**row, "status": "在用", "siteAttr": "加盟", "latestLeaveTime": when}


def _drivers(reader):
    body = reader.request("POST", DRIVERS.route, DRIVERS.path, _json, json={"pageNumber": 1, "pageSize": 30})
    info = body.get("pageList")
    require(isinstance(info, dict))
    count, rows = info.get("count"), info.get("list")
    require(type(count) is int and count >= 0 and isinstance(rows, list) and len(rows) == min(30, count))
    page, size = info.get("currentPage"), info.get("pageSize")
    require(type(page) is type(size) is int and ((page, size) == (1, 30) or page == size == count == 0))
    require(all(isinstance(r, dict) and r and ("siteId" not in r or str(r["siteId"]) == reader.scope[0])
                for r in rows))
    return (("registered", "已登记数量"),), {"registered": count}


def _tasks(reader, spec, query):
    form = {"createdTimeStart": query["date_from"] + " 00:00:00",
            "createdTimeEnd": query["date_to"] + " 23:59:59"}
    if spec == DISPATCH_TASKS:
        # Only the legacy page's explicit refresh. Never load its unfiltered shuttle picker.
        end = datetime.fromisoformat(query["date_to"]) + timedelta(days=1)
        form.update(createdTimeEnd=end.isoformat(sep=" "), siteId=None)
    body = reader.request("POST", spec.route, spec.path, _json, json=form)
    rows = body.get("voList")
    require(isinstance(rows, list) and all(isinstance(r, dict) and r for r in rows)
            and "pageList" not in body and "total" not in body)
    for row in rows:
        require("siteId" not in row or str(row["siteId"]) == reader.scope[0], code="ACCOUNT_PLATFORM_MISMATCH")
        require("createdTime" not in row or _in_range(row["createdTime"], query),
                code="PLATFORM_PAGE_CHANGED")
    return (("returned", "本次返回条数"),), {"returned": len(rows)}


def read(reader, spec, query):
    require(spec in VIEWS and spec in reader.available(), code="REPORT_NOT_ALLOWED")
    require(query["page"] == 1, code="PAGE_OUT_OF_BOUNDS")
    staff = reader.notice_user()
    if spec == NETWORK:
        columns, row = _network(reader)
    elif spec == DRIVERS:
        columns, row = _drivers(reader)
    else:
        columns, row = _tasks(reader, spec, query)
    require(reader.identity() == reader.scope and reader.notice_user() == staff, code="AUTH_REQUIRED")
    return table(query, columns, [row], 1)
