"""BEST dispatcher area history. No map tiles, coordinates, address, people or editor."""
from __future__ import annotations

from datetime import datetime, timedelta
import re
from urllib.parse import parse_qs, urlencode, urlsplit

from agent.tms_runtime.best_site_views import verified_site
from agent.tms_runtime.report_browser import timeout_ms
from agent.tms_runtime.report_table import require, table
from shared.platform_reports import ZONE

HOST = "kymap.800best.com"
PATH = "/settings/infoManage/dispatchMap"
ISSUE = "/ltlv5-war/web/gps/generateDispatcherSiteMapToken"
FRAME = "/web/open/dispatcherAreaMapHis"
SITES = "/kymap-service/ajax/v5/site/listCanOpSites"
HISTORY = "/kymap-service/ajax/v5/dispatcherAreaMapHis/page"
_HEADERS = ("网点名称", "地图类型", "操作区域", "操作类型", "修改内容", "修改原因", "修改后派件员", "修改人", "修改时间")
_COLUMNS = (("siteName", _HEADERS[0]), ("opType", _HEADERS[3]), ("createdTime", _HEADERS[8]))
_SIZE = 10


def current_site(reader):
    site = verified_site(reader)
    return reader.scope[0], site["name"], site["code"]


def _params(url):
    params = parse_qs(url.query, strict_parsing=True, keep_blank_values=True)
    stamp = params.pop("_", [])
    require(len(stamp) == 1 and re.fullmatch("[0-9]{13}", stamp[0]), code="PLATFORM_PAGE_CHANGED")
    return params, stamp[0]


def _defaults(today):
    # The initial picker spans a calendar month. This request must never leave the browser as-is.
    last = today.replace(day=1) - timedelta(days=1)
    start = last.replace(day=min(last.day, today.day))
    return {"pageNumber": ["1"], "pageSize": [str(_SIZE)],
            "createdStartTime": [f"{start} 00:00:00"], "createdEndTime": [f"{today} 23:59:59"]}


class History:
    def __init__(self, reader):
        self.site = current_site(reader)
        self.today = datetime.now(ZONE).date()
        self.pending = self.frame = None
        self.issued = self.dropdown = self.ready = self.requested = False

    def allow(self, req, url, main):
        if req.method != "GET" or url.fragment or req.post_data or req.redirected_from or url.scheme != "https":
            return ""
        if main:
            if (url.netloc == "v5.800best.com" and req.resource_type == "xhr" and url.path == ISSUE
                    and not self.issued and _params(url)[0] == {"siteCode": [self.site[2]]}):
                self.issued = True
                return "history-session"
            return ""
        if url.netloc != HOST:
            return ""
        if (req.resource_type == "document" and url.path == FRAME and self.pending and self.frame is None
                and parse_qs(url.query, strict_parsing=True, keep_blank_values=True) == {"token": [self.pending]}):
            self.frame, self.pending = req.frame, None
            return "history-frame"
        if not self.frame or req.frame != self.frame:
            return ""
        if (req.resource_type in ("script", "stylesheet", "font") and not url.query and ".." not in url.path
                and re.fullmatch(r"/(?:js|css|fonts)/[A-Za-z0-9_~.-]{1,145}\.(?:js|css|woff2?|ttf)", url.path)):
            return "asset"
        if req.resource_type != "xhr":
            return ""
        if url.path == SITES and not self.dropdown and _params(url)[0] == {"name": [""], "pageSize": ["100"]}:
            self.dropdown = True
            return "history-sites"
        if url.path == HISTORY and not self.requested and _params(url)[0] == _defaults(self.today):
            self.requested = True
            return "query"
        return ""

    def accept(self, kind, body):
        require(isinstance(body, dict) and str(body.get("code")) == "200", code="PLATFORM_REJECTED")
        if kind == "history-session":
            require(self.issued and self.pending is None and self.frame is None
                    and isinstance(body.get("vo"), str) and body["vo"], code="AUTH_REQUIRED")
            self.pending = body["vo"]
        elif kind == "history-sites":
            require(self.dropdown and not self.ready and isinstance(body.get("voList"), list)
                    and len(body["voList"]) <= 100 and all(isinstance(item, dict) for item in body["voList"]))
            self.ready = True

    def page_url(self, req, query):
        url = urlsplit(req.url)
        args, stamp = _params(url)
        require(self.requested and req.frame == self.frame and url.scheme == "https" and url.netloc == HOST
                and url.path == HISTORY and not url.fragment and args == _defaults(self.today),
                code="PLATFORM_PAGE_CHANGED")
        return "https://" + HOST + HISTORY + "?" + urlencode({
            "pageNumber": query["page"], "pageSize": _SIZE, "createdStartTime": query["date_from"] + " 00:00:00",
            "createdEndTime": query["date_to"] + " 23:59:59", "_": stamp,
        })

    def render(self, frame, body, query, budget):
        require(frame == self.frame and self.requested and self.issued and not self.pending, code="AUTH_REQUIRED")
        require(isinstance(body, dict) and str(body.get("code")) == "200"
                and set(body) <= {"code", "logId", "udf1", "voList"}, code="PLATFORM_REJECTED")
        count, page = body.get("udf1"), query["page"]
        require(type(count) is int and count >= 0)
        first = (page - 1) * _SIZE
        require(not first or first < count, code="PAGE_OUT_OF_BOUNDS")
        # This endpoint omits the list for an explicit zero. Confirm the empty table separately.
        rows = [] if count == 0 and "voList" not in body else body.get("voList")
        require(isinstance(rows, list) and len(rows) == min(_SIZE, count - first))
        handle = frame.wait_for_function(_VIEW, arg=[_HEADERS, len(rows)], timeout=timeout_ms(budget, 6))
        try:
            view = handle.json_value()
        finally:
            handle.dispose()
        return self.checked(query, rows, count, view)

    def checked(self, query, rows, count, view):
        require(self.ready and isinstance(view, list) and len(view) == len(rows), code="PLATFORM_PAGE_CHANGED")
        result = []
        site_id, name, code = self.site
        for record, values in zip(rows, view):
            require(isinstance(record, dict) and isinstance(values, list) and len(values) == 3)
            require(values[0] == record.get("siteName") == name
                    and ("siteId" not in record or str(record["siteId"]) == site_id)
                    and ("siteCode" not in record or record["siteCode"] == code), code="ACCOUNT_PLATFORM_MISMATCH")
            require(type(record.get("opType")) in (int, str) and record["opType"] != ""
                    and values[1] in ("新增", "修改", "删除"))
            when = record.get("createdTime")
            if type(when) is int and 10**12 <= when < 10**13:
                when = datetime.fromtimestamp(when / 1000, ZONE).strftime("%Y-%m-%d %H:%M:%S")
            require(isinstance(when, str) and values[2] == when
                    and query["date_from"] + " 00:00:00" <= when <= query["date_to"] + " 23:59:59"
                    and datetime.strptime(when, "%Y-%m-%d %H:%M:%S").strftime("%Y-%m-%d %H:%M:%S") == when)
            result.append({"siteName": name, "opType": values[1], "createdTime": when})
        return table(query, _COLUMNS, result, count, size=_SIZE)


_VIEW = """([headers,count]) => {
  const shown = e => e.offsetHeight && e.offsetWidth;
  const all = (root, selector) => Array.from(root.querySelectorAll(selector)).filter(shown);
  const heads = all(document, 'thead tr').filter(row => row.cells.length === headers.length);
  if (heads.length !== 1 || !headers.every((v,i)=>heads[0].cells[i].innerText.trim()===v)) return false;
  const area = heads[0].closest('.ant-table-wrapper') || heads[0].closest('.ant-table');
  if (!area || all(document, '.ant-message-error,.ant-alert-error,.ant-notification-notice-error').length ||
      area.querySelector('.ant-spin-spinning') || /失败|错误|超时|加载中|异常/.test(area.innerText)) return false;
  const rows = all(area, 'tbody tr').filter(r=>!r.classList.contains('ant-table-placeholder'));
  if (!rows.every(r=>r.classList.contains('ant-table-row'))) return false;
  const empty = all(area, '.ant-table-placeholder');
  if (!count) return !rows.length && empty.length === 1 && empty[0].innerText.trim()==='No Data' ? [] : false;
  if (empty.length || rows.length !== count || !rows.every(r=>r.cells.length===headers.length)) return false;
  return rows.map(r => [0,3,8].map(i=>r.cells[i].innerText.trim()));
}"""
