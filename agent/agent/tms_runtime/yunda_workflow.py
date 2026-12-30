"""Yunda workflow dashboard. Only retrieve the signed-in person's counters, never open a task."""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urljoin, urlsplit

from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.report_browser import report_session, timeout_ms
from agent.tms_runtime.report_table import require, table
from agent.tms_runtime.session_support import YUNDA_BASE_ORIGIN, YUNDA_USER_INFO_URL
from agent.tms_runtime.yunda_service_reports import ServiceReport


HOST = "soa-flow.yunda56.com"
COUNTS = ServiceReport("流程审批（本人计数）", "待办平台/流程审批", host=HOST, path="/yzj/flowApprove")
_ORIGIN = "https://" + HOST
_CALLBACK = _ORIGIN + "/sso"
_LOGIN = "/prod-api/jwt/authorize/login"
_INFO = "/prod-api/getInfo"
_TOTALS = "/prod-api/bpm/countMyBpmFlows"
_COLUMNS = (
    ("waitProcessCount", "待审批"),
    ("finishedProcessCount", "已处理"),
    ("finishedProcessCountToDay", "今日已处理"),
    ("myStartCount", "我发起"),
    ("myStartCountToday", "今日我发起"),
)


def matches(url):
    return url == _ORIGIN + COUNTS.path + "?menuHidden=1"


def _actor(details, scope):
    require(isinstance(details, dict) and isinstance(details.get("username"), str) and details["username"].strip()
            and all(details.get(k) is True for k in ("enabled", "accountNonExpired", "accountNonLocked"))
            and all(details.get(k) and details[k] == scope[k] for k in ("orgCode", "websiteCode", "orgName")),
            code="AUTH_REQUIRED")
    return details["username"]


def _check(context, reader, staff):
    reply = context.request.get(YUNDA_USER_INFO_URL, headers={
        "X-Requested-With": "XMLHttpRequest", "Referer": YUNDA_BASE_ORIGIN + "/",
    }, max_redirects=0, timeout=timeout_ms(reader.budget, 6))
    try:
        require(reply.status == 200, code="AUTH_REQUIRED")
        body = reply.json()
        require(isinstance(body, dict) and body.get("code") == 200
                and _actor(body.get("details"), reader.scope) == staff, code="AUTH_REQUIRED")
    finally:
        reply.dispose()


def _row(body):
    require(isinstance(body, dict) and body.get("code") == 200, code="PLATFORM_REJECTED")
    data = body.get("data")
    require(isinstance(data, dict) and all(
        type(data.get(field)) in (str, int) and re.fullmatch("[0-9]{1,10}", str(data[field]))
        for field, _ in _COLUMNS))
    result = {field: int(data[field]) for field, _ in _COLUMNS}
    require(result["finishedProcessCountToDay"] <= result["finishedProcessCount"]
            and result["myStartCountToday"] <= result["myStartCount"])
    return result


def _authorize(params):
    # The original SPA uses its registered callback as the first, valueless query key.
    return (set(params) == {_CALLBACK, "client_id", "response_type", "scope"} and params[_CALLBACK] == [""]
            and params["response_type"] == ["code"] and params["scope"] == ["all"]
            and len(params["client_id"]) == 1 and re.fullmatch(r"[a-zA-Z0-9_-]{16}", params["client_id"][0]))


def _callback(url):
    u = urlsplit(url)
    params = parse_qs(u.query, keep_blank_values=True)
    return (u._replace(query="").geturl() == _CALLBACK and set(params) == {"code"}
            and len(params["code"]) == 1 and bool(params["code"][0]))


def _asset(kind, path):
    suffix = {"script": "js", "stylesheet": "css", "font": "woff2?|ttf"}.get(kind)
    return (suffix and ".." not in path and re.fullmatch(
        r"/(?:static/(?:js|css|fonts?)/|js/)[a-zA-Z0-9_.~-]{1,230}\.(?:" + suffix + ")", path))


class _Gate:
    def __init__(self, page, original, staff, budget):
        self.page, self.original, self.staff, self.budget = page, original, staff, budget
        self.opened = self.authorized = self.login = self.matched = False
        self.result = self.failure = None

    def allow(self, request):
        u = urlsplit(request.url)
        if request.method != "GET" or u.scheme != "https" or u.fragment or request.frame != self.page.main_frame:
            return None
        kind = request.resource_type
        params = parse_qs(u.query, keep_blank_values=True)
        if u.netloc == "ky-sso.yunda56.com":
            if (self.opened and not self.authorized and u.path == "/oauth/authorize" and kind == "document"
                    and _authorize(params)):
                return "authorize"
            return None
        if u.netloc != HOST:
            return None
        if kind == "document" and not self.opened and request.url == self.original.url:
            return "entry"
        if self.opened and not u.query and _asset(kind, u.path):
            return "asset"
        if not self.authorized or kind != "xhr":
            return None
        if u.path == _LOGIN and not self.login and set(params) == {"code"} and len(params["code"]) == 1 and params["code"][0]:
            return "login"
        if not u.query and self.login:
            if u.path == _INFO and not self.matched:
                return "actor"
            if u.path == "/prod-api/getRouters":
                return "menus"
            if u.path == _TOTALS and self.matched and self.result is None:
                return "counts"
        return None

    def accept(self, kind, url, reply):
        if kind == "authorize":
            require(reply.status == 302 and _callback(urljoin(url, reply.headers.get("location", ""))),
                    code="AUTH_REQUIRED")
            self.authorized = True
            return
        require(reply.status == 200, code="AUTH_REQUIRED" if kind in ("login", "actor") else "PLATFORM_REJECTED")
        if kind == "login":
            self.login = True
        elif kind == "actor":
            body = reply.json()
            require(isinstance(body, dict) and body.get("code") == 200 and isinstance(body.get("user"), dict)
                    and body["user"].get("userName") == self.staff and body["user"].get("userId") == self.staff,
                    code="AUTH_REQUIRED")
            self.matched = True
        elif kind == "counts":
            self.result = _row(reply.json())

    def handle(self, route):
        try:
            kind = self.allow(route.request)
            if not kind or self.failure:
                route.abort()
                return
            if kind == "entry":
                self.opened = True
                route.fulfill(status=200, content_type="text/html; charset=utf-8", body=self.original.content)
                return
            reply = route.fetch(max_redirects=0, max_retries=0, timeout=timeout_ms(self.budget))
            try:
                self.accept(kind, route.request.url, reply)
                route.fulfill(response=reply)
            finally:
                reply.dispose()
        except Exception as exc:
            self.failure = exc.code if isinstance(exc, DirectBusinessError) else "PLATFORM_PAGE_CHANGED"
            try:
                route.abort()
            except Exception:
                pass

    def read(self, query):
        self.page.goto(self.original.url, wait_until="domcontentloaded", timeout=timeout_ms(self.budget, 16))
        while self.result is None and not self.failure:
            self.page.wait_for_timeout(min(120, timeout_ms(self.budget)))
        require(not self.failure, code=self.failure)
        require(self.authorized and self.login and self.matched and self.result is not None, code="AUTH_REQUIRED")
        self.page.locator(".el-tabs__item").filter(has_text="待审批").first.wait_for(
            state="attached", timeout=timeout_ms(self.budget, 5))
        u = urlsplit(self.page.url)
        require(not self.failure and u.scheme == "https" and u.netloc == HOST, code="AUTH_REQUIRED")
        return table(query, _COLUMNS, [self.result], 1)


def read(reader, original, query):
    require(reader.broker and matches(original.url) and COUNTS in reader.available(), code="REPORT_NOT_ALLOWED")
    staff = _actor(reader.get(YUNDA_USER_INFO_URL), reader.scope)
    with report_session(reader.broker, reader.budget) as context:
        _check(context, reader, staff)
        gate = _Gate(context.new_page(), original, staff, reader.budget)
        context.route("**/*", gate.handle)
        result = gate.read(query)
        _check(context, reader, staff)
    require(_actor(reader.get(YUNDA_USER_INFO_URL), reader.scope) == staff, code="AUTH_REQUIRED")
    return result
