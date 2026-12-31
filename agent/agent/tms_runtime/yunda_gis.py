"""Yunda GIS site search. No address, map API, location or state-changing requests."""
from __future__ import annotations

from html import escape
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.report_browser import report_session, timeout_ms
from agent.tms_runtime.report_table import require, table
from agent.tms_runtime.session_support import YUNDA_USER_INFO_URL
from agent.tms_runtime.yunda_browser_identity import actor, check_browser
from agent.tms_runtime.yunda_service_reports import ServiceReport

HOST = "ky-map.yunda56.com"
_ORIGIN = "https://" + HOST
SITE = ServiceReport("GIS地图查询（本站）", "基础数据/GIS地图查询", host=HOST, path="/gisMap/map")
ENTRY = _ORIGIN + SITE.path + "?embed=1"
_START = _ORIGIN + "/kygis/oauth2/authorize/client"
_AUTH = "https://ky-sso.yunda56.com/oauth/authorize"
_CODE = _ORIGIN + "/kygis/oauth2/code/client"
_CALLBACK = _ORIGIN + "/callback"
_INFO = "/prod-api/getInfo"
_MENUS = "/prod-api/getRouters"
_SEARCH = "/prod-api/biz/gisMap/selectBranch"
_COLUMNS = (("code", "站点编码"), ("name", "站点名称"))
_HTML = "text/html; charset=utf-8"


def _redirect(response, url, expected, keys):
    location = urljoin(url, response.headers.get("Location", ""))
    u = urlsplit(location)
    require(response.status_code == 302 and not u.fragment and u._replace(query="").geturl() == expected
            and len(location) <= 8192 and location.isascii() and location.isprintable() and "\\" not in location,
            code="AUTH_REQUIRED")
    params = parse_qs(u.query, keep_blank_values=True)
    require(set(params) == keys and all(len(v) == 1 and v[0] for v in params.values()), code="AUTH_REQUIRED")
    return location, params


def _authorize(reader):
    # Use the same account session for the three known hops. Never let the browser follow a Location.
    def get(url):
        return reader.session.get(url, allow_redirects=False, headers={"Referer": ENTRY},
                                  timeout=reader.budget.remaining())

    first, params = _redirect(get(_START), _START, _AUTH, {
        "client_id", "response_type", "redirect_uri", "scope", "state", "code_challenge", "code_challenge_method"})
    require(params["response_type"] == ["code"] and params["redirect_uri"] == [_CODE] and params["scope"] == ["all"]
            and params["code_challenge_method"] == ["S256"]
            and re.fullmatch(r"[a-zA-Z0-9_-]{16}", params["client_id"][0]), code="AUTH_REQUIRED")
    code, binding = _redirect(get(first), first, _CODE, {"code", "state"})
    require(binding["state"] == params["state"], code="AUTH_REQUIRED")
    callback, _ = _redirect(get(code), code, _CALLBACK, {"token"})
    page = get(callback)
    require(page.status_code == 200 and not page.is_redirect and page.url == callback
            and b"/static/js/" in page.content, code="AUTH_REQUIRED")
    return callback, page.content


def _site(body, scope):
    require(isinstance(body, dict) and body.get("code") == 200 and body.get("msg") == "查询成功",
            code="PLATFORM_REJECTED")
    rows = body.get("rows")
    require(set(body) == {"code", "msg", "total", "rows"} and isinstance(rows, list) and type(body["total"]) is int
            and body["total"] == len(rows) and 0 < len(rows) <= 5)
    require(all(isinstance(row, dict) and set(row) == {"code", "name"}
                and isinstance(row["name"], str) and row["name"].strip() and row["name"].isprintable()
                and isinstance(row["code"], str) and re.fullmatch(r"[0-9]{8}", row["code"]) for row in rows))
    expected = {"code": scope["websiteCode"], "name": scope["orgName"]}
    matches = [row for row in rows if row["code"] == expected["code"] or row["name"] == expected["name"]]
    require(matches == [expected], code="ACCOUNT_PLATFORM_MISMATCH")
    return expected


class _Gate:
    def __init__(self, reader, original, page, staff):
        self.reader, self.original, self.page, self.staff = reader, original, page, staff
        self.budget = reader.budget
        self.opened = self.at_callback = self.matched = self.menus = self.requested = False
        self.pending = self.result = self.failure = None

    def allow(self, req):
        u = urlsplit(req.url)
        if (req.method != "GET" or req.redirected_from or req.frame != self.page.main_frame or req.post_data
                or u.scheme != "https" or u.netloc != HOST or u.fragment):
            return None
        kind = req.resource_type
        if kind == "document":
            if not self.opened and req.url == ENTRY:
                return "entry"
            if self.opened and not self.at_callback:
                if self.pending is None and req.url == _START:
                    return "authorize"
                if self.pending and req.url == self.pending[0]:
                    return "callback"
            return None
        if (self.opened and not u.query and kind in ("script", "stylesheet", "font")
                and re.fullmatch(r"/static/(?:js|assets|css|fonts)/[A-Za-z0-9_-]{1,85}\.(?:js|css|woff2?)", u.path)):
            return "asset"
        if not self.at_callback or kind != "xhr":
            return None
        if not u.query and u.path == _INFO and not self.matched:
            return "identity"
        if not u.query and u.path == _MENUS and self.matched and not self.menus:
            return "menus"
        if self.matched and self.menus and self.requested and self.result is None and u.path == _SEARCH:
            params = parse_qs(u.query, keep_blank_values=True)
            if params == {"name": [self.reader.scope["orgName"]], "pageNum": ["1"], "pageSize": ["5"], "sjgs": ["7"]}:
                return "site"
        return None

    def accept(self, kind, response):
        require(response.status == 200, code="PLATFORM_REJECTED")
        if kind == "asset":
            return
        body = response.json()
        if kind == "site":
            self.result = _site(body, self.reader.scope)
            return
        require(isinstance(body, dict) and body.get("code") == 200, code="AUTH_REQUIRED")
        if kind == "identity":
            require(isinstance(body.get("user"), dict) and body["user"].get("userName") == self.staff,
                    code="AUTH_REQUIRED")
            self.matched = True
        elif kind == "menus":
            self.menus = True

    def handle(self, route):
        try:
            kind = self.allow(route.request)
            if not kind or self.failure:
                route.abort()
                return
            if kind == "entry":
                self.opened = True
                route.fulfill(content_type=_HTML, body=self.original.content)
                return
            if kind == "authorize":
                self.pending = _authorize(self.reader)
                # Keep the callback in memory and allow it exactly once. Do not persist a browser profile.
                route.fulfill(content_type=_HTML, body='<meta http-equiv="refresh" content="0;url='
                              + escape(self.pending[0], quote=True) + '">')
                return
            if kind == "callback":
                self.at_callback = True
                _, content = self.pending
                self.pending = None
                route.fulfill(content_type=_HTML, headers={"Referrer-Policy": "no-referrer"}, body=content)
                return
            reply = route.fetch(max_redirects=0, max_retries=0, timeout=timeout_ms(self.budget))
            try:
                self.accept(kind, reply)
                route.fulfill(response=reply)
            finally:
                reply.dispose()
        except Exception as exc:
            self.failure = exc.code if isinstance(exc, DirectBusinessError) else "PLATFORM_PAGE_CHANGED"
            try:
                route.abort()
            except Exception:
                pass

    def _wait(self, ready):
        while not self.failure and not ready():
            self.page.wait_for_timeout(min(100, timeout_ms(self.budget)))
        require(not self.failure, code=self.failure)

    def read(self, query):
        page = self.page
        page.goto(ENTRY, wait_until="domcontentloaded", timeout=timeout_ms(self.budget, 16))
        tab = page.locator("[role=tab]:visible").filter(has_text=re.compile(r"^\s*网点查询\s*$"))
        self._wait(lambda: self.menus and tab.count())
        require(self.matched and tab.count() == 1, code="AUTH_REQUIRED")
        tab.click(timeout=timeout_ms(self.budget, 4))
        field = page.locator("input:visible")
        search = page.locator("button:visible").filter(has_text=re.compile(r"^\s*查\s*询\s*$"))
        self._wait(lambda: field.count() == 1 and "网点" in (field.get_attribute("placeholder") or ""))
        require(search.count() == 1 and not field.input_value(), code="PLATFORM_PAGE_CHANGED")
        site = self.reader.scope["orgName"]
        # The original control searches on the input event. A click would send a second lookup.
        self.requested = True
        field.fill(site, timeout=timeout_ms(self.budget, 4))
        self._wait(lambda: self.result is not None)
        page.wait_for_function(_VISIBLE, arg=[self.result["code"], self.result["name"]],
                               timeout=timeout_ms(self.budget, 4))
        u = urlsplit(page.url)
        require(not self.failure and u.scheme == "https" and u.netloc == HOST and field.input_value() == site,
                code="PLATFORM_PAGE_CHANGED")
        return table(query, _COLUMNS, [self.result], 1)


# Element UI renders separate header and body tables. Check both without returning any other candidate.
_VISIBLE = """([code,name]) => {
  const all = selector => Array.from(document.querySelectorAll(selector)).filter(e=>e.offsetWidth && e.offsetHeight);
  const headers = all('table th').map(e=>e.innerText.trim());
  const rows = all('table tbody tr').map(tr=>Array.from(tr.querySelectorAll('td')).map(td=>td.innerText.trim()));
  const sites = rows.filter(r=>r[0]===code || r[1]===name);
  return headers.length===2 && headers[0]==='站点编码' && headers[1]==='站点名称' &&
    sites.length===1 && sites[0].length===2 && sites[0][0]===code && sites[0][1]===name;
}"""


def read(reader, original, query):
    require(reader.broker and original.url == ENTRY and SITE in reader.available()
            and not {"date_from", "date_to", "waybill_no", "destination"} & query.keys(), code="REPORT_NOT_ALLOWED")
    require(query["page"] == 1, code="PAGE_OUT_OF_BOUNDS")
    require(re.fullmatch(r"[一-鿿A-Za-z0-9（）()-]{2,36}", reader.scope["orgName"])
            and re.fullmatch(r"[0-9]{8}", reader.scope["websiteCode"]), code="AUTH_REQUIRED")
    staff = actor(reader.get(YUNDA_USER_INFO_URL), reader.scope)
    with report_session(reader.broker, reader.budget) as context:
        check_browser(context, reader, staff)
        gate = _Gate(reader, original, context.new_page(), staff)
        context.route("**/*", gate.handle)
        result = gate.read(query)
        check_browser(context, reader, staff)
    require(actor(reader.get(YUNDA_USER_INFO_URL), reader.scope) == staff, code="AUTH_REQUIRED")
    return result
