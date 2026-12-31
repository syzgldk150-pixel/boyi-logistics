"""Narrow BEST site views. Do not expose staff, contact, vehicle or address fields."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import re

from agent.tms_runtime.best_list_pages import _in_range
from agent.tms_runtime.best_prepay_bills import _json
from agent.tms_runtime.report_table import SNAPSHOT_SIZE, Report, require, snapshot_table, table
from agent.tms_runtime.session_best_adapter import BEST_SITE_CALLBACK, BEST_SITE_PATH, _best_context, _site_scope
from agent.tracking_number_validation import validate_tracking_number
from shared.platform_reports import (
    BEST_PROBLEM_MENU, BEST_PROBLEM_RECEIVED, BEST_PROBLEM_REPORTED, BEST_ROUTE_MENU, BEST_ROUTE_NAME, DESTINATION,
)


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
_PROBLEM_PATH = "/examineAndException/others/problemHandle"
_RECEIVED = SiteView(
    name=BEST_PROBLEM_RECEIVED, menu=BEST_PROBLEM_MENU, path=_PROBLEM_PATH, basis="登记时间", waybill=True,
    route="/ltlv5-war/web/problemNew/searchProblemNewsForAccepter",
)
_REPORTED = SiteView(
    name=BEST_PROBLEM_REPORTED, menu=BEST_PROBLEM_MENU, path=_PROBLEM_PATH, basis="登记时间", waybill=True,
    route="/ltlv5-war/web/problemNew/searchProblemNewsForRegister",
)
_PROBLEMS = (_RECEIVED, _REPORTED)
_PROBLEM_COLUMNS = (
    ("code", "运单编号"), ("urgent", "紧急工单"), ("processStatus", "处理状态"), ("scanCode", "登记单号"),
    ("problemTypeName", "二级问题件类目"), ("parentTypeName", "一级问题件类目"), ("subOrders", "子单号"),
    ("registerSiteName", "登记方"), ("registerTime", "登记时间"), ("replyType", "回复类型"),
    ("needReplyTime", "需回复时间"), ("acceptSites", "接收方"), ("sendSiteName", "寄件网点"),
    ("dispSiteName", "派件网点"), ("signStatus", "签收状态"), ("dataSource", "数据来源"),
)
DELAY = SiteView(
    name="延期派送登记记录", menu="考核与异常/其他/延期派送管理", path="/examineAndException/others/withholdDelayApply",
    route="/ltlv5-war/web/withhold/delayApply/searchCodWithholdDelayApplyList", waybill=True, required_number=True,
)
ROUTE = SiteView(
    name=BEST_ROUTE_NAME, menu=BEST_ROUTE_MENU, path="/tools/infoQuery/routerQuery",
    route="/ltlv5-war/web/coolBeeRoute/searchCenterRoute", basis="查询日期对应的星期", max_days=1,
)
_STOP = re.compile(r"[一-鿿A-Za-z0-9·（）()_-]{1,40}\[[0-9]{1,2} (?:[01][0-9]|2[0-3]):[0-5][0-9]\]")
VIEWS = (NETWORK, DRIVERS, TASKS, DISPATCH_TASKS, ROUTE, DELAY, *_PROBLEMS)
COUNT_VIEWS = frozenset(s.name for s in (DRIVERS, TASKS, DISPATCH_TASKS))


def verified_site(reader):
    """Bind the name and code shown on the V5 page to the same signed-in company and site."""
    site_info = reader.request("GET", BEST_SITE_PATH, "/", _best_context, params={"jsonpCallback": BEST_SITE_CALLBACK})
    require(_site_scope(site_info, require_company=True) == reader.scope, code="AUTH_REQUIRED")
    site = site_info["siteVo"]
    name, code = site.get("name"), site.get("code")
    require(isinstance(name, str) and name.strip() and isinstance(code, str)
            and re.fullmatch(r"[A-Za-z0-9-]{1,30}", code), code="AUTH_REQUIRED")
    return site


def _network(reader):
    site = verified_site(reader)
    name, code = site["name"], site["code"]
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


def _original_time(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", value):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _same_problem_site(row, spec, site, site_id):
    if "operSiteId" in row and str(row["operSiteId"]) != site_id:
        return False
    if spec == _REPORTED:
        return (str(row.get("registerSiteId")) == site_id and row.get("registerSiteName") == site["name"]
                and ("registerSiteCode" not in row or row["registerSiteCode"] == site["code"]))
    ids, names = row.get("acceptSiteIds"), row.get("acceptSites")
    if not isinstance(ids, list) or not isinstance(names, str):
        return False
    numbers = [str(i) for i in ids]
    labels = [part.strip() for part in re.split("[,，、;；|]", names)]
    return (all(re.fullmatch(r"[1-9][0-9]{0,19}", value) for value in numbers)
            and len(numbers) == len(set(numbers)) == len(labels) and all(labels)
            and labels.count(site["name"]) == 1 and (site_id, site["name"]) in zip(numbers, labels))


def _problems(reader, spec, query):
    # V5 drops the dates AND the operating site when the waybill box is populated.
    # Request the original bounded list, verify every row, then match locally before paging.
    site = verified_site(reader)
    form = {"operSiteId": int(reader.scope[0]), "registerStartTime": query["date_from"] + " 00:00:00",
            "registerEndTime": query["date_to"] + " 23:59:59", "currentPage": 1, "pageSize": SNAPSHOT_SIZE,
            "urgent": None, "processStatus": None, "problemTypeId": None, "registerSiteId": None,
            "status": "ENABLE", "sorts": [], "exportFull": False}
    if spec == _REPORTED:
        form["acceptSiteId"] = None
    body = reader.request("POST", spec.route, spec.path, _json, json=form)
    info = body.get("pageList")
    require(isinstance(info, dict) and type(info.get("count")) is int and info["count"] >= 0)
    require(info["count"] <= SNAPSHOT_SIZE, code="REPORT_SNAPSHOT_LIMIT")
    rows = info.get("list")
    require(isinstance(rows, list) and len(rows) == info["count"] and type(info.get("currentPage")) is int
            and info["currentPage"] == 1 and type(info.get("pageSize")) is int and info["pageSize"] == SNAPSHOT_SIZE)
    seen, selected = set(), []
    for row in rows:
        require(isinstance(row, dict) and type(row.get("id")) is int and row["id"] > 0 and row["id"] not in seen)
        seen.add(row["id"])
        require(_same_problem_site(row, spec, site, reader.scope[0]), code="ACCOUNT_PLATFORM_MISMATCH")
        require(_original_time(row.get("registerTime")) and _in_range(row["registerTime"], query)
                and isinstance(row.get("code"), str) and row["code"].strip() == row["code"] and row["code"]
                and isinstance(row.get("scanCode"), str) and row["scanCode"].strip())
        if "waybill_no" not in query or row["code"] == query["waybill_no"]:
            selected.append(row)
    return snapshot_table(query, _PROBLEM_COLUMNS, selected, len(selected))


def _delay(reader, query):
    # Enter in V5 also triggers a separate withhold lookup. Only request the existing registrations.
    number, page = query.get("waybill_no"), query["page"]
    require(isinstance(number, str) and number.isascii() and number.isdigit()
            and validate_tracking_number(number, provider_hint="best").ok
            and not {"date_from", "date_to", "destination"} & query.keys(), code="INVALID_BUSINESS_INPUT")
    body = reader.request("POST", DELAY.route, DELAY.path, _json, json={
        "pageNumber": page, "pageSize": 50, "currentPage": page, "transOrderCode": number})
    info = body.get("pageList")
    require(isinstance(info, dict) and type(info.get("currentPage")) is int and info["currentPage"] == page
            and type(info.get("pageSize")) is int and info["pageSize"] == 50
            and type(info.get("count")) is int and info["count"] >= 0 and isinstance(info.get("list"), list))
    rows = info["list"]
    if rows:
        site = verified_site(reader)
        for row in rows:
            require(isinstance(row, dict) and row.get("transOrderCode") == number)
            require(row.get("registerSiteName") == site["name"]
                    and ("registerSiteCode" not in row or row["registerSiteCode"] == site["code"])
                    and ("registerSiteId" not in row or str(row["registerSiteId"]) == reader.scope[0]),
                    code="ACCOUNT_PLATFORM_MISMATCH")
            require(_original_time(row.get("createdTime")) and type(row.get("applyDays")) is int and row["applyDays"] > 0
                    and (row.get("approvalTime") is None or _original_time(row["approvalTime"]))
                    and (row.get("approvalDays") is None
                         or type(row["approvalDays"]) is int and row["approvalDays"] >= 0))
    columns = (("transOrderCode", "运单编号"), ("registerSiteName", "登记站点"), ("createdTime", "登记时间"),
               ("applyDays", "申请天数"), ("approvalTime", "审核时间"), ("approvalDays", "获批天数"))
    return table(query, columns, rows, info["count"], size=50)


def _routes(reader, query):
    district = query.get("destination")
    require(isinstance(district, str) and re.fullmatch(DESTINATION["pattern"], district)
            and query["date_from"] == query["date_to"] and "waybill_no" not in query, code="INVALID_BUSINESS_INPUT")
    _, city, area = district.split("/")
    weekday = datetime.fromisoformat(query["date_from"]).isoweekday()
    body = reader.request("POST", "/ltlv5-war/web/cantonInfo/searchCantonInfo", ROUTE.path, _json, json={"name": area})
    options = body.get("voList")
    require(isinstance(options, list) and all(isinstance(d, dict) for d in options) and "pageList" not in body)
    # A district name alone is not a key. Resolve the entire chain on this account for every query.
    candidates = [d for d in options if d.get("namePath") == "中国|" + district.replace("/", "|")]
    require(len(candidates) == 1, code="DESTINATION_UNRESOLVED")
    target, = candidates
    require(target.get("name") == area and target.get("parentName") == city and target.get("status") == "ENABLE"
            and all(type(target.get(k)) is int and target[k] > 0 for k in ("id", "parentId")),
            code="DESTINATION_UNRESOLVED")
    body = reader.request("POST", ROUTE.route, ROUTE.path, _json, json={
        "areaId": str(target["id"]), "cityId": str(target["parentId"]), "dayOfWeek": weekday})
    entries = body.get("voList")
    require(isinstance(entries, list) and len(entries) <= 500 and not {"total", "pageList", "hasMore"} & body.keys())
    rows = []
    for index, row in enumerate(entries, 1):
        require(isinstance(row, dict) and type(row.get("outletCenterId")) is int and row["outletCenterId"] > 0
                and isinstance(row.get("outletCenterCode"), str) and row["outletCenterCode"].strip()
                and isinstance(row.get("outletCenterName"), str) and row["outletCenterName"].strip()
                and row.get("dayOfWeek", weekday) == weekday)
        route = row.get("centerRoute")
        require(isinstance(route, str) and len(route) <= 256
                and all(_STOP.fullmatch(part) for part in route.split("->")))
        rows.append({"sequence": index, "weekday": "星期" + "一二三四五六日"[weekday - 1],
                     "outletCenterName": row["outletCenterName"], "centerRoute": route.replace("->", "→")})
    columns = (("sequence", "序列号"), ("weekday", "查询日期"), ("outletCenterName", "目的分拨"),
               ("centerRoute", "路由"))
    return table(query, columns, rows, len(rows), size=500)


def read(reader, spec, query):
    require(spec in VIEWS and spec in reader.available(), code="REPORT_NOT_ALLOWED")
    require(spec in (DELAY, *_PROBLEMS) or query["page"] == 1, code="PAGE_OUT_OF_BOUNDS")
    staff = reader.notice_user()
    if spec in _PROBLEMS:
        result = _problems(reader, spec, query)
    elif spec == ROUTE:
        result = _routes(reader, query)
    elif spec == DELAY:
        result = _delay(reader, query)
    else:
        if spec == NETWORK:
            columns, row = _network(reader)
        elif spec == DRIVERS:
            columns, row = _drivers(reader)
        else:
            columns, row = _tasks(reader, spec, query)
        result = table(query, columns, [row], 1)
    require(reader.identity() == reader.scope and reader.notice_user() == staff, code="AUTH_REQUIRED")
    return result
