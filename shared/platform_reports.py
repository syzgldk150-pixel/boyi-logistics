"""Closed parameters shared by the private MCP, Console and signed business route."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import re
from zoneinfo import ZoneInfo

from shared.finance.platform_bills import PLATFORM_BILL_ACCOUNTS

OPERATION = "platform-original-reports"
ACCOUNTS = {**PLATFORM_BILL_ACCOUNTS, "ronghui": (
    ("ronghui_default", "操作场"), *PLATFORM_BILL_ACCOUNTS["ronghui"],
)}
LABELS = {"ronghui": "融辉", "yunda": "韵达", "best": "百世"}
PAGE_SIZE = 20
SNAPSHOT_SIZE = 500
MAX_DAYS = 7
ZONE = ZoneInfo("Asia/Shanghai")
DATE = {"type": "string", "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", "maxLength": 10}
REPORT = {"type": "string", "minLength": 1, "maxLength": 60,
          "description": "使用该账号 list_platform_reports 返回的报表名称，含页签。"}
WAYBILL = {"type": "string", "pattern": "^[A-Za-z0-9]{6,36}$", "minLength": 6, "maxLength": 36}
BEST_PROBLEM_MENU = "考核与异常/其他/本公司问题件处理"
BEST_PROBLEM_RECEIVED = "本公司问题件处理"
BEST_PROBLEM_REPORTED = "本公司问题件处理（登记方）"
BEST_PROBLEM_REPORTS = frozenset((BEST_PROBLEM_RECEIVED, BEST_PROBLEM_REPORTED))
YUNDA_PROBLEM_QUERY = "问题件查询"
YUNDA_PROBLEM_RECEIVED = "问题件查询（发布给我的）"
YUNDA_PROBLEM_REPORTED = "问题件查询（我发布的）"
YUNDA_PROBLEM_PUBLISHED = "问题件发布"
PROBLEM_REPORTS = {
    "ronghui": ("收到问题件查询", "登记问题件查询"),
    "yunda": (YUNDA_PROBLEM_RECEIVED, YUNDA_PROBLEM_REPORTED),
    "best": (BEST_PROBLEM_RECEIVED, BEST_PROBLEM_REPORTED),
}
_PROBLEM_MENUS = {
    **{name: ("ronghui", "问题件管理/" + name, "登记日期", "BILL_CODE") for name in PROBLEM_REPORTS["ronghui"]},
    **{name: ("yunda", "客服系统/问题件查询", "发布时间", "ship_no")
       for name in (YUNDA_PROBLEM_QUERY, *PROBLEM_REPORTS["yunda"])},
    YUNDA_PROBLEM_PUBLISHED: ("yunda", "客服系统/问题件发布", "发布时间", "ship_no"),
    **{name: ("best", BEST_PROBLEM_MENU, "登记时间", "code") for name in BEST_PROBLEM_REPORTS},
}
BEST_ROUTE_MENU = "日常工具/信息查询/路由查询"
BEST_ROUTE_NAME = "路由查询"
DESTINATION = {
    "type": "string", "maxLength": 77,
    "pattern": (r"^[一-鿿]{1,20}(?:省|市|自治区|特别行政区)/[一-鿿]{1,22}(?:市|州|地区|盟)/"
                r"[一-鿿]{1,23}(?:区|县|市|旗)$"),
    "description": "仅百世路由查询必填，按原站省/市/区县全名填写，例如湖南省/长沙市/雨花区。不要提供详细地址。",
}
COMMON = {"platform": {"type": "string", "enum": list(ACCOUNTS)},
          "account_id": {"type": "string", "enum": [key for items in ACCOUNTS.values() for key, _ in items]}}
FILTERS = {"report": REPORT, "date_from": DATE, "date_to": DATE,
           "page": {"type": "integer", "minimum": 1, "maximum": 5000}, "waybill_no": WAYBILL,
           "destination": DESTINATION}
INPUT = {"type": "object", "additionalProperties": False, "required": [*COMMON, "action"],
         "properties": {**COMMON, "action": {"type": "string", "enum": ["list", "query"]}, **FILTERS}}


def checked(params: dict, *, today: date | None = None) -> dict:
    """Reject implicit account switching, partial dates and silently ignored filters."""
    if not isinstance(params, dict) or not set(params) <= INPUT["properties"].keys():
        raise ValueError("查询参数不在允许范围内。")
    source = params.get("platform")
    if not isinstance(source, str) or params.get("account_id") not in [key for key, _ in ACCOUNTS.get(source, ())]:
        raise ValueError("请明确指定该平台的业务账号。")
    if params.get("action") == "list" and set(params) == {*COMMON, "action"}:
        return dict(params)
    report = params.get("report")
    if (params.get("action") != "query" or not isinstance(report, str) or not 1 <= len(report) <= 60
            or not report.isprintable() or report != report.strip()):
        raise ValueError("请从该账号的报表清单选择一项查询。")
    page = params.get("page", 1)
    if type(page) is not int or not 1 <= page <= 5000:
        raise ValueError("页码应为 1 至 5000 的整数。")
    if source == "best" and report == BEST_ROUTE_NAME:
        target = params.get("destination")
        if not isinstance(target, str) or not re.fullmatch(DESTINATION["pattern"], target):
            raise ValueError("请填写目的地的省/市/区县全名，例如湖南省/长沙市/雨花区。")
        if page != 1 or "waybill_no" in params or params.get("date_from") != params.get("date_to"):
            raise ValueError("百世路由查询按单日对应的星期查计划，不支持运单号或翻页。")
    elif "destination" in params:
        raise ValueError("仅百世路由查询支持目的省市区。")
    if "waybill_no" in params and (not isinstance(params["waybill_no"], str)
                                  or not re.fullmatch(r"[A-Za-z0-9]{6,36}", params["waybill_no"])):
        raise ValueError("请指定一个完整的运单号。")
    if {"date_from", "date_to"} & params.keys():
        try:
            days = [params[key] for key in ("date_from", "date_to")]
            if not all(isinstance(day, str) and re.fullmatch(DATE["pattern"], day) for day in days):
                raise ValueError
            start, end = map(date.fromisoformat, days)
        except (ValueError, KeyError):
            raise ValueError("请同时提供有效的起止日期，格式为 YYYY-MM-DD。") from None
        if not 0 <= (end - start).days < MAX_DAYS or end > (today or datetime.now(ZONE).date()):
            raise ValueError("日期范围最多 7 天，截止日期不能晚于北京时间今天。")
    return {**params, "page": page, **({"waybill_no": params["waybill_no"].upper()} if "waybill_no" in params else {})}


# The registry also needs to opt each column in. Ignore hidden credentials,
# free-text messages, customer contact details and attachment data even if a template changes.
_PRIVATE = re.compile(
    r"token|auth|cookie|secret|password|passwd|credential|session|identity|access.?key|login|"
    r"mobile|phone|address|contact|recipient|sender.?name|receiver.?name|photo|image|url|attachment|"
    r"^(?:caller|callee|call_uid|account_holder|car_num|car_code|car_name|customer_name|file_name)\b|"
    r"remark|content|email|account.?no|bank.?card|"
    r"密码|凭证|账号|帐号|证件|身份|电话|手机|地址|住址|门牌|客户名|姓名|联系人|收件人|寄件人|"
    r"员工名称|员工工号|出生|生日|性别|卡号|修改前值|修改后值|调整前值|调整后值|传真|原因|回复$|"
    r"扫描人|扫描员|操作人|注册人|创建人|录入员|录入人|负责人|审核人|申报人|处理人|登记人|"
    r"三证|上级客户|收件公司|寄件公司|班组成员|证照|实名|设备编号|发件公司|委托单位|开户名|证书|"
    r"发件人|收货人|发货人|司机|驾驶员|卡号|银行卡|证号|车牌|备注|内容|图片|照片|附件|链接|邮箱|签名",
    re.I,
)


def safe_column(key, title):
    return bool(isinstance(key, str) and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9.]{0,69}", key)
                and isinstance(title, str) and 0 < len(title) <= 64 and title.isprintable()
                and not _PRIVATE.search(key + " " + title)
                and not re.search(r"[<>{}]|https?://", title, re.I))


_SHARED = {"action", "platform", "account_id", "account", "fetched_at", "total", "status"}
_DESCRIPTION = {"report", "menu", "date_basis", "max_days", "waybill_filter", "requires_waybill"}


def _label(value, size=100):
    return (isinstance(value, str) and 0 < len(value) <= size and value == value.strip() and value.isprintable()
            and not re.search(r"[<>{}]|(?:https?|data|javascript):", value, re.I))


# These accounts can see some of the same directories or logs. The login identifies
# the source but does not establish ownership of every record.
SCOPE_NOTES = {
    "问题件管理/登记问题件查询": "只查登录网点登记的问题件，含已回复和未回复。按登记日期筛选，不计入下属网点。",
    "问题件管理/收到问题件查询": "只查登录网点收到的问题件，按通知网点的编码和名称核对，按登记日期筛选。",
    "客服系统/问题件查询": "“问题件查询”含收发两个方向。查收到选“发布给我的”，查登记选“我发布的”。均含登录网点及原站确认的直属网点，不相加。",
    "客服系统/问题件发布": "仅查原站发布页既有记录。核对账号及直属网点登记的问题件请用“问题件查询（我发布的）”，两表可能重叠。",
    BEST_PROBLEM_MENU: "“本公司问题件处理”只查本站接收方，“本公司问题件处理（登记方）”只查本站登记方。按登记时间筛选，两边可能重叠，不相加。",
    "考核与异常/其他/延期派送管理": "仅核对指定运单的本站延期派送登记记录，不查最新留仓，不提交申请。获批天数不代表审批状态。",
    "设置/信息管理/派件地图": "仅查当前登录网点的派件地图修改历史，不包含人员、坐标、地图编辑或派送范围。",
    BEST_ROUTE_MENU: "按目的省市区和所选日期对应的星期查询原站路由计划，不代表实际发车或运单轨迹。",
    "客服管理/云呼263通话记录": "原站未提供网点筛选。不同账号可见相同记录，不能作为本站通话量或跨账号相加。",
    "申报管理/异常申报/网点异常报备": "仅查当前登录网点，逐条核对报备网点编码和名称。",
    "基础资料/全国区域表查询": "原站可见的全国区域目录，多个账号可能重复，不按本站汇总。",
    "运营管理/车辆信息查询": "原站可见的跨网点车辆目录，仅列车型、状态和登记信息，不代表本站车辆数。",
    "基础数据/GIS地图查询": "只核对当前登录网点的编码和名称，不查询地址或派送范围。",
    "基础数据/入仓查询": "原站可见的仓库目录，按所属网点区分，不代表本站入仓票数。",
    "运营管理/路由查询": "原站可见的路由目录，按起始和目的分拨区分，不代表本站发车次数。",
}


def _description(item, platform):
    if not isinstance(item, dict) or not isinstance(item.get("menu"), str) or not isinstance(item.get("report"), str):
        return False
    note = SCOPE_NOTES.get(item["menu"])
    expected = _DESCRIPTION | {"scope_note"} if note else _DESCRIPTION
    problem = _PROBLEM_MENUS.get(item["report"])
    if problem or any(item["menu"] == entry[1] for entry in _PROBLEM_MENUS.values()):
        if (not problem or (platform, item["menu"], item.get("date_basis")) != problem[:3]
                or item.get("waybill_filter") is not True or item.get("requires_waybill") is not False):
            return False
    if item["menu"] == BEST_ROUTE_MENU or platform == "best" and item.get("report") == BEST_ROUTE_NAME:
        if (platform != "best" or item["menu"] != BEST_ROUTE_MENU or item.get("report") != BEST_ROUTE_NAME
                or item.get("requires_destination") is not True or not item.get("date_basis")
                or item.get("max_days") != 1 or item.get("waybill_filter") is not False):
            return False
        expected = expected | {"requires_destination"}
    if set(item) != expected or item.get("scope_note") != note:
        return False
    basis, interval = item["date_basis"], item["max_days"]
    return (_label(item["report"], 60) and _label(item["menu"], 220)
            and (basis == "" and interval is None or _label(basis, 60) and type(interval) is int
                 and 1 <= interval <= MAX_DAYS)
            and all(type(item[key]) is bool for key in ("waybill_filter", "requires_waybill"))
            and (not item["requires_waybill"] or item["waybill_filter"]))


# 百世质量控制台固定的原站默认期间（距北京时间今天的起止天数）。
# 页面没有接入改期控件。原站实际显示和此范围不一致时，拒绝猜测或替代。
BEST_BOARD_DAYS = {
    "签收订单分析": (1, 1),
    "即派即签分析报表": (3, 1),
    "网点交件及时率(新)": (7, 1),
    "扫描率看板(新)（汇总）": (7, 0),
    "扫描率看板(新)（明细）": (7, 0),
    "破损看板(新)": (7, 0),
    "签收质量看板(新)（汇总）": (7, 0),
    "签收质量看板(新)（明细）": (7, 0),
    "遗失看板(新)": (7, 0),
    "网点到件扫描及时率(新)": (3, 1),
}


def board_period(report, today):
    first, last = BEST_BOARD_DAYS[report]
    return {"start": (today - timedelta(days=first)).isoformat(),
            "end": (today - timedelta(days=last)).isoformat()}


def _check_range(data, params, fetched):
    if params["platform"] == "best" and params.get("report") in BEST_BOARD_DAYS:
        return (not data["date_basis"] and not {"date_from", "date_to"} & data.keys()
                and data.get("period") == board_period(params["report"], fetched.date()))
    if not data["date_basis"]:
        return not ({"date_from", "date_to", "period"} & data.keys())
    try:
        first, last = [date.fromisoformat(data[k]) for k in ("date_from", "date_to")]
        if not 0 <= (last - first).days < data["max_days"]:
            return False
        if "date_from" not in params and (
            first != last or first != fetched.date()
            and not (fetched.hour == 0 and fetched.minute == 0 and first == fetched.date() - timedelta(days=1))
        ):
            return False
        if "period" in data:
            period = data["period"]
            if not isinstance(period, dict) or set(period) != {"start", "end"}:
                return False
            start, end = (datetime.strptime(period[k], "%Y-%m-%d %H:%M:%S") for k in ("start", "end"))
            if (start.date() != first or end + timedelta(seconds=1) != start + timedelta(days=(last - first).days + 1)):
                return False
    except (TypeError, ValueError, KeyError):
        return False
    return True


def _check_page(data):
    size = data.get("page_size")
    page = data.get("page")
    total = data["total"]
    rows, cols = data.get("rows"), data.get("columns")
    if (type(size) is not int or not 1 <= size <= 500 or type(page) is not int or not 1 <= page <= 5000
            or not isinstance(rows, list) or not isinstance(cols, list) or not cols
            or page != 1 and (page - 1) * size >= total
            or len(rows) != min(size, total - (page - 1) * size) or data.get("has_more") is not (page * size < total)):
        return False
    fields = set()
    for col in cols:
        if (not isinstance(col, dict) or set(col) != {"field", "title"}
                or not safe_column(col["field"], col["title"]) or col["field"] in fields):
            return False
        fields.add(col["field"])
    for row in rows:
        if (not isinstance(row, dict) or not row or set(row) - fields
                or not any(v is not None and v != "" for v in row.values())):
            return False
        for value in row.values():
            if value is None or type(value) in (int, bool):
                continue
            if (not isinstance(value, str) or len(value) > 256 or not value.isprintable()
                    or re.search(r"[<>]|(?:https?|data|javascript):", value, re.I)):
                return False
    return True


def problem_day(stamp):
    if not isinstance(stamp, str) or not re.fullmatch(r"[0-9]{4}([/-])\d\d\1\d\d \d\d:\d\d:\d\d", stamp):
        raise ValueError("问题件缺少有效的原站时间。")
    try:
        return datetime.fromisoformat(stamp.replace("/", "-")).date().isoformat()
    except ValueError:
        raise ValueError("问题件原站时间无效。") from None


def _problem_result(data, params, problem):
    platform, _, _, number_key = problem
    if data.get("page_size") != PAGE_SIZE:
        raise ValueError("问题件的分页大小与原站约定不符。")
    for row in data["rows"]:
        number = row.get(number_key)
        if (not isinstance(number, str) or not re.fullmatch("[A-Za-z0-9]{6,36}", number)
                or "waybill_no" in params and number != params["waybill_no"]):
            raise ValueError(f"{LABELS[platform]}问题件的运单号与查询不一致。")
        # 融辉登记列表仅显示保存时间。登记日期在源端核对，不能用保存时间替代。
        if platform == "ronghui" and params["report"] == PROBLEM_REPORTS["ronghui"][1]:
            continue
        key = {"ronghui": "REGISTER_DATE", "yunda": "created_time", "best": "registerTime"}[platform]
        if not data["date_from"] <= problem_day(row.get(key)) <= data["date_to"]:
            raise ValueError("问题件时间与查询范围不符。")


def validated_result(params, envelope):
    if (not isinstance(envelope, dict) or envelope.get("ok") is not True
            or envelope.get("error") or not isinstance(envelope.get("data"), dict)):
        raise ValueError("查询未完成，请核对原站账号、报表名称和查询条件。")
    data = envelope["data"]
    if (not _SHARED <= data.keys() or not all(data.get(k) == v for k, v in params.items())
            or data["account"] != dict(ACCOUNTS[params["platform"]])[params["account_id"]]
            or type(data["total"]) is not int or data["total"] < 0
            or data["status"] != ("read" if data["total"] else "no_data")):
        raise ValueError("原站返回的账号、范围或条数与查询不一致。")
    try:
        fetched = datetime.strptime(data["fetched_at"], "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        raise ValueError("原站取数时间无效。") from None
    if params["action"] == "list":
        items = data.get("reports")
        if (set(data) != _SHARED | {"reports"} or not isinstance(items, list) or len(items) != data["total"]
                or not all(_description(item, params["platform"]) for item in items)
                or len({item["report"] for item in items}) != len(items)):
            raise ValueError("原站报表清单不完整。")
    else:
        allowed = _SHARED | _DESCRIPTION | {"page_size", "page", "columns", "rows", "has_more",
                                             "date_from", "date_to", "period"}
        description = {k: data[k] for k in _DESCRIPTION | {"scope_note", "requires_destination"} if k in data}
        allowed.update(description)
        if "destination" in params:
            if data.get("requires_destination") is not True or data.get("has_more") is not False:
                raise ValueError("百世目的区路由结果不完整。")
            allowed.add("destination")
        if "waybill_no" in params:
            allowed.add("waybill_no")
        bounded_problem = (params["platform"] in {"best", "ronghui"}
                           and params["report"] in PROBLEM_REPORTS[params["platform"]])
        if (bounded_problem and (data.get("page_size") != PAGE_SIZE or data["total"] > SNAPSHOT_SIZE
                                 or ("snapshot" in data) != (data["total"] > PAGE_SIZE))):
            raise ValueError(f"{LABELS[params['platform']]}问题件的分页或完整范围未能核实。")
        if "snapshot" in data:
            station = params["platform"] == "ronghui" and params.get("report") in {
                "派件清单", "回单查询", "打印日志查询"}
            board = params["platform"] == "best" and params["report"] in BEST_BOARD_DAYS
            if ((params["platform"] != "yunda" and not station and not board and not bounded_problem)
                    or not isinstance(data["snapshot"], str)
                    or not re.fullmatch("[0-9a-f]{64}", data["snapshot"])):
                raise ValueError("原站表格核对标识无效。")
            allowed.add("snapshot")
        if (set(data) - allowed or not _description(description, params["platform"])
                or not _DESCRIPTION <= data.keys() or not _check_range(data, params, fetched)
                or "waybill_no" in params and not data["waybill_filter"]
                or data["requires_waybill"] and "waybill_no" not in params or not _check_page(data)):
            raise ValueError("原站报表条件、列或分页不完整。")
        if problem := _PROBLEM_MENUS.get(params["report"]):
            _problem_result(data, params, problem)
    return data
