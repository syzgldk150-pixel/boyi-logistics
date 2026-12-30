"""融辉/韵达对账单原样读取：参数边界、页面列解析、平台响应解包（虚构数据）。"""

import asyncio
import json
from types import SimpleNamespace

import pytest

from agent.tms_runtime import platform_prepay_bills as bills
from agent.tms_runtime.direct_business import DirectBusinessError

PAGE = """
<div viewtype="miniDatagrid" id="datagridTJ" url="/dataQuery/findPageByCallId?id=FIND_BALANCE_QRY_TJ_WST">
 <div property="columns">
  <div type="indexcolumn" width="70px"></div>
  <div header="财务中心" field="CENTER_NAME" width="1"></div>
  <div header="网点CODE" field="SITE_NAME_CODE" visible="false"></div>
  <div header="结算类型" field="BALANCE_TYPE"></div>
  <div header="结算金额" field="BALANCE_CUR_MONEY" dataType="float"></div>
 </div>
</div>
<div viewtype="miniDatagrid" id="datagridTJDetails" url="/dataQuery/findPageByCallId?id=FIND_BALANCE_QRY_TJ_DETAIL">
 <div header="运单编号" field="BILL_CODE"></div><div header="结算日期" field="BALANCE_DATE"></div><div header="账单日期" field="FINANCE_DATE"></div><div header="前余额 &amp; 后" field="BALANCE_PRE_CONFIRM_MONEY"></div>
</div>
<div viewtype="miniCombobox" id="other"><div header="网点编号" field="SITE_CODE"></div></div>
<div viewtype="miniDatagrid" id="accountDatagrid" url="/dataQuery/findPageByCallId?id=FIND_BALANCE_ACCOUNT_INFO">
 <div header="目前结算余额" field="CUR_MONEY"></div></div>
<div viewtype="miniDatagrid" id="datagrid" url="/dataQuery/findPageByCallId?id=FIND_BALANCE_QRY_WST">
 <div header="流水号" field="BALANCE_ORDER"></div></div>
<script>setUrl('/dataQuery/findPageByCallId?id=FIND_BALANCE_QRY_WST_WITH_SITE')</script>
"""


def _query(**changes):
    params = {"platform": "ronghui", "account_id": "price_default", "action": "summary",
              "start": "2026-01-01", "end": "2026-01-31"}
    params.update(changes)
    return params


def test_validation_limits_accounts_span_and_keys():
    assert bills.validate_query(_query())["date_type"] == "BALANCE_DATE"
    for bad in (_query(account_id="ronghui_default"), _query(end="2026-02-01"), _query(start="2026-02-01"),
                _query(action="delete"), _query(extra="1"), _query(platform="best"),
                _query(action="summary_detail", center_code="1", site_code="2", balance_type="")):
        with pytest.raises(DirectBusinessError):
            bills.validate_query(bad)
    detail = bills.validate_query(_query(action="summary_detail", center_code="66666", site_code="10001",
                                         balance_type="收某费", page="2", page_size="200"))
    assert (detail["page"], detail["page_size"], detail["balance_type"]) == (2, 200, "收某费")
    balance = bills.validate_query({"platform": "ronghui", "account_id": "ronghui_daxiang_s", "action": "balance"})
    assert "start" not in balance
    yunda = bills.validate_query({"platform": "yunda", "account_id": "yunda_default", "action": "detail",
                                  "start": "2026-01-01", "end": "2026-01-02",
                                  "filters": {"account": 123, "sub_data_display": "21", "origin": None}})
    assert yunda["filters"] == {"account": "123", "sub_data_display": "21"}
    with pytest.raises(DirectBusinessError):
        bills.validate_query({"platform": "yunda", "account_id": "yunda_default", "action": "detail",
                              "start": "2026-01-01", "end": "2026-01-02", "filters": {"menu_code": "x"}})
    assert bills.validate_query({"platform": "yunda", "account_id": "yunda_default", "action": "branches"})["page"] == 1


def test_ronghui_columns_follow_the_page_grid_only():
    assert bills.ronghui_columns(PAGE, "datagridTJ") == [
        {"field": "CENTER_NAME", "title": "财务中心"}, {"field": "BALANCE_TYPE", "title": "结算类型"},
        {"field": "BALANCE_CUR_MONEY", "title": "结算金额"}]
    assert bills.ronghui_columns(PAGE, "datagridTJDetails")[3]["title"] == "前余额 & 后"
    with pytest.raises(DirectBusinessError, match="页面已变化"):
        bills.ronghui_columns(PAGE, "missingGrid")


class _Response:
    def __init__(self, payload, url=""):
        self.text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        self.url = url
        self.status_code = 200

    def raise_for_status(self):
        return None

    def json(self):
        return json.loads(self.text)


class _RonghuiSession:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def __init__(self, pages):
        self.pages, self.posts = pages, []
        self.cookies = []

    def get(self, url, **_):
        if url.endswith("/menuTreeExtend/loadMenu"):
            return _Response({"result": {"data": [{"text": "预付款管理", "children": [
                {"text": "结算明细查询", "url": "/widget/home?authenticationKey=K1&pageId=P1"}]}]}})
        return _Response(PAGE)

    def post(self, url, *, headers, data, timeout, allow_redirects=False):
        self.posts.append((url, headers, dict(data)))
        return _Response(self.pages.pop(0))


def _ronghui(monkeypatch, pages):
    session = _RonghuiSession(pages)
    monkeypatch.setattr(bills, "get_session_broker", lambda profile: SimpleNamespace(
        open_capability_session=lambda capability, validate: session))
    monkeypatch.setattr(bills, "_read_user_info", lambda _: {"loginSiteCode": "10001", "loginSiteName": "示例网点"})
    return session


def test_ronghui_summary_reads_all_pages_and_keeps_decimals_as_text(monkeypatch):
    session = _ronghui(monkeypatch, [
        '{"total": 2, "data": [{"BALANCE_TYPE": "收甲费", "BALANCE_CUR_MONEY": -1100.80}], "totalInfo": {"COUNT": 2}}',
        '{"total": 2, "data": [{"BALANCE_TYPE": "收乙费", "BALANCE_CUR_MONEY": 12}]}',
        # 笔数 / 最近结算日: one drill-down read per statistics row, as the page's double-click does
        '{"total": 2, "data": [{"BALANCE_DATE": "2026-01-03 10:00:00", "FINANCE_DATE": "2026-01-20 10:00:00"},'
        ' {"BALANCE_DATE": "2026-01-09 08:00:00", "FINANCE_DATE": "2026-01-02 08:00:00"}]}',
        '{"total": 1, "data": [{"BILL_CODE": "R1", "BALANCE_DATE": "2026-01-05 09:00:00"}]}'])
    monkeypatch.setattr(bills, "MAX_PAGES", 5)
    query = bills.validate_query(_query(date_type="FINANCE_DATE"))
    result = bills.ronghui_bills("p", query, timeout_sec=5)
    assert result["groups"] == [
        {"center_code": "", "site_code": "", "balance_type": "收甲费", "count": 2, "latest_date": "2026-01-09", "latest_note": ""},
        {"center_code": "", "site_code": "", "balance_type": "收乙费", "count": 1, "latest_date": "2026-01-05",
         "latest_note": ""}]  # 最近结算日期 is always the 结算日期 column, even when querying by 账单日期
    assert session.posts[2][0].endswith("?id=FIND_BALANCE_QRY_TJ_DETAIL") and session.posts[2][2]["BALANCE_TYPE"] == "收甲费"
    assert [row["BALANCE_CUR_MONEY"] for row in result["rows"]] == ["-1100.80", 12]
    assert (result["total"], result["site_name"], result["footer"]) == (2, "示例网点", {})
    url, headers, form = session.posts[0]
    assert url.endswith("?id=FIND_BALANCE_QRY_TJ_WST") and headers["pageId"] == "P1"
    assert form["DATE_TYPE"] == "FINANCE_DATE" and json.loads(form["FINANCE_DATE"])["end"] == "2026-01-31 23:59:59"
    assert [post[2]["pageIndex"] for post in session.posts] == [0, 1, 0, 0]


def _entry(n, d=1):
    return {"ROW_ID": n, "BALANCE_ORDER": f"T{n:06}", "SITE_NAME": "示例网点", "SITE_NAME_CODE": "10001",
            "BALANCE_PRE_CONFIRM_MONEY": "9.50", "BALANCE_CUR_MONEY_TEXT": "-0.05", "BALANCE_BACK_CONFIRM_MONEY": "9.45",
            "BALANCE_DATE": f"2026-01-{d:02} 08:00:00", "FINANCE_DATE": f"2026-01-{d:02}"}


def test_ronghui_detail_is_paged_and_platform_rejection_is_reported(monkeypatch):
    rows = [_entry(n) for n in range(900)]
    session = _ronghui(monkeypatch, [{"total": 900, "data": rows, "totalInfo": {"OK": "900"}}])
    query = bills.validate_query(_query(action="detail", page="3", page_size="200"))
    result = bills.ronghui_bills("p", query, timeout_sec=5)
    assert (result["page"], result["page_size"], result["total"]) == (3, 200, 900)
    assert result["rows"] == list(reversed(rows[300:500])) and result["footer"] == {"OK": "900"}
    assert session.posts[0][0].endswith("FIND_BALANCE_QRY_WST_WITH_SITE")
    assert session.posts[0][2]["SITE_NAME_CODE"] == "10001" and session.posts[0][2]["pageIndex"] == 0
    assert session.posts[0][2]["pageSize"] == 2000 and len(session.posts) == 1
    _ronghui(monkeypatch, ['{"success": false, "message": "非法的请求\\r\\n"}'])
    with pytest.raises(DirectBusinessError, match="非法的请求"):
        bills.ronghui_bills("p", bills.validate_query(_query()), timeout_sec=5)
    _ronghui(monkeypatch, ['{"rows": []}'])
    with pytest.raises(ValueError):
        bills.ronghui_bills("p", bills.validate_query(_query()), timeout_sec=5)


def test_ronghui_detail_ignores_unstable_source_order_and_checks_each_window(monkeypatch):
    query = bills.validate_query(_query(action="detail", page=1, page_size=20, end="2026-01-02"))
    rows = [_entry(n, 1 if n < 15 else 2) for n in range(24)]
    monkeypatch.setattr(bills, "_RH_GRID_SIZE", 20)
    monkeypatch.setattr(bills.time, "sleep", lambda _: None)
    head = {"total": 24, "data": rows[:20], "totalInfo": {"all": 24}}
    pages = [head, {"total": 15, "data": rows[:15]}, {"total": 9, "data": rows[15:]}]
    changed = [{**part, "data": part["data"][::-1]} for part in pages]
    session = _ronghui(monkeypatch, pages + changed)
    first = bills.ronghui_bills("p", query, timeout_sec=5)
    second = bills.ronghui_bills("p", {**query, "page": 2}, timeout_sec=5)
    assert first["rows"] + second["rows"] == rows[::-1]
    assert first["footer"] == second["footer"] == {"all": 24}
    left, right = (item[2] for item in session.posts[1:3])
    assert left["DATE"] == left["BALANCE_DATE"] and right["DATE"] == right["BALANCE_DATE"]
    assert json.loads(left["DATE"])["end"] == "2026-01-01 23:59:59"
    assert json.loads(right["DATE"])["start"] == "2026-01-02 00:00:00"
    for parts in ([{**head, "total": 26}, *pages[1:]], [{**head, "data": rows[:3]}],
                  [head, head], [head, pages[1], {"total": 9, "data": [rows[0], *rows[16:]]}]):
        _ronghui(monkeypatch, parts)
        with pytest.raises((DirectBusinessError, ValueError)):
            bills.ronghui_bills("p", query, timeout_sec=5)


@pytest.mark.parametrize("change", [{"BALANCE_ORDER": "T000001"}, {"ROW_ID": 1}, {"BALANCE_CUR_MONEY_TEXT": "0.05"},
                                    {"BALANCE_DATE": "2025-11-30"}, {"SITE_NAME_CODE": "10002"}, {"SITE_NAME": "其他站"},
                                    {"BALANCE_BACK_CONFIRM_MONEY": None}, {"BALANCE_PRE_CONFIRM_MONEY": ""}])
def test_ronghui_detail_rejects_missing_mismatched_and_duplicate_entries(monkeypatch, change):
    query = bills.validate_query(_query(action="detail"))
    _ronghui(monkeypatch, [{"total": 2, "data": [_entry(1), {**_entry(2), **change}]}])
    with pytest.raises((DirectBusinessError, ValueError)):
        bills.ronghui_bills("p", query, timeout_sec=5)


def test_yunda_columns_keep_drill_targets():
    columns = bills.yunda_columns([
        {"field": "trade_date", "title": "交易时间", "fieldHide": 0},
        {"field": "hidden", "title": "隐藏", "fieldHide": 1},
        {"field": "operation_sec", "title": "操作", "fieldHide": 0, "skipFieldStatus": 1,
         "skipData": '{"start_time": "", "branch": "", "account": ""}',
         "skipTab": [{"skip_tab": "ac_trade_detail_es"}]},
        {"title": "金额", "childList": [{"field": "income", "title": "收入"}]},
    ])
    assert columns == [
        {"field": "trade_date", "title": "交易时间"},
        {"field": "operation_sec", "title": "操作",
         "drill": {"tab": "ac_trade_detail_es", "keys": ["start_time", "branch", "account"]}},
        {"field": "income", "title": "金额/收入"}]


def _wrap(table):
    text = table if isinstance(table, str) else json.dumps(table, ensure_ascii=False)
    inner = json.dumps({"success": "true", "dataMap": text, "msg": "成功"},
                       ensure_ascii=False)
    return {"success": True, "dataMap": json.dumps({"rows": inner}, ensure_ascii=False), "code": 200}


class _YundaSession:
    def __init__(self, data_response, landed="https://ky-appept.yunda56.com/export/public/index.html#/test"):
        self.data_response, self.landed, self.posts = data_response, landed, []

    def get(self, url, **_):
        if "logins?" in url:
            return _Response("<html></html>", url=self.landed)
        return _Response({"success": True, "dataMap": {"username": 900001}})

    def post(self, url, *, headers, timeout, files):
        message = json.loads(files["message"][1])
        self.posts.append((url.rsplit("/", 1)[-1], message))
        if url.endswith("selectDynamicFileds"):
            return _Response({"success": True, "dataMap": json.dumps(
                {"rows": [{"field": "income", "title": "收入", "fieldHide": 0}]})})
        return _Response(self.data_response)


def _yunda(monkeypatch, session):
    monkeypatch.setattr(bills, "get_session_broker", lambda profile: SimpleNamespace(
        open_capability_session=lambda capability, validate: session))


def test_yunda_trade_query_unwraps_nested_json_and_sends_filters(monkeypatch):
    session = _YundaSession(_wrap('{"total": 3, "footer": ["收入:", "10.50", "支出:", 2],'
                                  ' "rows": [{"income": 10.50}]}'))
    _yunda(monkeypatch, session)
    query = bills.validate_query({"platform": "yunda", "account_id": "yunda_default", "action": "daily",
                                  "start": "2026-01-01", "end": "2026-01-31", "filters": {"account": "77"}})
    result = bills.yunda_bills("yunda", query, timeout_sec=5)
    assert result["rows"] == [{"income": "10.50"}] and result["footer"][1] == "10.50"
    assert (result["total"], result["user_id"]) == (3, "900001")
    name, message = session.posts[-1]
    inner = json.loads(message["message"])
    assert name == "selectInterface" and message["tab_code"] == "ac_trade_sum_day"
    assert (inner["start_time"], inner["end_time"], inner["account"], inner["userId"]) == (
        "2026-01-01", "2026-01-31", "77", "900001")


def test_yunda_branches_and_failures(monkeypatch):
    session = _YundaSession({"success": True, "dataMap": json.dumps({"total": 1, "rows": [{"account": 1}]})})
    _yunda(monkeypatch, session)
    result = bills.yunda_bills("yunda", bills.validate_query(
        {"platform": "yunda", "account_id": "yunda_default", "action": "branches"}), timeout_sec=5)
    assert result["rows"] == [{"account": 1}]
    sent = session.posts[-1][1]
    assert sent["interface_skip"] == 0 and sent["auth_type"] == " " and sent["workType"] == "branch"

    rejected = {"success": True, "dataMap": json.dumps({"rows": json.dumps(
        {"success": False, "dataMap": "只可查询最长31天数据", "msg": "请求失败"}, ensure_ascii=False)}, ensure_ascii=False)}
    _yunda(monkeypatch, _YundaSession(rejected))
    query = bills.validate_query({"platform": "yunda", "account_id": "yunda_default", "action": "summary",
                                  "start": "2026-01-01", "end": "2026-01-02"})
    with pytest.raises(DirectBusinessError, match="31天"):
        bills.yunda_bills("yunda", query, timeout_sec=5)
    _yunda(monkeypatch, _YundaSession({}, landed="https://ky-sso.yunda56.com/login"))
    with pytest.raises(DirectBusinessError, match="登录已失效"):
        bills.yunda_bills("yunda", query, timeout_sec=5)


def test_ronghui_balance_types_lists_all_types_and_recent_amounts(monkeypatch):
    """2026-12-06：派送费规则选增值费的结算类型＝原站“结算类型”下拉的完整列表＋近期各类型合计（虚构数据）。"""
    session = _ronghui(monkeypatch, [
        '[{"BALANCE_CODE": "1", "BALANCE_TYPE": "付甲服务费"}, {"BALANCE_CODE": "2", "BALANCE_TYPE": " 付乙费 "},'
        ' {"BALANCE_CODE": "3", "BALANCE_TYPE": "收丙费"}, {"BALANCE_CODE": "4", "BALANCE_TYPE": "付甲服务费"}]',
        '{"total": 3, "data": [{"SITE_NAME_CODE": "10001", "BALANCE_TYPE": " 付乙费", "BALANCE_CUR_MONEY": "10.5"},'
        ' {"SITE_NAME_CODE": "10001", "BALANCE_TYPE": "付丁费", "BALANCE_CUR_MONEY": 3},'
        ' {"SITE_NAME_CODE": "99999", "BALANCE_TYPE": "付戊费", "BALANCE_CUR_MONEY": 8}]}'])
    page = PAGE + '<div class="mini-combobox" url="/dataQuery/findAllByCallId?id=FIND_BALANCE_ADD_BAC_TYPE_WST"></div>'
    original = session.get
    session.get = lambda url, **kw: original(url, **kw) if url.endswith("/loadMenu") else _Response(page)
    result = bills.ronghui_balance_types("p", "2026-09-05", "2026-12-06", timeout_sec=5)
    # 名字去掉前后空格、去重；统计里有、列表里没有的也补上；别的网点的统计不算。
    assert result["types"] == ["付甲服务费", "付乙费", "收丙费", "付丁费"]
    assert result["recent"] == {"付乙费": "10.5", "付丁费": "3"}
    assert session.posts[0][0].endswith("findAllByCallId?id=FIND_BALANCE_ADD_BAC_TYPE_WST")
    url, _headers, form = session.posts[1]
    assert url.endswith("?id=FIND_BALANCE_QRY_TJ_WST") and form["DATE_TYPE"] == "BALANCE_DATE"
    assert json.loads(form["BALANCE_DATE"]) == {"start": "2026-09-05 00:00:00", "end": "2026-12-06 23:59:59"}
    # 页面没有类型下拉的数据源：说明页面变了，不猜。
    _ronghui(monkeypatch, [])
    with pytest.raises(DirectBusinessError, match="页面已变化"):
        bills.ronghui_balance_types("p", "2026-09-05", "2026-12-06", timeout_sec=5)


def _settlement_session(monkeypatch, pages):
    extra = ("BILL_CODE", "BALANCE_TYPE", "BALANCE_CUR_MONEY_TEXT", "BALANCE_DATE", "SETTLEMENT_WEIGHT", "PIECE_NUMBER")
    columns = "".join(f'<div header="{field}" field="{field}"></div>' for field in extra)
    monkeypatch.setitem(globals(), "PAGE", PAGE.replace('<div header="流水号"', columns + '<div header="流水号"'))
    session = _ronghui(monkeypatch, pages)
    monkeypatch.setattr(bills, "_read_user_info", lambda _: {"loginSiteCode": "10001", "loginSiteName": "邵阳大祥S站"})
    return session


def test_delivery_settlements_reject_another_login_station(monkeypatch):
    session = _settlement_session(monkeypatch, [])
    monkeypatch.setattr(bills, "_read_user_info", lambda _: {"loginSiteCode": "10002", "loginSiteName": "其他网点"})
    with pytest.raises(bills.PlatformBillError, match="登录网点"):
        bills.ronghui_settlement_rows("fake", ["R1"], timeout_sec=10)
    assert not session.posts


def _detail(code, order):
    return {"BILL_CODE": code, "BALANCE_ORDER": order, "SITE_NAME_CODE": "10001"}


def test_settlements_by_code_no_dates_paged_and_batched(monkeypatch):
    from shared.finance.delivery_bills import SETTLEMENT_ACCOUNT_ID

    codes = [f"R{i}" for i in range(2001)]
    session = _settlement_session(monkeypatch, [
        {"total": 2, "data": [_detail("R0", "A")]},
        {"total": 2, "data": [_detail("R0", "B")]},
        {"total": 1, "data": [_detail("R2000", "C")]},
    ])
    monkeypatch.setattr(bills, "_session_profile", lambda *args: "fake")
    result = asyncio.run(bills.delivery_bill_settlements_async(
        {"account_id": SETTLEMENT_ACCOUNT_ID, "codes": codes + [" r0 "]}, 10))
    assert [r["BALANCE_ORDER"] for r in result["rows"]] == ["A", "B", "C"]
    forms = [post[2] for post in session.posts]
    assert [f["pageIndex"] for f in forms] == [0, 1, 0]
    assert [f["BILL_CODE"].split(",") for f in forms] == [codes[:2000], codes[:2000], codes[-1:]]
    for form in forms:
        assert form["CODE"].splitlines() == form["BILL_CODE"].split(",")
        assert form["SITE_NAME_CODE"] == "10001" and form["searchOrderType"] == "BILL_CODE"
        assert not {"DATE", "BALANCE_DATE", "FINANCE_DATE", "DATE_TYPE"} & form.keys()


@pytest.mark.parametrize("pages", [
    [{"total": 1, "data": [_detail("R2", "A")]}],
    [{"total": 1, "data": [{**_detail("R1", "A"), "SITE_NAME_CODE": "999"}]}],
    [{"total": 1, "data": [_detail("R1", "")]}],
    [{"total": 2, "data": [_detail("R1", "A")]}, {"total": 2, "data": [_detail("R1", "A")]}],
    [{"total": 2, "data": [_detail("R1", "A")]}, {"total": 1, "data": []}],
    [{"total": 2, "data": [_detail("R1", "A")]}, {"total": 2, "data": []}],
    [{"total": 0, "data": [_detail("R1", "A")]}],
])
def test_settlements_reject_unrelated_or_incomplete_pages(monkeypatch, pages):
    _settlement_session(monkeypatch, pages)
    with pytest.raises(bills.PlatformBillError, match="融辉结算"):
        bills.ronghui_settlement_rows("fake", ["R1"], timeout_sec=10)


def test_settlements_no_unfiltered_request_or_partial_batches(monkeypatch):
    from shared.finance.delivery_bills import SETTLEMENT_ACCOUNT_ID

    session = _settlement_session(monkeypatch, [
        {"total": 1, "data": [_detail("R1", "A")]}, {"success": False, "message": "示例失败"}])
    with pytest.raises(bills.PlatformBillError):
        asyncio.run(bills.delivery_bill_settlements_async(
            {"account_id": SETTLEMENT_ACCOUNT_ID, "start": "2026-11-01", "end": "2026-11-03"}, 10))
    for codes in ([], [""], ["R1", " "], ["R1,R2"], [None]):
        with pytest.raises(bills.PlatformBillError):
            bills.ronghui_settlement_rows("fake", codes, timeout_sec=10)
    assert not session.posts
    monkeypatch.setattr(bills, "SETTLEMENT_CODE_BATCH", 1)
    with pytest.raises(bills.PlatformBillError, match="示例失败"):
        bills.ronghui_settlement_rows("fake", ["R1", "R2"], timeout_sec=10)
    assert len(session.posts) == 2


@pytest.mark.parametrize("detail,expected", [
    ([{"BILL_CODE": "R1", "DISPATCH_MODE": "自提", "ACCEPT_MAN": "示例"}], "自提"),
    ([{"BILL_CODE": "R2", "DISPATCH_MODE": "派送"}], "唯一匹配"),
    ([{"BILL_CODE": "R1", "DISPATCH_MODE": "派送"}] * 2, "唯一匹配"),
    ([{"BILL_CODE": "R1"}], "缺少配送方式"),
    (None, "查询失败"),
])
def test_only_resolve_exact_paid_waybill_requested_for_method_check(monkeypatch, detail, expected):
    from shared.finance.delivery_bills import SETTLEMENT_ACCOUNT_ID

    # R1 两笔有效派费只补查一次。R2 已有到货，R3 只有卸货费，R4 已删除，R5 无明细。
    lines = [{**_detail(code, str(i)), "BALANCE_TYPE": "付派送费" if i != 2 else "付卸货费",
              "BL_DEL": "是" if i == 3 else "否"} for i, code in enumerate(["R1", "R2", "R3", "R4", "R1"])]
    session = _settlement_session(monkeypatch, [{"total": len(lines), "data": lines},
                                                {"success": True, "result": {"data": detail}}])
    monkeypatch.setattr(bills, "_session_profile", lambda *args: "fake")
    params = {"account_id": SETTLEMENT_ACCOUNT_ID, "codes": ["R1", "R2", "R3", "R4", "R5"],
              "method_check_codes": ["R1", "R3", "R4", "R5"]}
    result = asyncio.run(bills.delivery_bill_settlements_async(params, 10))
    assert len(session.posts) == 2 and session.posts[1][2] == {"billCode": "R1"}
    methods = result["delivery_methods"]
    assert list(methods) == ["R1"]
    if expected == "自提":
        assert methods["R1"] == {"delivery_method": expected}
    else:
        assert expected in methods["R1"]["error"]
    with pytest.raises(bills.PlatformBillError, match="超出查询范围"):
        asyncio.run(bills.delivery_bill_settlements_async({**params, "method_check_codes": ["X"]}, 10))


def test_delivery_methods_isolate_partial_failure_and_deadline(monkeypatch):
    import time

    import requests

    from shared.finance.delivery_bills import STATION_NAME

    class Details(_RonghuiSession):
        def post(self, url, *, headers, data, timeout, allow_redirects=False):
            assert not allow_redirects and 0 < timeout <= 12
            code = data["billCode"]
            if code == "R2":
                raise requests.Timeout()
            return _Response({"success": True, "result": {"data": [{"BILL_CODE": code, "DISPATCH_MODE": " 派送 "}]}})

    monkeypatch.setattr(bills, "get_session_broker", lambda _: SimpleNamespace(
        open_capability_session=lambda capability, validate: Details([])))
    monkeypatch.setattr(bills, "_read_user_info", lambda _: {"loginSiteCode": "10001", "loginSiteName": STATION_NAME})
    codes = ["R1", "R2", "R3", "R4", "R5"]
    methods = bills._delivery_methods("fake", "10001", codes, time.monotonic() + 20)
    assert "查询失败" in methods.pop("R2")["error"]
    assert methods == {code: {"delivery_method": "派送"} for code in codes if code != "R2"}
    expired = bills._delivery_methods("fake", "10001", ["R1"], time.monotonic() - 1)
    assert "超时" in expired["R1"]["error"]
    with pytest.raises(bills.PlatformBillError, match="网点"):
        bills._delivery_methods("fake", "99999", ["R1"], time.monotonic() + 20)


def _waybills(**changes):
    return {"platform": "yunda", "account_id": "yunda_default", "action": "waybill_detail",
            "waybills": ["00001", "00002"], **changes}


def _wallet_line(serial="txn-1", number="00001", **changes):
    return {"account": "fixture", "serial_no": serial, "shipment_id": number, "setlm_exp": "5.0100",
            "trade_amount": 150, "trade_time": "2026-01-31 18:05:03", "trade_type_name": "扣款",
            "project_parent_name": "测试费用", "project_sub_name": "", "other": "never expose", **changes}


class _WalletSession(_YundaSession):
    def close(self):
        self.closed = True

    def __init__(self, tables, *, columns=None):
        super().__init__(None)
        self.tables = iter(tables)
        self.columns = columns or bills.YUNDA_WAYBILL_FIELDS

    def post(self, url, *, headers, timeout, files):
        self.posts.append((url.rsplit("/", 1)[-1], json.loads(files["message"][1])))
        if url.endswith("selectDynamicFileds"):
            fields = [{"field": k, "title": v, "fieldHide": 0} for k, v in self.columns.items()]
            return _Response({"success": True, "dataMap": json.dumps({"rows": fields})})
        return _Response(_wrap(next(self.tables)))


def test_wallet_read_only_by_exact_numbers_splits_serial_and_reads_all_pages(monkeypatch):
    rows = [_wallet_line(f"txn-{n}") for n in range(500)]
    final = _wallet_line("txn-1", "00002", setlm_exp="-0.10", trade_type_name="退款")
    session = _WalletSession([{"rows": rows, "total": "501"}, {"rows": [final], "total": 501}])
    _yunda(monkeypatch, session)
    query = bills.validate_query(_waybills())
    data = bills.yunda_bills("yunda", query, timeout_sec=5)
    assert session.closed
    assert data["total"] == 501 == len(data["rows"])
    assert data["waybills"] == ["00001", "00002"] and data["rows"][0]["setlm_exp"] == "5.0100"
    assert data["rows"][-1]["setlm_exp"] == "-0.10"
    assert all(set(row) == set(bills.YUNDA_WAYBILL_FIELDS) for row in data["rows"])
    assert [k for k, _ in session.posts] == ["selectDynamicFileds", "selectInterface", "selectInterface"]
    for page, (_, payload) in enumerate(session.posts[1:], 1):
        inner = json.loads(payload["message"])
        assert payload["tab_code"] == inner["menu_code"] == inner["template_code"] == "trade_bill_es"
        assert inner["wayBill"] == "00001,00002" and inner["queryType"] == inner["timeType"] == "1"
        assert inner["endTime"].endswith("23:59:59") and inner["start_time"].endswith("00:00:00")
        assert inner["page"] == page and inner["rows"] == 500
        assert inner["data_source"] == inner["tradeType"] == " "


def test_wallet_rejects_ambiguous_numbers_and_unrelated_inputs():
    for changes in ({"waybills": []}, {"waybills": "00001"}, {"waybills": ["A", "A"]},
                    {"waybills": ["A,123"]}, {"waybills": ["A\nB"]}, {"waybills": ["*"]},
                    {"waybills": [str(n) for n in range(51)]}, {"account_id": "unknown"},
                    {"page": "5"}, {"filters": {"account": "all"}}, {"action": "detail"}):
        with pytest.raises(DirectBusinessError):
            bills.validate_query(_waybills(**changes))


@pytest.mark.parametrize("rows,total", [
    ([_wallet_line()], 2), ([], -1), ([_wallet_line(number="000010")], 1),
    ([_wallet_line(), _wallet_line()], 2), ([_wallet_line(account=None)], 1),
    ([_wallet_line(), _wallet_line("txn-2", account="other")], 2),
    ([_wallet_line(serial="")], 1), ([None], 1),
])
def test_wallet_fails_closed_on_inconsistent_trade_result(rows, total):
    session = _WalletSession([{"total": total, "rows": rows}])
    with pytest.raises(ValueError):
        bills._yunda_waybill_bills(session, ["00001"], 5)


def test_wallet_no_data_and_renamed_header_are_different():
    empty = {"rows": [], "total": 0}
    result = bills._yunda_waybill_bills(_WalletSession([empty]), ["00001"], 5)
    assert result == {"waybills": ["00001"], "total": 0, "rows": []}
    wrong = _WalletSession([empty], columns={**bills.YUNDA_WAYBILL_FIELDS, "setlm_exp": "汇总金额"})
    with pytest.raises(ValueError, match="columns"):
        bills._yunda_waybill_bills(wrong, ["00001"], 5)


def test_waybill_detail_registered_read_contract_and_binding_change(monkeypatch):
    from uuid import uuid4

    from agent.tool_registry import ToolRegistry
    from agent.tms_runtime.direct_business import DirectBusinessService

    async def call_read(operation, handler, account_ids):
        assert operation == "platform-prepay-bills" and account_ids == ("yunda_default",)
        return await handler()

    service = DirectBusinessService(registry=ToolRegistry(), invocation_service=SimpleNamespace(call_read=call_read))
    service.register_read("platform-prepay-bills", bills.platform_prepay_bills_async)
    session = _WalletSession([{"total": 1, "rows": [_wallet_line()]}])
    _yunda(monkeypatch, session)
    monkeypatch.setattr(bills, "_session_profile", lambda *_: "yunda")
    response = asyncio.run(service.invoke("platform-prepay-bills", _waybills(),
                                         principal={"actor_id": "fixture", "roles": ["admin"]},
                                         request_id=str(uuid4()), timeout_sec=5))
    assert response["ok"] and response["data"]["waybills"] == _waybills()["waybills"]
    assert response["data"]["rows"][0]["shipment_id"] == "00001"
    assert "trade_amount" not in response["data"]["rows"][0]
    profiles = iter(("yunda", "changed"))
    monkeypatch.setattr(bills, "_session_profile", lambda *_: next(profiles))
    _yunda(monkeypatch, _WalletSession([{"total": 0, "rows": []}]))
    with pytest.raises(DirectBusinessError, match="绑定已变更"):
        asyncio.run(bills.platform_prepay_bills_async(_waybills(), timeout_sec=5))
