"""Yunda message-centre counts and COD lists. Never open a message or submit a settlement."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from agent.tms_runtime.report_table import Report, require, table, unique
from agent.tracking_number_validation import validate_tracking_number

MESSAGES = "ky-export.yunda56.com"
COD = "ky-cod.yunda56.com"
_TYPES_PATH = "/ydky_rabbit_web/actions/message/getTypes.do"


@dataclass(frozen=True, kw_only=True)
class ServiceReport(Report):
    host: str
    path: str


TODO = ServiceReport("待办事项（消息中心显示数）", "消息管理/待办事项", host=MESSAGES,
                     path="/ydky_rabbit_web/ui/view/common/kyimport_message.html")


def _json(response):
    require(response.status_code == 200 and not response.is_redirect, code="PLATFORM_REJECTED")
    value = json.loads(response.content.decode("utf-8-sig"), parse_float=str)
    require(isinstance(value, dict), code="PLATFORM_PAGE_CHANGED")
    return value


def _categories(body):
    # This is the original message counter, which can lag. It never replaces live problem/work-order lists.
    require(type(body.get("errorCode")) is int and body["errorCode"] == 0, code="PLATFORM_REJECTED")
    rows = body.get("rows")
    require(isinstance(rows, list) and 1 <= len(rows) <= 100)
    labels, keys = set(), set()
    for item in rows:
        require(isinstance(item, dict) and type(item.get("id")) is int and isinstance(item.get("name"), str)
                and re.fullmatch(r"[一-鿿a-zA-Z()（） 0-9、-]{1,38}", item["name"])
                and not re.search("[0-9]{5}", item["name"])
                and type(item.get("sumValue")) is int and item["sumValue"] >= 0)
        children = item.get("chidList")
        require(isinstance(children, list) and len(children) == 1 and isinstance(children[0], dict)
                and children[0].get("typeCode") == item.get("typeCode") and item.get("typeCode")
                and type(children[0].get("sumValue")) is int and children[0]["sumValue"] == item["sumValue"])
        keys.add(item["id"])
        labels.add(item["name"])
    require(len(keys) == len(labels) == len(rows))
    return rows


def _todo(session, budget, query, page):
    html = page.content.decode("utf-8-sig")
    require("sourceFlag" in html and "getOperationInstruction" in html, code="PLATFORM_PAGE_CHANGED")
    action = unique(re.findall(r"""/actions/message/getTypes\.do\?actionId=([a-zA-Z0-9_.-]{37})['"&\s]""", html))
    origin = "https://" + MESSAGES
    response = session.post(origin + _TYPES_PATH, params={"actionId": action}, data={"sourceFlag": "down"},
                            headers={"Origin": origin, "Referer": page.url, "X-Requested-With": "XMLHttpRequest"},
                            timeout=budget.remaining(), allow_redirects=False)
    rows = _categories(_json(response))
    return table(query, (("name", "消息分类"), ("sumValue", "原站消息数（可能延迟）")), rows, len(rows), size=100)


_COD_ACCESS = "/kycodBackend/author"
_COD_LOGIN = "/kycodBackend/login"
_SSO = ("ky-sso.yunda56.com", "/oauth/authorize")


@dataclass(frozen=True, kw_only=True)
class CashOnDelivery(ServiceReport):
    route: str
    columns: tuple
    blank: str
    date_field: str
    filters: tuple = ()
    size: int = 20

    def payload(self, query):
        start, end = query["date_from"], query["date_to"]
        first, last = start + " 00:00:00", end + " 23:59:59"
        bounds = [start, end] if self.name == "应付实付" else [first, last]
        form = {**dict.fromkeys(self.blank.split(), ""), **dict(self.filters), "getAll": False,
                "dateRange": bounds, "startTime": first, "endTime": last}
        paging = {"current": query["page"], "size": self.size}
        if self.name == "签收管理":
            form.update(paging)
            paging = {}
        return form, paging


def _cod_session(session, budget, page):
    """Follow the application's own authorization route within this fresh account session."""
    origin = "https://" + COD
    target = origin + _COD_ACCESS
    state = None
    for position, expected in enumerate(((COD, _COD_ACCESS), (COD, _COD_LOGIN), _SSO,
                                         (COD, _COD_LOGIN), (COD, _COD_ACCESS))):
        url = urlsplit(target)
        require((url.netloc, url.path) == expected and url.scheme == "https" and not url.fragment,
                code="AUTH_REQUIRED")
        params = parse_qs(url.query, keep_blank_values=True)
        if position == 2:
            # The provider advertises its internal callback as HTTP inside the SSO request.
            # This parameter is never requested. The actual Location must use HTTPS at every hop.
            callbacks = params.get("redirect_uri", [])
            require(params.get("response_type") == ["code"] and len(callbacks) == 1
                    and callbacks[0] in {origin + _COD_LOGIN, "http://" + COD + _COD_LOGIN}
                    and len(params.get("state", ())) == 1 and params["state"][0], code="AUTH_REQUIRED")
            state = params["state"]
        elif position == 3:
            require(set(params) == {"code", "state"} and params["state"] == state
                    and len(params["code"]) == 1 and params["code"][0], code="AUTH_REQUIRED")
        else:
            require(not params, code="AUTH_REQUIRED")
        response = session.get(target, headers={"Referer": page.url}, timeout=budget.remaining(),
                               allow_redirects=False)
        require(response.status_code == 302 and response.is_redirect, code="AUTH_REQUIRED")
        target = urljoin(target, response.headers["Location"])
        if position == 0 and target == origin + "/home":
            break
    require(target == origin + "/home", code="AUTH_REQUIRED")
    for check in ("getAuth", "selectMenuAuth"):
        reply = session.get(origin + _COD_ACCESS + "/kycodAuthor/" + check,
                            headers={"Referer": page.url}, timeout=budget.remaining(), allow_redirects=False)
        auth = _json(reply)
        require(auth.get("success") is True and str(auth.get("code")) == "200", code="AUTH_REQUIRED")


def _cod_data(spec, query, document):
    require(document.get("type") == "success" and document.get("tradeStatus") is None,
            code="PLATFORM_REJECTED")
    block = document.get("data")
    require(isinstance(block, dict))
    total, rows = block.get("total"), block.get("records")
    require(type(total) is int and total >= 0 and isinstance(rows, list) and all(isinstance(r, dict) for r in rows))
    if spec.name != "到件提醒" or any(k in block for k in ("current", "size", "pages")):
        require(type(block.get("current")) is int and block["current"] == query["page"]
                and type(block.get("size")) is int and block["size"] == spec.size
                and type(block.get("pages")) is int and block["pages"] == (total + spec.size - 1) // spec.size)
    for row in rows:
        number = row.get("logisticsId")
        require(type(number) in (str, int) and re.fullmatch(r"[0-9]{9,30}", str(number))
                and validate_tracking_number(str(number), provider_hint="yunda").ok)
        dates = ("sendTime", "arriveTime", "dispatchTime", "signTime") if spec.date_field == "scan" else (spec.date_field,)
        require(any(re.fullmatch(r"\d{4}-\d\d-\d\d", day) and query["date_from"] <= day <= query["date_to"]
                    for day in (str(row.get(k) or "")[:10] for k in dates)))
        if "collectionMoney" in dict(spec.columns):
            money = row.get("collectionMoney")
            require(type(money) in (str, int) and re.fullmatch(r"-?\d{1,16}(?:\.\d{1,6})?", str(money)))
    return table(query, spec.columns, rows, total, size=spec.size)


def read(session, budget, page, spec, query):
    require(spec in REPORTS and urlsplit(page.url)._replace(query="").geturl() == "https://" + spec.host + spec.path,
            code="REPORT_NOT_ALLOWED")
    if spec == TODO:
        return _todo(session, budget, query, page)
    require(isinstance(spec, CashOnDelivery) and spec.host == COD
            and re.fullmatch(r"/kycodBackend/api/forms/(?:statement/)?[a-z-]+/list", spec.route),
            code="REPORT_NOT_ALLOWED")
    _cod_session(session, budget, page)
    form, params = spec.payload(query)
    origin = "https://" + COD
    response = session.post(origin + spec.route, params=params, json=form, allow_redirects=False,
                            headers={"Origin": origin, "Referer": page.url}, timeout=budget.remaining())
    return _cod_data(spec, query, _json(response))


REPORTS = (
    TODO,
    CashOnDelivery(
        name="签收管理", menu="财务管理/代收货款/签收管理", host=COD, path="/sign-manage",
        route="/kycodBackend/api/forms/sign/list", basis="开单时间", date_field="ewbDate", size=15,
        filters=(("dateType", "10"), ("isCod", "1")),
        blank=(
            "way_bill signStatus ewbSite ewbParentSite ewbCenterSite dispatchSite destinationCenterSite "
            "destinationSite ewbParentDestinationSite freezeFlag warningType codType appealFlag isReplace "
            "freezeOrNotfreezeSite"
        ),
        columns=(
            ("logisticsId", "运单号"),
            ("collectionMoney", "货款金额"),
            ("ewbSite", "发件网点"),
            ("ewbParentSite", "发件所属上级网点"),
            ("ewbDate", "开单时间"),
            ("ewbCenterSite", "寄件分拨"),
            ("destinationCenterSite", "目的分拨"),
            ("destinationSite", "目的网点"),
            ("ewbParentDestinationSite", "目的所属上级网点"),
            ("warningType", "预警类型"),
            ("sendTime", "中转发出扫描时间"),
            ("sendNextSite", "中转发出下级站点"),
            ("sxCd", "签收时效"),
            ("lstCfmRcvTm", "理论签收时间"),
            ("delayTime", "延迟扣款申请次数"),
            ("endSignTime", "加时后应签收时间"),
            ("codStatus", "应收货款状态"),
            ("signStatus", "签收状态"),
            ("signSite", "签收网点"),
            ("signTime", "实际签收时间"),
            ("freezeFlag", "预付款冻结状态"),
            ("appealFlag", "申诉状态"),
            ("appealTime", "申诉时间"),
            ("rejectTime", "驳回时间"),
            ("isReplaceName", "是否调拨件"),
        ),
    ),
    CashOnDelivery(
        name="应收实收", menu="财务管理/代收货款/应收实收", host=COD, path="/receivable-statement",
        route="/kycodBackend/api/forms/statement/receivable/list", basis="支付时间", date_field="tradeTime",
        size=20, filters=(("timeType", "tradeTime"),),
        blank=(
            "way_bill logisticsId createdDotCode signDotCode collectionPaymentType paymentType "
            "Repayment_Prescription"
        ),
        columns=(
            ("logisticsId", "运单号"),
            ("collectionMoney", "货款金额"),
            ("repaymentPrescription", "返款时效"),
            ("receivableFlag", "收款状态"),
            ("paymentType", "支付方式"),
            ("tradeTime", "支付完成时间"),
            ("createdDotCode", "发件网点"),
            ("createdParentDotCode", "发件上级网点"),
            ("mailDate", "开单时间"),
            ("signDotCode", "签收网点"),
            ("signDotParentCode", "签收上级网点"),
            ("signTime", "签收时间"),
        ),
    ),
    CashOnDelivery(
        name="应付实付", menu="财务管理/代收货款/应付实付", host=COD, path="/pay-statement",
        route="/kycodBackend/api/forms/statement/pay/list", basis="实际返款时间", date_field="collectionMoneyPayTime",
        size=20, filters=(("timeType", "collectionMoneyPayTime"),),
        blank=(
            "way_bill logisticsId createdDotCode signDotCode collectionMoneyPay paymentType accountName "
            "Repayment_Prescription"
        ),
        columns=(
            ("logisticsId", "运单号"),
            ("collectionMoney", "货款金额"),
            ("repaymentPrescription", "返款时效"),
            ("collectionMoneyPay", "付款状态"),
            ("collectionPaymentType", "支付方式"),
            ("collectionMoneyPayTime", "实际返款时间"),
            ("errorPayTime", "失败操作时间"),
            ("createdDotCode", "发件网点"),
            ("createdParentDotCode", "发件所属上级"),
            ("mailDate", "开单时间"),
            ("tradeTime", "收款时间"),
            ("signDotCode", "签收网点"),
            ("signDotParentCode", "签收所属上级"),
            ("signTime", "签收时间"),
            ("numberOfRefunds", "返款次数"),
            ("firstRefundsTime", "初次返款时间"),
            ("lastRefundsTime", "末次返款时间"),
        ),
    ),
    CashOnDelivery(
        name="到件提醒", menu="财务管理/代收货款/到件提醒", host=COD, path="/arrival-reminder",
        route="/kycodBackend/api/forms/arrival-reminder/list", basis="扫描时间（原站日期类型 20）", date_field="scan",
        size=20, filters=(("date_type", "20"),),
        blank="way_bill shipmentId ewbSite nextSite arriveSite dispatchSite signSite",
        columns=(
            ("logisticsId", "运单号"),
            ("collectionMoney", "货款金额"),
            ("ewbSite", "发件网点"),
            ("ewbParentSite", "发件上级"),
            ("ewbCenterSite", "首发分拨"),
            ("ewbDate", "开单时间"),
            ("sendSite", "中转扫描点"),
            ("sendTime", "中转时间"),
            ("sendNextSite", "中转下级"),
            ("arriveSite", "到件网点"),
            ("arriveParentSite", "到件上级"),
            ("arriveTime", "到件时间"),
            ("dispatchSite", "派件网点"),
            ("dispatchParentSite", "派件上级"),
            ("dispatchCenterSite", "派件分拨"),
            ("dispatchTime", "派件时间"),
            ("signStatus", "状态"),
            ("signSite", "签收网点"),
            ("signParentSite", "签收上级"),
            ("signTime", "签收时间"),
        ),
    ),
    CashOnDelivery(
        name="延迟扣款", menu="财务管理/代收货款/延迟扣款", host=COD, path="/deduction",
        route="/kycodBackend/api/forms/delayed-deduction/list", basis="申请时间", date_field="createdTime", size=20,
        blank="way_bill createdDotCode logisticsId delayOrgId createdBy",
        columns=(
            ("logisticsId", "运单号"),
            ("createdTime", "申请时间"),
            ("delayOrgName", "申请网点"),
            ("porgId", "申请上级网点"),
            ("sendOrgName", "寄件网点"),
            ("dispatchOrgName", "目的网点"),
        ),
    ),
)
