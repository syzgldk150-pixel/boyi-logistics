"""Account-bound Yunda finance tabs. Only reviewed read endpoints and visible table columns."""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from agent.tms_runtime import platform_prepay_bills as bills, yunda_branch_reports as branch
from agent.tms_runtime.report_table import SNAPSHOT_REPORTS, SNAPSHOT_SIZE, Report, require, snapshot_table, table, unique
from agent.tms_runtime.yunda_template_catalog import TEMPLATES
from shared.platform_reports import PAGE_SIZE

HOST = "ky-appept.yunda56.com"
PUBLIC = "/export/public/index.html"


@dataclass(frozen=True, kw_only=True)
class Finance(Report):
    kind: str
    menu_code: str
    application: str
    fields: str
    required: str
    date_field: str = ""
    tab: str = ""
    skip: int = 0
    start: tuple = ()
    end: tuple = ()
    blank: str = ""
    constants: tuple = ()
    host: str = HOST
    path: str = "/export/logins"

    def matches(self, url):
        parsed = urlsplit(url)
        params = parse_qs(parsed.query, keep_blank_values=True)
        app = params.get("applicationCode", [])
        return (parsed.scheme == "https" and parsed.netloc == HOST and parsed.path == self.path
                and not parsed.fragment and set(params) == {"templateCode", "applicationCode"}
                and params["templateCode"] == [self.menu_code] and len(app) == 1
                and app[0].split("@PARAM:", 1)[0] == "PCTab@SYS:" + self.application)


REPORTS = tuple(Finance(**item) for item in TEMPLATES)


class _Reads:
    """Keep all template reads inside the original account session and the caller's remaining time."""

    def __init__(self, session, budget):
        self.session = session
        self.budget = budget

    def get(self, url, *, headers, timeout):
        require(url == bills.YUNDA_APPEPT + "author/financialSysAuthor/getAuth", code="REPORT_NOT_ALLOWED")
        r = self.session.get(url, headers=headers, timeout=self.budget.remaining(), allow_redirects=False)
        require(r.status_code == 200 and not r.is_redirect, code="AUTH_REQUIRED")
        return r

    def post(self, url, *, headers, timeout, files):
        allowed = ("author/dynamicPcTabBasic/selectMenuTab", "author/dynamicPcTabBasic/selectDynamicFileds",
                   "author/dynamicPcTabBasic/selectFiledsData", "author/dynamicPcTabInterface/selectInterface")
        require(url in {bills.YUNDA_APPEPT + path for path in allowed}, code="REPORT_NOT_ALLOWED")
        r = self.session.post(url, headers=headers, files=files, timeout=self.budget.remaining(), allow_redirects=False)
        require(r.status_code == 200 and not r.is_redirect, code="PLATFORM_REJECTED")
        return r


def _message(spec, app, query):
    if spec.kind == "template":
        fields = dict.fromkeys(spec.blank.split(), "")
        fields.update(spec.constants)
        for args, key in ((spec.start, "date_from"), (spec.end, "date_to")):
            for name, suffix in args:
                value = query[key]
                fields[name] = value[:7] if suffix == "month" else value[:4] if suffix == "year" else value + suffix
        if "waybill_no" in query:
            require(spec.waybill and "shipment_id" in fields, code="REPORT_NOT_ALLOWED")
            fields["shipment_id"] = query["waybill_no"]
        return {"menu_code": spec.menu_code, "template_code": spec.tab, "userId": app.user_id,
                "APPVALUE": spec.application, "model_code_name": "", "interface_skip": spec.skip,
                "page": query["page"], "rows": PAGE_SIZE, **fields}
    params = {"report": spec.kind, "start": query.get("date_from"), "end": query.get("date_to"),
              "waybills": [query["waybill_no"]] if "waybill_no" in query else [],
              "page": query["page"], "page_size": PAGE_SIZE}
    if spec.kind == "branches":
        return {"menu_code": spec.menu_code, "template_code": spec.menu_code, "userId": app.user_id,
                "APPVALUE": branch.FINANCE, "model_code_name": "", "interface_skip": 0,
                "page": query["page"], "rows": PAGE_SIZE, "branch_status": "ALL", "send_status": "ALL",
                "account_status": "ALL", "account": "", "super_branch_code": "", "branch_code": "",
                "super_group_code": "", "remark": "", "branch_type": ""}
    return branch.message_for(app, params)


def _require_tab(app, message):
    app_id = message["APPVALUE"]
    tabs = app.post("author/dynamicPcTabBasic/selectMenuTab", {
        "menu_code": message["menu_code"], "systemId": app_id, "APPVALUE": app_id, "userId": app.user_id})
    require(isinstance(tabs, dict) and isinstance(tabs.get("rows"), list), code="PLATFORM_PAGE_CHANGED")
    tab = unique(r for r in tabs["rows"] if r.get("template_code") == message["template_code"])
    require(str(tab.get("tab_conceal")) == "0" and str(tab.get("interface_skip")) == str(message["interface_skip"]),
            code="REPORT_NOT_ALLOWED")


def _read(spec, app, query):
    message = _message(spec, app, query)
    if spec.name in SNAPSHOT_REPORTS:
        message.update(page=1, rows=SNAPSHOT_SIZE)
    require(message["menu_code"] == spec.menu_code, code="REPORT_NOT_ALLOWED")
    _require_tab(app, message)
    fields = set(spec.fields.split())
    visible = [(c["field"], c["title"]) for c in app.columns(message) if c["field"] in fields]
    required = set(spec.required.split())
    require(required <= {name for name, _ in visible}, code="PLATFORM_PAGE_CHANGED")
    data = branch.request_page(app, message, interface=bills._yunda_table, basic=bills._checked_table)
    # 原站单向收支的汇总行会省略另一方向。不能补零，也不能接受两项都缺失。
    directions = {"liangbenli_zb": {"income_amount", "expense_amount"},
                  "liangbenli_day": {"shou_ru_cha", "zhi_chu_cha"}}.get(spec.tab, set())
    for row in data["rows"]:
        require(isinstance(row, dict) and (required - directions) <= row.keys())
        if directions:
            require(any(row.get(key) not in (None, "") for key in directions))
        if query.get("waybill_no"):
            require(str(row.get("shipment_id")) == query["waybill_no"])
        if spec.date_field:
            day = str(row.get(spec.date_field, ""))[:10]
            require(query["date_from"] <= day <= query["date_to"])
        if spec.tab == "kyfee_check_site":
            require(str(row.get("check_month", ""))[:7] == query["date_from"][:7])
    project = snapshot_table if spec.name in SNAPSHOT_REPORTS else table
    return project(query, visible, data["rows"], data["total"])


def read(session, budget, spec, query, page):
    try:
        app = bills._Appept.from_menu(_Reads(session, budget), spec.menu_code, page, budget.remaining())
        return _read(spec, app, query)
    except bills.PlatformBillError:
        # The source's diagnostic can contain data outside the account and column projection.
        require(False, code="PLATFORM_REJECTED")
