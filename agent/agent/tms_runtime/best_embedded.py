"""Read a small set of V5 embedded views with the signed-in site's own browser session.

A page never receives a client-supplied URL, selector, script, credential or API argument.
Only the original application performs single sign-on. No browser state is persisted.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import re
from types import SimpleNamespace
from urllib.parse import urlsplit

from agent.tms_runtime import best_arrivals, best_list_pages as lists, best_map_history as maps
from agent.tms_runtime.best_analysis import Analysis, TEMPLATES
from agent.tms_runtime.report_browser import report_session, timeout_ms
from agent.tms_runtime.report_table import Report, require, table
from agent.tms_runtime.session_best_adapter import (
    BEST_MENU_PATH, BEST_ORIGIN, BEST_SITE_CALLBACK, BEST_SITE_PATH, best_notice_user,
)
from shared.platform_reports import ZONE

_MAIN = "v5.800best.com"
_HONG = "hong5.800best.com"
_CRM = "ibtrcrm.800best.com"
_SESSION = "/ltlv5-war/web/embeddedPage/getTokenBySystemType"
_QUALITY = "/hong-qiao/appeal/duty/summary"
_ISSUES = "/api/v1/issue/query"
_TYPES = frozenset("时效 不合格品-子单不规范 操作 差错 电话服务 订单 回单 交接件 录单未发 签收及时率 扫描 投诉 问题件 延误稽查 滞留件 仲裁 其他".split())
_TITLES = ("类型", "差异总量", "申诉总量", "待确定责任总量", "确定责任总量", "一次待申诉", "二次待申诉", "待仲裁", "审批中", "实时差错汇总")
_LAYOUT = ("当月数据汇总", "当前可申诉")
_COLS = tuple((f"c{i}", label) for i, label in enumerate(_TITLES))


@dataclass(frozen=True, kw_only=True)
class Board(Report):
    path: str
    host: str
    system: str
    layout: str = ""
    titles: tuple = ()
    dimensions: int = 0


def _quality(query, body, view):
    require(type(body) is dict and str(body.get("code")) == "200", code="PLATFORM_REJECTED")
    source = body.get("voList")
    require(isinstance(source, list) and len(source) == len(_TYPES) and all(
        isinstance(item, dict) and type(item.get("errorTypeId")) is int for item in source))
    titles, rows = view
    require(len(titles) == 14 and tuple(titles[:3]) == ("", *_LAYOUT)
            and "实时" in titles[3] and "差错" in titles[3]
            and tuple(titles[4:]) == _TITLES and len(rows) == len(source)
            and all(isinstance(row, list) and len(row) == len(_TITLES) for row in rows)
            and {row[0] for row in rows} == _TYPES, code="PLATFORM_PAGE_CHANGED")
    result = []
    for row in rows:
        require(all(isinstance(value, str) and re.fullmatch(r"---|[0-9]{1,14}(?:\.[0-9]{1,6})?", value)
                    for value in row[1:]))
        result.append({key: row[i] for i, (key, _) in enumerate(_COLS)})
    return table(query, _COLS, result, len(result))


_CRM_FIELDS = {
    2: ("issue_no", "问题编码"), 3: ("source", "工单来源"), 4: ("primary_kind", "一级问题类型"),
    5: ("secondary_kind", "二级问题类型"), 9: ("waybill", "运单号"), 11: ("waybill_type", "运单类型"),
    15: ("origin_site", "揽件站点"), 25: ("status", "问题状态"), 26: ("resolved", "问题解决状态"),
    29: ("priority", "重要程度"), 30: ("call_count", "来电次数"), 43: ("closed", "关单情况"),
}
_EMPTY_FILTERS = (
    "telephone incomingLineMinQuantity incomingLineMaxQuantity publicOpinionMinQuantity publicOpinionMaxQuantity "
    "longTimeCallMinQuantity longTimeCallMaxQuantity phoneSatisfiedVisitRecordMinPercent "
    "phoneSatisfiedVisitRecordMaxPercent foregroundSatisfiedIssueMinPercent foregroundSatisfiedIssueMaxPercent "
    "customerVisitRecordMinPercent customerVisitRecordMaxPercent customClaimMinQuantity customClaimMaxQuantity "
    "minTat maxTat"
)
_EMPTY_LISTS = "issueGroupTypeList statusList lcsList labelList manualLabelsList dialogSourceList lcsRoleList lcsRoleChildrenList"


def _dates(first, last):
    begin = datetime.fromisoformat(first).replace(tzinfo=ZONE)
    end = datetime.fromisoformat(last).replace(tzinfo=ZONE) + timedelta(days=1)
    return dict(createBeginTimeStr=first, createEndTimeStr=last,
                createBeginTime=int(begin.timestamp()) * 1000, createEndTime=int(end.timestamp()) * 1000 - 1)


def _site_form(person, day):
    return dict(name="SITE", issueGroupType="SITE", loginUserId=person, issueGroupTypeFlag=False,
                lcsesFlag=False, entrySiteCSDirectSale=-1, handleSiteDirectSale=-1, pageNumber=1,
                objectsPerPage=10, **dict.fromkeys(_EMPTY_FILTERS.split(), ""),
                **{key: [] for key in _EMPTY_LISTS.split()}, **_dates(day, day))


def _complaint_request(original, query):
    # Only the freshly signed-in CRM creates its own person and role binding.
    require(isinstance(original, dict), code="PLATFORM_PAGE_CHANGED")
    user = original.get("loginUserId")
    require(type(user) is int and user > 0, code="AUTH_REQUIRED")
    fixed = _site_form(user, datetime.now(ZONE).date().isoformat())
    require(original == fixed and all(type(original[k]) is type(v) for k, v in fixed.items()),
            code="PLATFORM_PAGE_CHANGED")
    return {**fixed, **_dates(query["date_from"], query["date_to"]), "pageNumber": query["page"]}


def _complaint_block(body, query):
    require(isinstance(body, dict) and body.get("result") is True and body.get("error") is None,
            code="PLATFORM_REJECTED")
    block = body.get("data")
    require(isinstance(block, dict))
    rows, total = block.get("list"), block.get("fullListSize")
    require(type(total) is int and total >= 0 and isinstance(rows, list)
            and type(block.get("pageNumber")) is int and block["pageNumber"] == query["page"]
            and type(block.get("objectsPerPage")) is int and block["objectsPerPage"] == 10
            and type(block.get("pages")) is int and block["pages"] == (total + 9) // 10
            and all(isinstance(row, dict) for row in rows))
    first = (query["page"] - 1) * 10
    require(not first or first < total, code="PAGE_OUT_OF_BOUNDS")
    require(len(rows) == min(10, total - first))
    return total, len(rows)


def _complaints(query, total, count, view):
    labels, rows = view
    require(labels == [v[1] for v in _CRM_FIELDS.values()] and len(rows) == count,
            code="PLATFORM_PAGE_CHANGED")
    result = []
    for cells in rows:
        require(len(cells) == len(_CRM_FIELDS) and all(type(v) is str for v in cells))
        item = dict(zip((v[0] for v in _CRM_FIELDS.values()), cells))
        require(re.fullmatch(r"[a-zA-Z0-9-]{3,48}", item["issue_no"])
                and re.fullmatch(r"[a-zA-Z0-9-]{0,36}", item["waybill"])
                and item["status"] and re.fullmatch(r"[0-9]+|--?", item["call_count"]))
        result.append(item)
    require(len({item["issue_no"] for item in result}) == count)
    return table(query, tuple(_CRM_FIELDS.values()), result, total, size=10)


def _complaint_view(frame, body, query, budget):
    total, count = _complaint_block(body, query)
    frame.wait_for_function("""n => {
        const tables = Array.from(document.querySelectorAll('table'))
        return tables.some(t => t.tHead?.rows[0]?.cells.length === 67)
            && tables.filter(t => !t.tHead && t.rows[0]?.cells.length === 67)
                .reduce((a,t) => a+t.rows.length,0) === n
    }""", arg=count, timeout=timeout_ms(budget, 5))
    view = frame.evaluate("""indices => {
        const tables = Array.from(document.querySelectorAll('table'))
        const h = tables.filter(t => t.tHead?.rows[0]?.cells.length === 67)
        const values = r => indices.map(i => r.cells[i]?.innerText.trim())
        if (h.length !== 1) return [[],[]]
        return [values(h[0].tHead.rows[0]), tables.filter(t => !t.tHead && t.rows[0]?.cells.length === 67)
            .flatMap(t => Array.from(t.rows,values))]
    }""", list(_CRM_FIELDS))
    return _complaints(query, total, count, view)


def _check_browser(context, reader, staff):
    # Verify that the loaded browser state belongs to this exact person, company and site.
    response = context.request.get(BEST_ORIGIN + BEST_SITE_PATH, params={"jsonpCallback": BEST_SITE_CALLBACK},
                                   max_redirects=0, timeout=timeout_ms(reader.budget, 6))
    try:
        require(response.status == 200, code="AUTH_REQUIRED")
        view = SimpleNamespace(status_code=response.status, text=response.text(), json=response.json)
        require(best_notice_user(view, reader.scope) == staff, code="AUTH_REQUIRED")
    finally:
        response.dispose()


def _asset(req, path):
    suffix = {"script": "js", "stylesheet": "css", "font": "woff2?|ttf"}
    return (req.method == "GET" and req.resource_type in suffix
            and re.fullmatch(r"/[a-zA-Z0-9_./@-]{1,240}\.(?:" + suffix[req.resource_type] + ")", path)
            and ".." not in path and not path.startswith("/ltlv5-war/"))


_ARRIVALS = Board("今日实时到货", "基础服务/派签/今日实时到货", path=best_arrivals.PATH, host=_MAIN, system="V5")
_HISTORY = Board("派件地图（历史记录）", "设置/信息管理/派件地图", basis="修改时间",
                 path=maps.PATH, host=maps.HOST, system="HISTORY")
BOARDS = (
    Board("质量汇总看板(新)", "考核与异常/质量稽查（网点）/质量汇总看板(新)",
          path="/examineAndException/qualityInspect/summaryAppeal", host=_HONG, system="HONG-QIAO"),
    Board("投诉查询", "考核与异常/投诉(新)/投诉查询", basis="问题创建日期", max_days=7,
          path="/examineAndException/complaints/crmQuery", host=_CRM, system="CRM"),
    *(Board(**template, host=_MAIN, system="BI") for template in TEMPLATES),
    *(Board(s.name, s.menu, path=s.path, basis=s.basis, system=s.system,
            host={"V5": _MAIN, "CRM": _CRM, "HONG-QIAO": _HONG}[s.system])
      for s in lists.LISTINGS.values()),
    _ARRIVALS, _HISTORY,
)


class _Gate:
    def __init__(self, page, reader, spec, query):
        self.page, self.budget, self.spec, self.query = page, reader.budget, spec, query
        self.analysis = Analysis(spec) if spec.system == "BI" else None
        self.listing = lists.LISTINGS.get(spec.name)
        self.arrivals = best_arrivals.Arrivals() if spec == _ARRIVALS else None
        self.history = maps.History(reader) if spec == _HISTORY else None
        self.site = lists.site_context(reader) if self.listing in (lists.DISPATCH, lists.REQUEST) else None
        self.opened = False
        self.signed_in = False
        self.results = []
        self.failure = None

    def allow(self, req):
        url = urlsplit(req.url)
        if (url.scheme != "https" or url.netloc not in (_MAIN, self.spec.host)
                or req.frame.page != self.page):
            return ""
        path = url.path
        get = req.method == "GET"
        document = get and req.resource_type == "document"
        main = req.frame == self.page.main_frame
        if req.redirected_from:
            if (not main and self.analysis and document and not url.query and self.analysis.target_path == path
                    and req.frame.parent_frame == self.page.main_frame):
                return "document"
            return ""
        if self.history:
            if not main:
                if not self.opened or req.frame.parent_frame != self.page.main_frame:
                    return ""
                return self.history.allow(req, url, main)
            if url.netloc != _MAIN or url.fragment or document and self.opened:
                return ""
            if self.opened and path == maps.ISSUE:
                return self.history.allow(req, url, main)
        if self.analysis and (main or req.frame.parent_frame == self.page.main_frame):
            allowed = self.analysis.allow(req, url, main)
            if allowed:
                return allowed
        if url.netloc == _MAIN and main:
            if self.arrivals and self.opened and path in (best_arrivals.SCHEDULE, best_arrivals.ARRIVALS):
                return self.arrivals.allow(req, url)
            if (self.listing and self.spec.system == "V5" and self.opened and req.method == "POST"
                    and not url.query and path == self.listing.route and req.resource_type == "xhr"):
                return "query"
            if document and path == self.spec.path and not url.query:
                return "document"
            if _asset(req, path) or get and path in (BEST_MENU_PATH, BEST_SITE_PATH):
                return "application"
            if (self.spec.system in ("CRM", "HONG-QIAO") and req.method == "POST" and path == _SESSION
                    and req.resource_type == "xhr" and not url.query
                    and req.post_data_json == {"systemType": self.spec.system} and not self.opened):
                self.opened = True
                return "session"
        if (url.netloc != self.spec.host or not self.opened or main
                or req.frame.parent_frame != self.page.main_frame):
            return ""
        if _asset(req, path):
            return "asset"
        if self.spec.host == _CRM:
            if document and path == "/":
                return "document"
            if get and path == "/api/v1/user/proxy/login" and req.resource_type == "fetch" and not self.signed_in:
                return "sign-in"
            expected = self.listing.route if self.listing else _ISSUES
            if (self.signed_in and path == expected and not url.query and req.method == "POST"
                    and req.resource_type == "fetch"):
                return "query"
        if self.spec.host == _HONG:
            if document and path == ("/errorAppeal_v5.html" if self.listing else "/summary_v5.html"):
                return "document"
            if self.listing:
                if (req.method == "POST" and path == self.listing.route and not url.query
                        and req.resource_type == "xhr"):
                    return "query"
                return ""
            if (req.method == "POST" and path == _QUALITY and not url.query and req.post_data_json == {}
                    and req.resource_type in ("xhr", "fetch")):
                return "query"
        return ""

    def handle(self, route):
        try:
            kind = self.allow(route.request)
            if not kind or self.failure:
                route.abort()
                return
            # Do not allow the networking layer to follow an uninspected redirect.
            options = {}
            if kind == "query" and (self.arrivals or self.history):
                options["url"] = (self.arrivals or self.history).page_url(route.request, self.query)
            elif kind == "query" and self.listing:
                require(not self.results, code="PLATFORM_PAGE_CHANGED")
                options["post_data"] = lists.payload(
                    self.listing, self.site, route.request.post_data_json, self.query)
            elif kind == "query" and self.spec.host == _CRM:
                options["post_data"] = _complaint_request(route.request.post_data_json, self.query)
            response = route.fetch(max_redirects=0, max_retries=0, timeout=timeout_ms(self.budget), **options)
            try:
                if kind == "open-view":
                    self.analysis.redirect(route.request, response)
                    route.fulfill(response=response)
                    return
                if not 200 <= response.status < 300:
                    if kind not in ("asset", "application"):
                        self.failure = "AUTH_REQUIRED" if response.status in (401, 403) else "PLATFORM_REJECTED"
                    route.abort()
                    return
                if self.history and kind not in ("application", "asset"):
                    require(response.status == 200, code="PLATFORM_REJECTED")
                    if kind in ("history-session", "history-sites"):
                        self.history.accept(kind, response.json())
                    if kind == "history-frame":
                        require("text/html" in response.headers.get("content-type", ""), code="PLATFORM_PAGE_CHANGED")
                        route.fulfill(response=response, headers={**response.headers, "referrer-policy": "no-referrer"})
                        return
                if kind == "embed" or kind == "document" and self.spec.system in ("V5", "HISTORY"):
                    self.opened = True
                if kind == "schedule":
                    self.arrivals.accept(response.json())
                if kind == "widget":
                    pair = self.analysis.accept(route.request.frame, response.json())
                    if pair:
                        self.results.append(pair)
                if kind == "sign-in":
                    self.signed_in = True
                if kind == "query":
                    require(not self.results, code="PLATFORM_PAGE_CHANGED")
                    self.results.append((route.request.frame, response.json()))
                route.fulfill(response=response)
            finally:
                response.dispose()
        except Exception:
            self.failure = "PLATFORM_PAGE_CHANGED"
            try:
                route.abort()
            except Exception:
                pass

    def read(self):
        self.page.goto(BEST_ORIGIN + self.spec.path, wait_until="domcontentloaded", timeout=timeout_ms(self.budget, 16))
        if self.listing and self.listing.manual:
            # The declaration screen has two buttons. Only the single exact query action is safe.
            button = self.page.locator("button:visible").filter(has_text=re.compile(r"^\s*查\s*询\s*$"))
            button.first.wait_for(state="visible", timeout=timeout_ms(self.budget, 8))
            require(button.count() == 1 and not self.results and not self.failure, code="PLATFORM_PAGE_CHANGED")
            button.click(timeout=timeout_ms(self.budget, 4))
        while (not self.results or self.history and not self.history.ready) and not self.failure:
            self.page.wait_for_timeout(min(125, timeout_ms(self.budget)))
        require(not self.failure, code=self.failure)
        require(len(self.results) == 1 and self.opened, code="PLATFORM_PAGE_CHANGED")
        frame, body = self.results[0]
        require(urlsplit(frame.url).netloc == self.spec.host, code="AUTH_REQUIRED")
        if self.arrivals or self.history:
            data = (self.arrivals or self.history).render(frame, body, self.query, self.budget)
            require(not self.failure and len(self.results) == 1, code="PLATFORM_PAGE_CHANGED")
            return data
        if self.listing:
            require(self.spec.host != _CRM or self.signed_in, code="AUTH_REQUIRED")
            data = lists.render(frame, body, self.query, self.budget, self.listing, self.site, _complaint_block)
            require(not self.failure and len(self.results) == 1, code="PLATFORM_PAGE_CHANGED")
            return data
        if self.analysis:
            data = self.analysis.render(frame, body, self.query)
            require(not self.failure and len(self.results) == 1, code="PLATFORM_PAGE_CHANGED")
            return data
        if self.spec.host == _CRM:
            data = _complaint_view(frame, body, self.query, self.budget)
            require(not self.failure and len(self.results) == 1 and self.signed_in, code="PLATFORM_PAGE_CHANGED")
            return data
        if self.spec.host == _HONG:
            frame.locator("table tbody tr").nth(len(_TYPES) - 1).wait_for(
                state="attached", timeout=timeout_ms(self.budget, 5))
            view = frame.evaluate("""() => {
                const text = cell => cell.innerText.trim()
                return [Array.from(document.querySelectorAll('thead th'), text),
                        Array.from(document.querySelectorAll('table tbody tr'), r => Array.from(r.cells, text))]
            }""")
            require(not self.failure and len(self.results) == 1, code="PLATFORM_PAGE_CHANGED")
            return _quality(self.query, body, view)
        require(False, code="REPORT_NOT_ALLOWED")


def read_board(reader, spec, query):
    require(spec in BOARDS and spec in reader.available(), code="REPORT_NOT_ALLOWED")
    staff = reader.notice_user()
    with report_session(reader.broker, reader.budget) as context:
        _check_browser(context, reader, staff)
        gate = _Gate(context.new_page(), reader, spec, query)
        context.route("**/*", gate.handle)
        result = gate.read()
        _check_browser(context, reader, staff)
    require(reader.identity() == reader.scope and reader.notice_user() == staff, code="AUTH_REQUIRED")
    if gate.site:
        require(lists.site_context(reader) == gate.site, code="AUTH_REQUIRED")
    if gate.history:
        require(maps.current_site(reader) == gate.history.site, code="AUTH_REQUIRED")
    return result
