"""Yunda's signed-in menu and fixed business tables. Never accept URLs or platform forms."""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from html.parser import HTMLParser
import json
import re
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

from agent.tms_runtime import reports_yunda_finance as finance, yunda_gis as gis, yunda_number_filter as number_filter
from agent.tms_runtime import yunda_service_reports as service, yunda_signed_scans as sign_scans, yunda_workflow as workflow
from agent.tms_runtime import tracking_reports as tracking, yunda_site_quotes as quotes
from agent.tms_runtime.report_table import SNAPSHOT_REPORTS, SNAPSHOT_SIZE, Report, require, snapshot_table, table, unique
from agent.tms_runtime.scripts.yunda_original_data import require_yunda_result
from agent.tms_runtime.scripts.yunda_send_waybills import _complete_page_shape
from agent.tms_runtime.session_broker import get_session_broker
from agent.tms_runtime.session_support import YUNDA_BASE_ORIGIN, YUNDA_USER_INFO_URL
from agent.tms_runtime.yunda_report_catalog import FORMS
from shared.platform_reports import PAGE_SIZE

_MENU = f"{YUNDA_BASE_ORIGIN}/client/user/menu"
_SSO = ("ky-sso.yunda56.com", "/oauth/authorize")
_CALLBACKS = {
    "kyzc.yunda56.com:8090": ("/kyzc/sso/callback",),
    "ohms.yunda56.com:28090": ("/ohms/callback",),
    "kycrm.yunda56.com": ("/ky_crm/public/index.php/index/login/index.html", "/ky_crm/public/index.php/index/sso/login"),
    "kyoms.yunda56.com": ("/ky_oms/public/index.php/ky_oms/public/index.php/login/sso_index.html",
                          "/ky_oms/public/index.php/login/sso_login", "/ky_oms/public/index.php/order/index.html"),
    "rpts-kyrpts.yunda56.com:8081": ("/kyrpts/IPG/sso_new",
        "/kyrpts/page/kywdop/mrt_brch_frgt/mrt_s_brch_frgt_amt_tot"),
    "zhfb.yunda56.com:8182": ("/ylms/callback",),
    "ky-yfkweb.yunda56.com": ("/ydkyyfk/sso/callback", "/ydkyyfk/"),
    "ky-jsrpt.yunda56.com": ("/kysetl_rpt/sso/callback", "/kysetl_rpt/"),
    "kyinms.yunda56.com": (),
    "kyproblem.yunda56.com": (),
    "kynbsw.yunda56.com": (),
    service.MESSAGES: (),
    service.COD: (),
    workflow.HOST: (),
    gis.HOST: (),
    quotes.HOST: (quotes.CALLBACK, quotes.LANDING),
    finance.HOST: ("/export/login", finance.PUBLIC),
}


@dataclass(frozen=True, kw_only=True)
class Form(Report):
    host: str
    path: str
    route: str
    columns: tuple
    method: str = "POST"
    constants: tuple = ()
    bind: tuple = ()
    blank: str = ""
    start: tuple = ()
    end: tuple = ()
    paging: str = "page"
    size: int = PAGE_SIZE
    closing_time: str = ""

    def payload(self, query, info):
        if "waybill_no" in query:
            require(self.waybill and self.name in number_filter.REPORTS, code="REPORT_NOT_ALLOWED")
            return number_filter.REPORTS[self.name].payload(query["waybill_no"])
        form = dict.fromkeys(self.blank.split(), "")
        form.update(self.constants)
        for key, source in self.bind:
            require(info.get(source), code="AUTH_REQUIRED")
            form[key] = info[source]
        if self.start:
            first, last = query["date_from"], query["date_to"]
            if self.closing_time:
                last = (date.fromisoformat(last) + timedelta(days=1)).isoformat()
            for fields, day in ((self.start, first), (self.end, last)):
                for key, suffix in fields:
                    form[key] = day + suffix
        page = query["page"]
        if self.name in ("到付代收", "网点查询"):
            require(page == 1, code="PAGE_OUT_OF_BOUNDS")
        if self.name == "网点查询":
            return form
        if self.name == "对赌返利报表":
            form = {"search_condition": json.dumps(form, ensure_ascii=False, separators=(",", ":"))}
        if self.paging == "offset":
            if self.name in sign_scans.KINDS:
                form.update(limit=sign_scans.PAGE_LIMIT, offset=0)
            elif self.name in SNAPSHOT_REPORTS:
                form.update(limit=SNAPSHOT_SIZE, offset=0)
            else:
                form.update(limit=self.size, offset=(page - 1) * self.size)
        elif self.paging in ("pageNumber", "pageNum"):
            form.update({self.paging: page, "pageSize": self.size})
        else:
            require(self.paging == "page")
            form.update(page=page, rows=self.size)
        return form


_FORMS = tuple(Form(**item) for item in FORMS)
_SIGNS = sign_scans.variants(unique(item for item in _FORMS if item.name == sign_scans.BASE))
REPORTS = (*_FORMS, *_SIGNS, *finance.REPORTS, *service.REPORTS, quotes.LIST, gis.SITE, workflow.COUNTS, tracking.YUNDA)


def _nodes(children, parents=()):
    require(isinstance(children, list))
    for node in children:
        require(isinstance(node, dict))
        if node.get("disabled") or node.get("hidden") or node.get("enabled") is False:
            continue
        path = (*parents, str(node.get("name") or "").strip())
        if node.get("children"):
            yield from _nodes(node["children"], path)
        elif node.get("outResourceUrl"):
            yield "/".join(path), node["outResourceUrl"]


def _match(spec, url):
    if spec == gis.SITE:
        return url == gis.ENTRY
    if spec == quotes.LIST:
        return url == quotes.ENTRY
    if spec == workflow.COUNTS:
        return workflow.matches(url)
    if isinstance(spec, finance.Finance):
        return spec.matches(url)
    parsed = urlsplit(url)
    if spec.name == "查看留言":
        return (parsed._replace(fragment="").geturl() == _NOTICE + "index.html"
                and parsed.fragment.partition("?")[0] == "/inline/seemsg")
    return (spec.host in _CALLBACKS and parsed.scheme == "https" and parsed.netloc == spec.host
            and parsed.path == spec.path and not parsed.fragment and not parsed.username)


def _load_page(session, budget, spec, entry):
    """Resolve a bounded, known SSO chain. A wrong landing page never becomes query data."""
    require(_match(spec, entry), code="REPORT_NOT_ALLOWED")
    target = _NOTICE + "index.html" if spec.name == "查看留言" else entry
    reset = False
    quotes_callback = False
    for _ in range(9):
        u = urlsplit(target)
        # The finance SPA selects its tab in a browser-only fragment. It never belongs on the
        # network or in a Referer. The menu, authorized tab and response schema are checked separately.
        if (isinstance(spec, finance.Finance) and u.netloc == finance.HOST and u.path == finance.PUBLIC
                and u.fragment.startswith("/")):
            u = u._replace(fragment="")
            target = u.geturl()
        require(u.scheme == "https" and not u.username and not u.fragment
                and ((u.netloc, u.path) == _SSO
                     or u.netloc == spec.host and u.path in (spec.path, *_CALLBACKS[spec.host])),
                code="AUTH_REQUIRED")
        response = session.get(target, allow_redirects=False, timeout=budget.remaining(),
                               headers={"Referer": YUNDA_BASE_ORIGIN + "/"})
        if response.is_redirect:
            quotes_callback = (spec == quotes.LIST and u.netloc == quotes.HOST and u.path == quotes.CALLBACK)
            target = urljoin(target, response.headers["Location"])
            continue
        # This SSO callback sometimes lands on a missing index. Only reopen the exact
        # original menu, once. A 404 on the report itself is never an empty result.
        if (quotes_callback and response.status_code == 404 and target == quotes.ORIGIN + quotes.LANDING
                and not reset):
            reset, target = True, entry
            continue
        require(response.status_code == 200 and u.netloc == spec.host, code="AUTH_REQUIRED")
        if u.path == (finance.PUBLIC if isinstance(spec, finance.Finance) else spec.path):
            require(response.content and len(response.content) > 500, code="PLATFORM_PAGE_CHANGED")
            return response
        # Several modules land on their own default view after a successful SSO.
        # Open the very same original entry once with that session.
        require(not reset, code="AUTH_REQUIRED")
        reset, target = True, _NOTICE + "index.html" if spec.name == "查看留言" else entry
    require(False, code="AUTH_REQUIRED")


class _CenterField(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "input" and values.get("name") == "center_site" and "disabled" in values:
            self.values.append(values.get("value"))


def _filing_fields(session, budget, page, headers, query, scope):
    # This report is a shared builder. Require the current page definition and the exact reviewed fields.
    require(parse_qs(urlsplit(page.url).query).get("page") == ["brch_appl_info"], code="REPORT_NOT_ALLOWED")
    response = session.post("https://rpts-kyrpts.yunda56.com:8081/kyrpts/rpt_crt/getData",
                            headers=headers, data={"page_key": "brch_appl_info"},
                            timeout=budget.remaining(), allow_redirects=False)
    require(response.status_code == 200 and not response.is_redirect, code="PLATFORM_REJECTED")
    data = response.json()
    if isinstance(data, str):
        data = json.loads(unquote(data))
    columns = ("grtr_dist_nm provincename_b one_grd_dbct_nm org_nm brch_cd frgt_typ pkg_lod_typ "
               "pick_rcv_wgt img_id enclos_id approvever end_date process_id vld_end_tm rmk if_nm_unit "
               "data_src mod_pers mod_tm id").split()
    # The page descriptor uses an opaque identifier. The query button always sends the fixed
    # business table shown below. Never substitute a table or a column supplied by the caller.
    require(isinstance(data, dict) and isinstance(data.get("tableName"), str) and len(data["tableName"]) == 32
            and data.get("database") == "kyrpt"
            and [field.get("name") for field in data.get("exampleNewData", [])] == columns,
            code="PLATFORM_PAGE_CHANGED")
    span = query["date_from"] + " 00:00:00 ~ " + query["date_to"] + " 23:59:59"
    filters = []
    for name in ("grtr_dist", "prov", "bm", "brch_cd", "brch_frgt_typ", "process_id", "end_date", "if_nm_unit"):
        item = {"name": name, "value": {"brch_cd": scope["websiteCode"], "if_nm_unit": "0"}.get(name, ""),
                "symb": "=", "tbas": ""}
        if name in ("brch_frgt_typ", "process_id", "if_nm_unit"):
            item["fanwei_type"] = "1"
        if name == "end_date":
            item.update(value=span, symb="between", tbas="a")
        filters.append(item)
    hidden = {"pick_rcv_wgt", "enclos_id", "id"}
    return {"database": "kyrpt", "tableName": "dms_deg_info", "tilte_name": "#".join(columns),
            "tilte_name_hide": "#".join(name if name in hidden else "" for name in columns),
            "sel_parm_json": json.dumps(filters, separators=(",", ":"))}


def _page_fields(spec, page):
    if spec.name == "第三方商家审核":
        parser = _CenterField()
        parser.feed(page.content.decode("utf-8-sig"))
        parser.close()
        center = unique(parser.values)
        require(isinstance(center, str) and re.fullmatch(r"[一-鿿]{2,30}[(][0-9]{8}[)]", center),
                code="PLATFORM_PAGE_CHANGED")
        return {"center_site": center}
    if spec.name == "营销劵交易明细表":
        codes = set(re.findall(r"(?<![0-9])([0-9]{5}:营销子账户)", page.content.decode("utf-8-sig")))
        return {"subName": unique(codes)}
    return {}


def _report_page(spec, response, scope):
    if spec.name == "商家余量（新）" and response.status_code == 400 and not response.is_redirect:
        answer = json.loads(response.content.decode("utf-8-sig"))
        # This one page uses an HTTP 400 for its explicit empty-result notice.
        require(isinstance(answer, dict) and answer.get("error_code") == 40000
                and answer.get("message") == "当前查询条件下没有商家信息！"
                and not ({"data", "total", "rows", "error"} & answer.keys()), code="PLATFORM_REJECTED")
        return [], 0
    if spec.name == "到付代收":
        # This lookup otherwise includes payment settings and balances of unrelated sites.
        rows, total = _decode(response)
        require(type(total) is int and total in (0, 1) and len(rows) == total and all(
            isinstance(row, dict) and str(row.get("bm")) == scope["websiteCode"] and row.get("mc") == scope["orgName"]
            for row in rows), code="ACCOUNT_PLATFORM_MISMATCH")
        return rows, total
    if spec.name == "网点查询":
        require(response.status_code == 200 and not response.is_redirect, code="PLATFORM_REJECTED")
        site = json.loads(response.content.decode("utf-8-sig"), parse_float=str)
        require(isinstance(site, dict) and str(site.get("bm")) == scope["websiteCode"]
                and site.get("mc") == scope["orgName"] and not site.get("error"), code="ACCOUNT_PLATFORM_MISMATCH")
        return [site], 1
    return _decode(response)


def _decode(response):
    require(response.status_code == 200 and not response.is_redirect, code="PLATFORM_REJECTED")
    body = json.loads(response.content.decode("utf-8-sig"), parse_float=str)
    require(isinstance(body, dict))
    require_yunda_result(body)
    for obj in (body, body.get("data")):
        if isinstance(obj, dict):
            for key in ("ok", "success"):
                if key in obj:
                    require(obj[key] is True or obj[key] == "true", code="PLATFORM_REJECTED")
            require(not obj.get("error"), code="PLATFORM_REJECTED")
    if "code" in body:
        require(str(body["code"]) in {"0", "200"}, code="PLATFORM_REJECTED")
    return _complete_page_shape(body)


def _trial_history(rows, query, site):
    # Only previously imported rows in the current site's history tab, never a new quote.
    require(query["date_from"] == query["date_to"], code="REPORT_NOT_ALLOWED")
    for row in rows:
        require(row.get("Create_Site") in (site["websiteCode"], site["orgName"], site["orgAndCode"])
                and ("Create_Site_Code" not in row or str(row["Create_Site_Code"]) == site["websiteCode"]),
                code="ACCOUNT_PLATFORM_MISMATCH")
        stamp = row.get("Create_Time")
        require(isinstance(stamp, str) and re.fullmatch(r"\d{4}-\d\d-\d\d (?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d", stamp)
                and stamp[:10] == query["date_from"])


def _problem_sites(row):
    """The two original notification columns use a literal HTML line break for each site."""
    clean = dict(row)
    lengths = []
    for key in ("recv_site_id", "recv_site_nm_arr"):
        value = row.get(key)
        if value is not None:
            require(isinstance(value, str))
            parts = [part.strip() for part in re.split(r"<br\s*/?>", value, flags=re.I) if part.strip()]
            lengths.append(len(parts))
            clean[key] = "、".join(parts)
    require(len(set(lengths)) <= 1)
    return clean


_FORECAST = frozenset({"网点派件量预测主单表", "网点派件量预测子单表"})


def _forecast_scope(session, origin, headers, budget, info):
    """The empty default form can return a national report. Always pin the current branch."""
    require(origin == "https://rpts-kyrpts.yunda56.com:8081", code="REPORT_NOT_ALLOWED")
    page = session.get(origin + "/kyrpts/commoncontroller/getMoreUserRightsParams", headers=headers,
                       timeout=budget.remaining(), allow_redirects=False)
    require(page.status_code == 200 and not page.is_redirect, code="AUTH_REQUIRED")
    rights = page.json()
    code = info["websiteCode"]
    require(re.fullmatch(r"[0-9]{8}", code) and isinstance(rights, dict)
            and rights.get("deptCode") == code and rights.get("brch_id") == f"'{code}'",
            code="REPORT_NOT_ALLOWED")
    return {"brch_id": rights["brch_id"], "dest_brch": code}


def _check_forecast(rows, query, info):
    # 原站在一级网点名后附加下属网点名。
    for row in rows:
        name = row.get("dest_brch_name")
        require(isinstance(name, str) and name.startswith(info["orgName"])
                and query["date_from"] <= str(row.get("due_delv_dt"))[:10] <= query["date_to"])


_NOTICE = "https://kynbsw.yunda56.com/ky_zdly_new/public/"
_NOTICE_API = _NOTICE + "index.php/"


def _notice_login(session, budget, response):
    """Follow the inbox's original login challenge once, without forwarding the SPA fragment."""
    body = response.json()
    require(isinstance(body, dict) and body.get("error_code") == 9901
            and isinstance(body.get("data"), dict)
            and body["data"].get("redirect_url") == _NOTICE_API + "jwt_new", code="AUTH_REQUIRED")
    target = _NOTICE_API + "jwt_new"
    callback = _NOTICE_API + "get_token"
    page = _NOTICE + "index.html"
    for step, expected in enumerate((target, "https://" + "".join(_SSO), callback, page)):
        u = urlsplit(target)
        require(u._replace(query="", fragment="").geturl() == expected
                and (not u.fragment or step == 3), code="AUTH_REQUIRED")
        if step == 1:
            fields = parse_qs(u.query, keep_blank_values=True)
            require(fields.get("redirect_uri") == [callback] and all(len(v) == 1 for v in fields.values()),
                    code="AUTH_REQUIRED")
        elif step == 2:
            require(u.query, code="AUTH_REQUIRED")
        else:
            require(not u.query, code="AUTH_REQUIRED")
        response = session.get(u._replace(fragment="").geturl(), headers={"Referer": page},
                               timeout=budget.remaining(), allow_redirects=False)
        if step == 3:
            require(response.status_code == 200 and not response.is_redirect, code="AUTH_REQUIRED")
        else:
            require(response.status_code == 302 and response.is_redirect, code="AUTH_REQUIRED")
            target = urljoin(target, response.headers["Location"])


def _notice_identity(response, scope):
    require(response.status_code == 200 and not response.is_redirect, code="AUTH_REQUIRED")
    body = response.json()
    require(isinstance(body, dict) and body.get("code") == 200 and not body.get("error")
            and isinstance(body.get("data"), dict), code="AUTH_REQUIRED")
    user = body["data"]
    require(str(user.get("site_code")) == scope["websiteCode"] and user.get("site_name") == scope["orgName"]
            and str(user.get("dept_code")) == scope["orgCode"]
            and type(user.get("uid")) is int and user["uid"] > 0, code="ACCOUNT_PLATFORM_MISMATCH")
    return user["uid"]


def _notice_rows(session, budget, headers, payload, scope):
    """Only the received list. Never open a message or acknowledge its receipt."""
    def post(route, data):
        return session.post(_NOTICE_API + route, headers=headers, timeout=budget.remaining(),
                            allow_redirects=False, data=data)

    actor = None
    for attempt in range(2):
        auth = post("index/index/get_user_info", {})
        if auth.status_code == 401 and not attempt:
            _notice_login(session, budget, auth)
            continue
        seen = _notice_identity(auth, scope)
        require(actor in (None, seen), code="ACCOUNT_PLATFORM_MISMATCH")
        actor = seen
        response = post("index/message/index", payload)
        if response.status_code == 401 and not attempt:
            _notice_login(session, budget, response)
            continue
        require(response.status_code == 200 and not response.is_redirect, code="PLATFORM_REJECTED")
        body = json.loads(response.content.decode("utf-8-sig"), parse_float=str)
        require(isinstance(body, dict) and type(body.get("code")) is int and body["code"] == 1
                and body.get("message") == "查询成功" and not body.get("error")
                and isinstance(body.get("data"), dict) and {"total", "rows"} <= body["data"].keys(),
                code="PLATFORM_REJECTED")
        rows, total = _complete_page_shape(body)
        for row in rows:
            require(str(row.get("receive_gs_bm")) == scope["websiteCode"]
                    and row.get("receive_gs_mc") == scope["orgName"], code="ACCOUNT_PLATFORM_MISMATCH")
            stamp = row.get("create_time")
            require(isinstance(stamp, str) and re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", stamp)
                    and payload["start_date"] <= stamp <= payload["end_date"])
        require(_notice_identity(post("index/index/get_user_info", {}), scope) == actor,
                code="ACCOUNT_PLATFORM_MISMATCH")
        return rows, total
    require(False, code="AUTH_REQUIRED")


class Reader:
    def __init__(self, session, budget, broker=None):
        self.broker = broker
        self.session = session
        self.budget = budget
        self.scope = self.identity()
        self.pages = {}
        for menu, entry in _nodes(self.get(_MENU)["children"]):
            self.pages.setdefault(menu, []).append(entry)

    def get(self, url):
        response = self.session.get(url, timeout=self.budget.remaining(), allow_redirects=False, headers={
            "X-Requested-With": "XMLHttpRequest", "Referer": YUNDA_BASE_ORIGIN + "/"})
        require(response.status_code == 200 and not response.is_redirect, code="AUTH_REQUIRED")
        body = response.json()
        require(body.get("code") == 200 and isinstance(body.get("details"), dict), code="AUTH_REQUIRED")
        return body["details"]

    def identity(self):
        data = self.get(YUNDA_USER_INFO_URL)
        require(all(data.get(k) is True for k in ("enabled", "accountNonExpired", "accountNonLocked")),
                code="AUTH_REQUIRED")
        selected = {k: data.get(k) for k in ("orgCode", "websiteCode", "orgName")}
        require(all(isinstance(value, str) and value.strip() for value in selected.values()), code="AUTH_REQUIRED")
        selected["orgAndCode"] = f"{selected['orgName']}({selected['websiteCode']})"
        return selected

    def _entries(self, spec):
        entries = self.pages.get(spec.menu, ())
        # The two identically labelled tracking menus belong to different subsystems.
        if spec == tracking.YUNDA:
            return [url for url in entries if _match(spec, url)]
        return entries

    def available(self):
        return [s for s in REPORTS if len(entries := self._entries(s)) == 1 and _match(s, entries[0])]

    def read(self, spec, query):
        entry = unique(self._entries(spec))
        page = _load_page(self.session, self.budget, spec, entry)
        if spec == tracking.YUNDA:
            result = tracking.yunda(self, query)
            require(self.identity() == self.scope, code="AUTH_REQUIRED")
            return result
        if spec == workflow.COUNTS:
            return workflow.read(self, page, query)
        if spec == gis.SITE:
            return gis.read(self, page, query)
        if spec == quotes.LIST:
            return quotes.read(self, page, query)
        if isinstance(spec, service.ServiceReport):
            result = service.read(self.session, self.budget, page, spec, query)
            require(self.identity() == self.scope, code="AUTH_REQUIRED")
            return result
        if isinstance(spec, finance.Finance):
            result = finance.read(self.session, self.budget, spec, query, page)
            require(self.identity() == self.scope, code="AUTH_REQUIRED")
            return result
        origin = "https://" + spec.host
        require(spec.method in ("GET", "POST") and re.fullmatch(r"/[A-Za-z0-9_./-]+", spec.route)
                and ".." not in spec.route and "//" not in spec.route, code="PLATFORM_PAGE_CHANGED")
        payload = spec.payload(query, self.scope)
        payload.update(_page_fields(spec, page))
        headers = {"Origin": origin, "Referer": page.url, "X-Requested-With": "XMLHttpRequest",
                   "Accept": "application/json, text/javascript, */*; q=0.01"}
        if spec.name in sign_scans.KINDS:
            def fetch(fields):
                response = self.session.get(origin + spec.route, params=fields, headers=headers,
                                            timeout=self.budget.remaining(), allow_redirects=False)
                return _report_page(spec, response, self.scope)

            result = sign_scans.read(spec, query, self.scope, payload, self.budget, fetch)
            require(self.identity() == self.scope, code="AUTH_REQUIRED")
            return result
        if spec.name == "查看留言":
            require(page.url == _NOTICE + "index.html" and origin + spec.route == _NOTICE_API + "index/message/index",
                    code="REPORT_NOT_ALLOWED")
            rows, total = _notice_rows(self.session, self.budget, headers, payload, self.scope)
            require(self.identity() == self.scope, code="AUTH_REQUIRED")
            return table(query, spec.columns, rows, total, size=spec.size)
        if spec.name == "网点报备报表":
            payload.update(_filing_fields(self.session, self.budget, page, headers, query, self.scope))
        if spec.name in _FORECAST:
            payload.update(_forecast_scope(self.session, origin, headers, self.budget, self.scope))
        key = "data" if spec.method == "POST" else "params"
        options = {key: payload}
        if spec.name == "对赌返利报表":
            options["params"] = {"actionId": "searchVAM", "operTab": "1"}
        response = self.session.request(spec.method, origin + spec.route, **options, headers=headers,
                                        timeout=self.budget.remaining(), allow_redirects=False)
        rows, total = _report_page(spec, response, self.scope)
        if spec.name == "网点报备报表":
            require(all(str(row.get("brch_cd")) == self.scope["websiteCode"]
                        and query["date_from"] <= str(row.get("end_date"))[:10] <= query["date_to"] for row in rows),
                    code="ACCOUNT_PLATFORM_MISMATCH")
        if spec.name == "批量试算（试算记录）":
            _trial_history(rows, query, self.scope)
        if spec.name == "是否签收统计":
            require(all(str(r.get("Scan_Site")) in {self.scope["orgName"], self.scope["websiteCode"],
                                                   self.scope["orgAndCode"]} for r in rows),
                    code="ACCOUNT_PLATFORM_MISMATCH")
        if spec.name in {"无头件认领列表", "无头件待登记"}:
            require(all(row.get("registration_mc") in {self.scope["orgName"], self.scope["orgAndCode"]}
                        or str(row.get("registration_bm")) == self.scope["websiteCode"] for row in rows),
                    code="ACCOUNT_PLATFORM_MISMATCH")
        if spec.name == "第三方商家审核":
            require(all(str(row.get("site_code")) == self.scope["websiteCode"] for row in rows),
                    code="ACCOUNT_PLATFORM_MISMATCH")
        require(self.identity() == self.scope, code="AUTH_REQUIRED")
        if "waybill_no" in query:
            matches = number_filter.REPORTS[spec.name].select(
                rows, total, query["waybill_no"], query["date_from"], query["date_to"])
            first = (query["page"] - 1) * spec.size
            rows, total = matches[first:first + spec.size], len(matches)
        if spec.name in _FORECAST:
            _check_forecast(rows, query, self.scope)
            return snapshot_table(query, spec.columns, rows, total)
        if spec.name == "问题件查询":
            rows = [_problem_sites(row) for row in rows]
        result = table(query, spec.columns, rows, total, size=spec.size)
        if spec.closing_time:
            result["period"] = {"start": payload[spec.start[0][0]], "end": payload[spec.end[0][0]]}
        return result


@contextmanager
def open_reports(profile, budget):
    broker = get_session_broker(profile)
    with closing(broker.open_capability_session("yunda_inms", validate=False)) as session:
        yield Reader(session, budget, broker)
