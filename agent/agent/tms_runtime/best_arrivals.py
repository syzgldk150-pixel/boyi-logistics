"""BEST today-only arrivals. The site chooses the receiving hub and renders the live table."""
from __future__ import annotations

from datetime import datetime
import re
from urllib.parse import parse_qs, urlencode, urlsplit

from agent.tms_runtime.report_browser import timeout_ms
from agent.tms_runtime.report_table import require, table
from agent.tms_runtime.session_best_adapter import BEST_ORIGIN
from shared.platform_reports import ZONE

PATH = "/baseService/signFor/realTimeArrivals"
SCHEDULE = "/ltlv5-war/web/siteSchedule/listSiteScheduleCenter"
ARRIVALS = "/ltlv5-war/web/siteReceive/list"
_HEADERS = ("运单号", "录单目的站点", "重量", "体积", "场地内件数", "分拨到件日期", "最晚离港时间", "滞留时长",
            "运单件数", "服务方式", "货物名称", "包装", "寄件日期", "寄件网点", "收件地址")
_FIELDS = ((0, "bill"), (1, "target"), (2, "weight"), (3, "volume"), (4, "at_hub"), (5, "arrival"),
           (6, "leave"), (7, "held"), (8, "pieces"), (9, "service"), (11, "package"), (12, "sent"), (13, "origin"))
_COLUMNS = tuple((key, _HEADERS[index]) for index, key in _FIELDS)


class Arrivals:
    def __init__(self):
        self.today = datetime.now(ZONE).date()
        self.hub = None
        self.scheduled = self.requested = False

    def allow(self, req, url):
        # The gate has already checked the exact HTTPS origin, top frame and opened menu.
        if req.resource_type != "xhr" or url.fragment:
            return ""
        if req.method == "POST" and url.path == SCHEDULE and not url.query and not self.scheduled:
            if req.post_data_json == {"type": "ACQUIRE", "status": "ENABLE"}:
                self.scheduled = True
                return "schedule"
        if req.method == "GET" and url.path == ARRIVALS and self.hub and not self.requested:
            self.parameters(url)
            self.requested = True
            return "query"
        return ""

    def accept(self, body):
        require(self.scheduled and not self.hub and isinstance(body, dict)
                and str(body.get("code")) == "200", code="PLATFORM_REJECTED")
        hubs = body.get("voList")
        require(isinstance(hubs, list) and len(hubs) == 1 and isinstance(hubs[0], dict),
                code="REPORT_NOT_ALLOWED")
        code = hubs[0].get("hubCode")
        require(isinstance(code, str) and re.fullmatch("[A-Za-z0-9_-]{1,24}", code))
        self.hub = code

    def parameters(self, url):
        params = parse_qs(url.query, keep_blank_values=True, strict_parsing=True)
        stamp = params.pop("_", [])
        require(len(stamp) == 1 and re.fullmatch("[0-9]{13}", stamp[0])
                and params == {"currentPage": ["1"], "pageSize": ["30"], "hubCode": [self.hub]},
                code="PLATFORM_PAGE_CHANGED")
        return {"currentPage": 1, "pageSize": 30, "hubCode": self.hub, "_": stamp[0]}

    def page_url(self, req, query):
        require(self.hub and self.requested, code="REPORT_NOT_ALLOWED")
        params = self.parameters(urlsplit(req.url))
        return BEST_ORIGIN + ARRIVALS + "?" + urlencode({**params, "currentPage": query["page"]})

    def render(self, frame, body, query, budget):
        require(self.hub and self.requested and isinstance(body, dict) and str(body.get("code")) == "200",
                code="PLATFORM_REJECTED")
        page = query["page"]
        if set(body) <= {"code", "logId"}:
            # This endpoint may omit the collection for an empty day. Only the matching,
            # finished V5 table can establish no data. HTTP 200 alone is insufficient.
            require(page == 1, code="PAGE_OUT_OF_BOUNDS")
            total, rows = 0, []
        else:
            block = body.get("pageList")
            require(isinstance(block, dict) and block.get("pageSize") == 30
                    and type(block.get("currentPage")) is int and block["currentPage"] == page)
            total, rows = block.get("count"), block.get("list")
            require(type(total) is int and total >= 0 and isinstance(rows, list)
                    and len(rows) == min(30, total - 30 * (page - 1)))
            require(all(isinstance(row, dict) and row and ("hubCode" not in row or row["hubCode"] == self.hub)
                        for row in rows))
        args = {"headers": _HEADERS, "fields": [i for i, _ in _FIELDS], "count": len(rows)}
        handle = frame.wait_for_function("""({headers, fields, count}) => {
            const shown = t => t.offsetHeight > 0 && t.offsetWidth > 0
            const tables = Array.from(document.querySelectorAll("table")).filter(shown)
            const heads = tables.filter(t => t.tHead?.rows[0]?.cells.length === headers.length)
            if (heads.length !== 1) return false
            const h = heads[0].tHead.rows[0], area = h.closest(".ant-table-wrapper,.ant-table")
            if (!area || !headers.every((name, i) => h.cells[i].innerText.trim() === name)) return false
            const alert = ".ant-alert-error,.ant-message-error,.ant-notification-notice-error"
            if (Array.from(document.querySelectorAll(alert)).some(shown)
                || area.querySelector(".ant-spin-spinning") || /失败|错误|超时|加载中|异常/.test(area.innerText)) return false
            const bodies = tables.filter(t => area.contains(t) && !t.tHead && t.rows.length)
            const empty = Array.from(area.querySelectorAll(".ant-table-placeholder")).filter(shown)
            if (!count) return !bodies.length && empty.length === 1 && empty[0].innerText.trim() === "暂无数据"
                ? {rows:[], empty:true} : false
            if (empty.length || bodies.length !== 1 || bodies[0].rows.length !== count) return false
            const rs = Array.from(bodies[0].rows)
            if (!rs.every(r => r.cells.length === headers.length)) return false
            return {rows:rs.map(r => fields.map(i => r.cells[i].innerText.trim())), empty:false}
        }""", arg=args, timeout=timeout_ms(budget, 6))
        try:
            view = handle.json_value()
        finally:
            handle.dispose()
        return self.checked(query, total, rows, view)

    def checked(self, query, total, original, view):
        require(self.today == datetime.now(ZONE).date(), code="REPORT_TIMEOUT")
        require(isinstance(view, dict) and view.get("empty") is (not original)
                and isinstance(view.get("rows"), list) and len(view["rows"]) == len(original),
                code="PLATFORM_PAGE_CHANGED")
        result = []
        for source, values in zip(original, view["rows"]):
            require(isinstance(values, list) and len(values) == len(_FIELDS)
                    and all(isinstance(x, str) and len(x) <= 80 for x in values))
            row = dict(zip((key for key, _ in _COLUMNS), values))
            require(re.fullmatch(r"[A-Za-z0-9_-]{6,40}", row["bill"]))
            # Do not mistake stale DOM rows for the latest API page after a refresh.
            require(any(row["bill"] == source.get(k) for k in ("transOrderCode", "code", "mailNo")),
                    code="PLATFORM_PAGE_CHANGED")
            result.append(row)
        return table(query, _COLUMNS, result, total, size=30)
