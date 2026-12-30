"""Read tracking from the exact authorized original menu and current account session."""
from __future__ import annotations

from dataclasses import dataclass
import re
from urllib.parse import urlsplit

from agent.tms_runtime.report_table import Report, require, table
from agent.tms_runtime.tracking_projection import visible_scan

_COLUMNS = (("time", "扫描时间"), ("station", "扫描站点"), ("status", "扫描类型"))
_SIZE = 100


@dataclass(frozen=True, kw_only=True)
class Tracking(Report):
    waybill: bool = True
    required_number: bool = True
    host: str = ""
    path: str = ""


RONGHUI = tuple(Tracking(name, "客服管理/" + name) for name in ("快件跟踪", "快件跟踪新"))
YUNDA = Tracking("快件跟踪", "客服系统/快件跟踪", host="kyinms.yunda56.com",
                 path="/ky_inms/public/index.php/system/mail/index.html")
BEST = Tracking("快件跟踪查询", "基础服务/日常跟踪/快件跟踪查询", path="/baseService/traceOrder/query")


def _scans(query, rows, *, involved=None, best_sites=()):
    require(isinstance(rows, list))
    projected = [visible_scan(row) for row in rows]
    require(all(row["time"] for row in projected))
    columns = _COLUMNS
    if involved is not None:
        require(len(involved) == len(projected))
        columns += (("involved_sites", "涉及网点（按原站顺序）"),)
        for item, names in zip(projected, involved):
            item["involved_sites"] = names
    if best_sites:
        for row, item in zip(rows, projected):
            if not item["station"] and row.get("scan_station") in best_sites:
                item["station"] = row["scan_station"]
    first = (query["page"] - 1) * _SIZE
    return table(query, columns, projected[first:first + _SIZE], len(projected), size=_SIZE)


def ronghui(reader, page, html, query):
    from agent.tms_runtime.scripts import ronghui_tms_tracking as rh

    number = query["waybill_no"]
    require(urlsplit(rh.SCAN_MAIN_ROWS_URL).path in html and "BILL_CODE" in html, code="PLATFORM_PAGE_CHANGED")
    response = reader.session.post(
        rh.SCAN_MAIN_ROWS_URL, data={"BILL_CODE": number}, headers=rh._tracking_page_headers(page["url"]),
        timeout=reader.budget.remaining(ceiling=12), allow_redirects=False,
    )
    require(response.status_code == 200, code="PLATFORM_REJECTED")
    payload = response.json()
    require(not isinstance(payload, dict) or payload.get("success", True) is True, code="PLATFORM_REJECTED")
    try:
        rows = rh._rows_from_tms_payload(payload, strict=True)
    except rh.RonghuiTmsTrackingError:
        require(False)
    # Both original views include the child's scans when the main bill is requested.
    # Only rows which explicitly identify the requested bill can be projected.
    require(all(rh._normalize_bill_code(row.get("BILL_CODE")) for row in rows))
    matches = [rh._map_api_route_row(row) for row in rows if rh._normalize_bill_code(row["BILL_CODE"]) == number]
    require(not rows or matches)
    return _scans(query, matches)


def _involved_sites(row, sites):
    from agent.tms_runtime.scripts import yunda_waybill_tracking as yd

    verified = []
    for label in yd._site_names_from_row(row, sites):
        site = sites[label]
        code = site.get("site_code")
        if (type(code) in (int, str) and re.fullmatch(r"[1-9][0-9]{0,16}", str(code))
                and label == site.get("site_name")
                and visible_scan({"scan_station": label})["station"] == label):
            verified.append(label)
    return "、".join(verified) or None


def yunda(reader, query):
    from agent.tms_runtime.scripts import yunda_waybill_tracking as yd

    number = query["waybill_no"]
    try:
        payload = yd._request_payload(reader.session, yd.YUNDA_MAIL_LIST_URL, number,
                                      {"decrypt_masked": False}, timeout_sec=reader.budget.remaining())
        node = yd._find_waybill_node(payload, number)
        if node is None:
            require(isinstance(payload, dict) and type(payload.get("total")) is int and payload["total"] == 0
                    and payload.get("rows") == [] and not yd._extract_route_rows(payload)
                    and payload.get("success", True) is True and not payload.get("error"))
            return _scans(query, [], involved=[])
        detail = node.get("logistics")
        require(isinstance(detail, dict))
        matched = yd._values_for_keys(detail, ("Logistics_Id", "LogisticsId", "tracking_number"))
        require(matched and all(yd._normalize_bill_code(value) == number for value in matched))
        data = yd._result_from_payload(payload, number)
        require(data["ok"] is True and data["tracking_number"] == number
                and data["summary"]["route_count"] == len(data["route_rows"]))
        sites = yd._extract_site_display(payload)
        mentioned = [_involved_sites(row, sites) for row in data["route_rows"]]
        return _scans(query, data["route_rows"], involved=mentioned)
    except yd.YundaWaybillTrackingError:
        require(False)


def best(reader, query):
    from agent.tms_runtime.scripts import best_waybill_tracking as bs
    from agent.tms_runtime.session_best_adapter import BEST_ORIGIN, best_payload

    number = query["waybill_no"]
    route = urlsplit(bs.TRACE_URL).path
    require(bs.TRACE_URL == BEST_ORIGIN + route and route == "/ltlv5-war/web/transOrder/searchTransOrderTrace",
            code="REPORT_NOT_ALLOWED")
    page = reader.request("POST", route, BEST.path, best_payload, json={"codeList": [number]})
    data = bs.build_tracking_result(page, number)
    require(data["ok"] is True and data["tracking_number"] == number
            and data["summary"]["route_count"] == len(data["route_rows"]))
    sites = set()
    for order in page["voList"]:
        for scan in order["scanList"]:
            name = scan.get("scanSiteName")
            if (scan.get("scanCode") == number and type(scan.get("scanSiteId")) is int and scan["scanSiteId"] > 0
                    and isinstance(scan.get("scanSiteCode"), str)
                    and re.fullmatch(r"[A-Za-z0-9_-]{2,25}", scan["scanSiteCode"])
                    and isinstance(name, str) and re.fullmatch(r"[一-鿿]{1,25}(?:站[A-Z]|物流|分拨[一-鿿A-Z]{1,6})", name)
                    and not re.search("道路|街道|地址|电话|联系|姓名|号码|客户|司机|收件|寄件", name)):
                sites.add(name)
    return _scans(query, data["route_rows"], best_sites=sites)
