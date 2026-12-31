"""Offline checks for current-menu binding, page completeness and multi-platform source contracts."""
from __future__ import annotations

from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent.tms_runtime import (
    reports_best as best, reports_ronghui as rh, reports_yunda as yd, reports_yunda_finance as finance,
)
from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.platform_waybill_print import RONGHUI_ORIGIN
from agent.tms_runtime.report_table import Budget
from shared.platform_reports import safe_column, validated_result, ACCOUNTS

DAY = "2026-12-30"
DATE = {"date_from": DAY, "date_to": DAY, "page": 1}


def spec_for(provider, name):
    item, = [spec for spec in provider.REPORTS if spec.name == name]
    return item


def page(payload, status=200):
    content = json.dumps(payload, ensure_ascii=False).encode()
    return SimpleNamespace(content=content, status_code=status, json=lambda: payload, is_redirect=False)


@pytest.mark.parametrize("provider,platform", [(rh, "ronghui"), (yd, "yunda"), (best, "best")])
def test_only_readable_catalog_entries_with_valid_filters(provider, platform):
    account, label = ACCOUNTS[platform][0]
    q = {"platform": platform, "action": "list", "account_id": account}
    rows = [s.describe() for s in provider.REPORTS]
    envelope = {"ok": True, "data": {**q, "account": label, "total": len(rows), "reports": rows,
                                    "status": "read", "fetched_at": "2026-12-30 10:10:10"}}
    assert validated_result(q, envelope)["reports"] == rows
    for spec in provider.REPORTS:
        assert spec.menu and spec.name and spec.menu.strip() == spec.menu
        if isinstance(spec, (yd.Form, best.Form)):
            assert spec.route.startswith("/") and spec.method in {"GET", "POST"}
            assert any(safe_column(*col) for col in spec.columns)
        if isinstance(spec, finance.Finance):
            assert set(spec.required.split()) <= set(spec.fields.split())
        if isinstance(spec, rh.Form):
            assert spec.call and bool(spec.span or spec.dates) == bool(spec.basis)
            assert bool(spec.by_number) == bool(spec.waybill)
        if spec.basis:
            assert spec.prepare(DATE)["date_from"] == DAY
        else:
            with pytest.raises(ValueError):
                spec.prepare(DATE)


def test_ronghui_current_page_and_form_are_closed():
    base = RONGHUI_ORIGIN + "/widget/home?pageId=page&authenticationKey=demo"
    assert rh.ronghui_widget({"url": base})["page_id"] == "page"
    for bad in (base + "#x", base + "&pageId=page", base.replace("/widget/home", "/other"),
                base.replace("https:", "http:"), base.replace(RONGHUI_ORIGIN, "https://example.invalid")):
        assert rh.ronghui_widget({"url": bad}) is None
    for flags in ({"visible": False}, {"disabled": True}, {"hidden": True}, {"enable": False}, {"children": [1]}):
        assert rh.ronghui_widget({"url": base, **flags}) is None
    spec = spec_for(rh, "派件运单查询")
    values = spec.payload(DATE, {"loginSiteCode": "S1"})
    assert values["DISPATCH_SITE_CODE"] == "S1" and values["pageIndex"] == 0
    assert json.loads(values["SEND_DATE"]) == {"start": "2026/12/30 00:00:00", "end": "2026/12/30 23:59:59"}
    with pytest.raises(DirectBusinessError):
        spec.payload(DATE, {})
    with pytest.raises(ValueError):
        spec_for(rh, "子单绑定主单查询").prepare({"page": 1})


def test_center_windows_preserve_source_ranges_and_zero_without_a_daily_sum(monkeypatch):
    spec = spec_for(rh, "分拨货量统计（分时）")
    assert spec.menu == spec_for(rh, "分拨货量统计").menu and spec.max_days == 1
    html = '<input name="SCAN_DATE" showTime="true">'
    fields = ("SITE_NAME", "TRANSFER__WEIGHT", "SEND_SETTLEMENT_WEIGHT", "DISP_SETTLEMENT_WEIGHT")
    cols = [(name, name) for name in fields]
    reader = SimpleNamespace(site="001", info={"loginSiteCode": "001", "loginSiteName": "本场"},
                             budget=Budget(51), session=object())
    form = dict(spec.payload(DATE, reader.info), SITE_FB_CODE="001")
    site = {"SITE_NAME": "本场", "SITE_CODE": "001"}
    row = dict(site, TRANSFER__WEIGHT=0, DISP_SETTLEMENT_WEIGHT=None, hidden="internal")
    empty, hit = {"total": 0, "rows": []}, {"total": 1, "rows": [row]}
    request = Mock(side_effect=[empty, empty, hit, hit, empty, hit])
    verify = Mock()
    monkeypatch.setattr(rh, "resolve_login_site_code", verify)
    monkeypatch.setattr(rh, "sleep", lambda _: None)
    monkeypatch.setattr(rh, "_ronghui_rows", request)

    def read(query=DATE, page_html=html, body=form):
        return rh._volume_windows(reader, {}, page_html, body, query, cols)

    data = read()
    assert data["total"] == 3 and [r["range_start"] for r in data["rows"]] == ["12:00:00", "14:00:00", "18:00:00"]
    assert [r["range_end"] for r in data["rows"]] == ["13:59:59", "15:59:59", "23:59:59"]
    assert all(r["TRANSFER__WEIGHT"] == 0 and r["DISP_SETTLEMENT_WEIGHT"] is None and "hidden" not in r
               for r in data["rows"])
    verify.assert_called_once_with(reader.session, explicit_site_code="001")
    ranges = []
    for call in request.call_args_list:
        body = call.args[3]
        assert body["LOGIN_SITE_CODE"] == body["SITE_FB_CODE"] == "001"
        assert body["SCAN_DATE"] == body["SEARCH_DATE_RANGE"] and body["pageIndex"] == 0
        ranges.append(json.loads(body["SCAN_DATE"]))
    assert ranges == [{"start": f"2026/12/30 {a:02}:00:00", "end": f"2026/12/30 {b:02}:59:59"}
                      for a, b in ((0, 5), (6, 11), (12, 13), (14, 15), (16, 17), (18, 23))]
    request.side_effect = [empty] * 6
    assert read()["status"] == "no_data"
    for bad in (dict(row, SITE_CODE="002"), dict(row, SITE_NAME="他站"), site):
        request.side_effect = [hit, {"total": 1, "rows": [bad]}]
        with pytest.raises(DirectBusinessError):
            read()
    for invalid in ({"total": 2, "rows": [row, row]}, {"total": 1, "rows": []}, {"total": False, "rows": []}):
        request.side_effect = [hit, invalid]
        with pytest.raises(DirectBusinessError):
            read()
    request.side_effect = [hit, TimeoutError()]
    with pytest.raises(TimeoutError):
        read()
    request.reset_mock()
    for kwargs in ({"query": dict(DATE, page=2)}, {"page_html": "<input>"}, {"body": dict(form, SITE_FB_CODE="002")},
                   {"query": dict(DATE, date_from="2026-12-29")}):
        with pytest.raises(DirectBusinessError):
            read(**kwargs)
    request.assert_not_called()


def test_ronghui_statement_filters_are_the_complete_original_default():
    def field(key):
        return ("""<div id='%s' name='%s' value='甲,乙' valueField='ID' """
                """data='[{"ID":"甲"},{"ID":"乙"}]'></div>""") % (key, key)
    html = field("TEMP3") + field("TEMP5")
    assert rh._SettlementFilters().read(html) == {"TEMP3": "甲,乙", "TEMP5": "甲,乙"}
    for bad in (field("TEMP3"), html + field("TEMP3"), html.replace("甲,乙", "乙,甲"),
                html.replace("甲,乙", "甲"), html.replace("甲,乙", "甲,<tag>")):
        with pytest.raises(DirectBusinessError):
            rh._SettlementFilters().read(bad)


def test_scan_records_count_actual_directions_and_ignore_no_cross_site_rows(monkeypatch):
    from agent.tms_runtime.scripts import get_scan

    monkeypatch.setattr(get_scan, "DEFAULT_PAGE_SIZE", 2)
    monkeypatch.setattr(rh, "sleep", lambda _: None)
    reader = SimpleNamespace(site="001", info={"loginSiteCode": "001", "loginSiteName": "本场"},
                             budget=Budget(15), session=object())
    row = {"SCAN_DATE": DAY, "SCAN_SITE_CODE": "001", "SCAN_SITE": "本场"}
    first = [{**row, "SCAN_TYPE": "到件", "ROW_ID": 1}, {**row, "SCAN_TYPE": "卸车", "ROW_ID": "2"}]
    second = [{**row, "SCAN_TYPE": "卸车", "ROW_ID": 3}]
    spec = spec_for(rh, "扫描记录查询（卸车）")
    form = spec.payload(DATE, reader.info)

    def call(last, *, total=3, all_count=3):
        read = Mock(side_effect=[{"rows": first, "total": all_count}, {"rows": last, "total": total}])
        monkeypatch.setattr(rh, "_ronghui_rows", read)
        result = rh._scan_rows(reader, spec, DATE, {}, form)
        assert [c.args[3]["pageIndex"] for c in read.call_args_list] == ["0", "1"]
        assert all(c.args[3]["SCAN_TYPE"] == "到件" for c in read.call_args_list)
        return result

    assert call(second) == {"rows": [first[1], *second], "total": 2}
    with pytest.raises(DirectBusinessError):
        call([{**first[0], "ROW_ID": "1"}])  # The repeated arrival is outside the requested unloading type.
    for change in ({"SCAN_SITE": "别处"}, {"SCAN_SITE_CODE": "002"}, {"SCAN_DATE": "2026-12-29"},
                   {"SCAN_TYPE": "发件"}, {"ROW_ID": "1"}, {"ROW_ID": 2}, {"ROW_ID": None}, {"ROW_ID": True}):
        with pytest.raises(DirectBusinessError):
            call([{**second[0], **change}])
    with pytest.raises(DirectBusinessError):
        call(second, total=4)
    with pytest.raises(DirectBusinessError):
        call(first, total=4, all_count=4)
    with pytest.raises(DirectBusinessError):
        call([])


def test_best_menus_and_original_paging():
    node = {"value": "报告", "isLeaf": True,
            "data": {"webParam3": "/report", "isEnable": True, "hide": False, "isOffLine": False}}
    assert list(best._menus([{"value": "甲", "children": [node]}])) == [("甲/报告", "/report")]
    for update in ({"hide": True}, {"isOffLine": True}, {"isEnable": 0}):
        assert not list(best._menus([{**node, "data": {**node["data"], **update}}]))
    report = spec_for(best, "签收查询")
    assert report.payload(DATE, ("91", 18, []))["dispSiteId"] == 91
    block = {"count": 1, "currentPage": 1, "pageSize": 20, "list": [{"id": 1}]}
    assert best._block({"pageList": block}, report, DATE) == (block["list"], 1)
    for update in ({"currentPage": 0}, {"currentPage": 2}, {"count": True}, {"pageSize": 10},
                   {"count": 30, "currentPage": 0, "pageSize": 0}, {"list": [{"id": 1}] * 2}):
        with pytest.raises(DirectBusinessError):
            best._block({"pageList": {**block, **update}}, report, DATE)
    with pytest.raises(DirectBusinessError):
        best._block({"voList": [{}] * 20}, replace(report, kind="list"), DATE)


def test_best_requested_site_must_match_login_and_record():
    spec = spec_for(best, "签收查询")
    reader = best.Reader.__new__(best.Reader)
    reader.scope = ("10", 99, ["10"])
    reader.entries = ((spec.menu, spec.path),)
    reader.identity = Mock(return_value=reader.scope)
    reader.request = Mock(return_value={"pageList": {
        "count": 1, "currentPage": 1, "pageSize": 20, "list": [{"dispSiteId": 11}]}})
    with pytest.raises(DirectBusinessError):
        reader.read(spec, DATE)
    assert reader.request.call_args.kwargs["json"]["dispSiteId"] == 10
    reader.entries = ((spec.menu, spec.path),) * 2
    with pytest.raises(DirectBusinessError):
        reader.read(spec, DATE)
    assert reader.request.call_count == 1


def test_yunda_reject_foreign_redirects_and_unavailable_columns():
    spec = spec_for(yd, "网点查询")
    url = "https://" + spec.host + spec.path
    session = Mock()
    session.get.return_value = SimpleNamespace(is_redirect=True, headers={"Location": "https://example.invalid/a"})
    with pytest.raises(DirectBusinessError):
        yd._load_page(session, Budget(10), spec, url)
    assert session.get.call_count == 1 and not session.get.call_args.kwargs["allow_redirects"]
    for entry in (url + "#other", "http://" + spec.host + spec.path, url + "/save"):
        with pytest.raises(DirectBusinessError):
            yd._load_page(session, Budget(10), spec, entry)
    assert session.get.call_count == 1
    center = spec_for(yd, "第三方商家审核")
    html = '<input name="center_site" disabled value="测试分拨(12345678)">'
    assert yd._page_fields(center, SimpleNamespace(content=html.encode())) == {"center_site": "测试分拨(12345678)"}
    for invalid in (html + html, html.replace("disabled", ""), html.replace("12345678", "12")):
        with pytest.raises(DirectBusinessError):
            yd._page_fields(center, SimpleNamespace(content=invalid.encode()))


def test_yunda_no_data_is_specific_to_original_source():
    spec = spec_for(yd, "商家余量（新）")
    body = {"error_code": 40000, "message": "当前查询条件下没有商家信息！"}
    assert yd._report_page(spec, page(body, 400), {}) == ([], 0)
    for change in ({"data": []}, {"message": "读取失败"}, {"error_code": "40000"}, {"rows": []}):
        with pytest.raises(DirectBusinessError):
            yd._report_page(spec, page({**body, **change}, 400), {})
    with pytest.raises(DirectBusinessError):
        yd._report_page(spec_for(yd, "差错查询"), page(body, 400), {})
    with pytest.raises((ValueError, DirectBusinessError)):
        yd._decode(page({"success": True, "rows": []}))
    with pytest.raises((ValueError, DirectBusinessError)):
        yd._decode(page({"success": True, "total": 0, "rows": [], "count": 2}))
    values = {"recv_site_id": "1<br/>2", "recv_site_nm_arr": "甲<br>乙"}
    assert yd.problems.notifications(values) == [("甲", "1"), ("乙", "2")]
    with pytest.raises(DirectBusinessError):
        yd.problems.notifications({**values, "recv_site_id": "1"})


def test_yunda_forecast_must_be_scoped_to_both_current_branch_fields_and_date():
    scope = {"websiteCode": "12345678", "orgName": "示例业务部"}
    rights = {"deptCode": "12345678", "brch_id": "'12345678'"}
    session = Mock()

    def scope_for(data):
        session.get.return_value = page(data)
        return yd._forecast_scope(session, "https://rpts-kyrpts.yunda56.com:8081", {}, Budget(5), scope)

    assert scope_for(rights) == {"dest_brch": "12345678", "brch_id": "'12345678'"}
    for change in ({"brch_id": None}, {"deptCode": "12345679"}, {"brch_id": "'12345678','12345679'"}):
        with pytest.raises(DirectBusinessError):
            scope_for({**rights, **change})
    row = {"dest_brch_name": "示例业务部一号站", "due_delv_dt": DAY}
    yd._check_forecast([row], DATE, scope)
    for change in ({"due_delv_dt": "2025-12-30"}, {"dest_brch_name": "其他网点"}):
        with pytest.raises(DirectBusinessError):
            yd._check_forecast([{**row, **change}], DATE, scope)


def test_number_request_keeps_original_predicates_and_scope():
    number = "123456789"
    spec = spec_for(rh, "寄件运单查询")
    form = spec.payload(dict(DATE, waybill_no=number), {"loginSiteCode": "001"})
    assert form["BILL_CODE"] == number and form["SEND_SITE_CODE"] == "001" and form["REGISTER_DATE"]
    assert form.get("searchOrderInput", "") == ""
    scope = spec_for(rh, "分拣清单").payload(DATE, {"loginSiteCode": "001"})
    assert scope["SCAN_SITE_CODE"] == scope["LOGIN_SITE_CODE"] == "001"
    for name, field, limit in (("问题件发布", "shipNo[]", 200), ("问题件查询", "LogisticsId[]", 200),
                               ("寄件运单管理", "LogisticsId[]", 20), ("派件运单管理", "LogisticsId[]", 20)):
        search = spec_for(yd, name)
        assert search.payload(dict(DATE, waybill_no=number), {}) == {field: number, "rows": limit, "page": 1}
        control = yd.number_filter.REPORTS[name]
        item = {control.result: number, control.stamp: DAY + " 09:59:59", "prob_main_id": 5}
        before = {**item, control.stamp: "2026-12-29 23:59:59", "prob_main_id": 4}
        assert control.select([before, item], 2, number, DAY, DAY) == [item]
        for bad in ({**item, control.result: "123456788"}, {**item, control.stamp: ""}):
            with pytest.raises(ValueError):
                control.select([bad], 1, number, DAY, DAY)
        with pytest.raises(ValueError):
            control.select([item], 2, number, DAY, DAY)


def test_site_waybill_filter_checks_every_unmatched_row(monkeypatch):
    reader = SimpleNamespace(site="001", info={"loginSiteName": "本站"}, session=Mock(), budget=Budget(10))
    spec = spec_for(rh, "有到未发查询")
    query = dict(DATE, waybill_no="123456789")
    form = spec.payload(query, {"loginSiteCode": reader.site})
    assert form["SCAN_SITE_CODE"] == "001" and "BILL_CODE" not in form
    hit = {"BILL_CODE": "123456789", "SCAN_DATE": DAY, "SCAN_SITE": "本站"}
    another = {**hit, "BILL_CODE": "123456788"}
    data = Mock(return_value={"rows": [another, hit], "total": 2})
    monkeypatch.setattr(rh, "_ronghui_rows", data)
    assert rh._site_waybill_rows(reader, spec, query, {}, form) == {"rows": [hit], "total": 1}
    for change in ({"SCAN_SITE": "异地"}, {"SCAN_DATE": "2026-12-29"}, {"BILL_CODE": ""}):
        data.return_value = {"rows": [hit, {**another, **change}], "total": 2}
        with pytest.raises(DirectBusinessError):
            rh._site_waybill_rows(reader, spec, query, {}, form)


def test_snapshot_validates_all_rows_and_is_stable_across_order_changes():
    cols = [("ship_id", "主单号"), ("amount", "金额")]
    rows = [{"ship_id": str(300 + i), "amount": i, "hidden": "never"} for i in range(24)]
    first = yd.snapshot_table(DATE, cols, rows, len(rows))
    second = yd.snapshot_table(dict(DATE, page=2), cols, list(reversed(rows)), len(rows))
    assert first["snapshot"] == second["snapshot"] and first["has_more"] and not second["has_more"]
    assert sorted(r["amount"] for r in first["rows"] + second["rows"]) == list(range(24))
    assert "never" not in str(first)
    rows[0]["hidden"] = "different"
    assert first == yd.snapshot_table(DATE, cols, rows, 24)
    rows[-1]["amount"] = 99
    assert yd.snapshot_table(DATE, cols, rows, 24)["snapshot"] != first["snapshot"]
    for invalid in (23, 25, 501):
        with pytest.raises(DirectBusinessError):
            yd.snapshot_table(DATE, cols, rows, invalid)


def test_yunda_received_notice_list_is_pinned_to_site_person_and_day():
    spec = spec_for(yd, "查看留言")
    assert yd._match(spec, yd._NOTICE + "index.html#/inline/seemsg?tab=sample")
    assert not yd._match(spec, yd._NOTICE + "index.html#/inline/other")
    assert not yd._match(spec, yd._NOTICE + "index.html?site=other")
    scope = {"websiteCode": "12345678", "orgName": "测试站", "orgCode": "1234"}
    form = spec.payload(DATE, scope)
    assert form == {"is_contains_lower": "0", "release_by_self": "0", "page": 1, "rows": 20,
                    "start_date": DAY + " 00:00:00", "end_date": DAY + " 23:59:59"}
    actor = {"site_code": 12345678, "site_name": "测试站", "dept_code": "1234", "uid": 7}
    row = {"create_time": DAY + " 10:11:12", "receive_gs_bm": 12345678, "receive_gs_mc": "测试站",
           "ly_type": 1, "state": 0, "content": "不可转发的内容"}
    success = {"code": 1, "message": "查询成功", "data": {"total": 1, "rows": [row]}}

    def read(body=success, after=actor, before=actor):
        session = Mock()
        session.post.side_effect = [page({"code": 200, "data": before}), page(body), page({"code": 200, "data": after})]
        rows, total = yd._notice_rows(session, Budget(10), {}, form, scope)
        assert [call.args[0] for call in session.post.call_args_list] == [
            yd._NOTICE_API + path for path in ("index/index/get_user_info", "index/message/index", "index/index/get_user_info")]
        assert all(not c.kwargs["allow_redirects"] and c.kwargs["timeout"] > 0 for c in session.post.call_args_list)
        return yd.table(DATE, spec.columns, rows, total, size=spec.size)

    result = read()
    assert result["total"] == 1 and "不可转发" not in str(result)
    for bad in (dict(actor, site_code=12345679), dict(actor, dept_code="other"), dict(actor, site_name="其他站")):
        with pytest.raises(DirectBusinessError):
            read(before=bad)
    with pytest.raises(DirectBusinessError):
        read(after=dict(actor, uid=8))
    for change in ({"receive_gs_mc": "外站"}, {"receive_gs_bm": 12345670}, {"create_time": "2026-12-31 00:00:00"}):
        with pytest.raises(DirectBusinessError):
            read(dict(success, data={"total": 1, "rows": [{**row, **change}]}))
    for bad in (dict(success, code=0), dict(success, code=True), dict(success, message="失败"), dict(success, data={})):
        with pytest.raises(DirectBusinessError):
            read(bad)


def test_yunda_notice_sso_accepts_only_original_callback_and_strips_fragment():
    start = yd._NOTICE_API + "jwt_new"
    callback = yd._NOTICE_API + "get_token"
    auth = "https://ky-sso.yunda56.com/oauth/authorize?redirect_uri="
    challenge = page({"error_code": 9901, "data": {"redirect_url": start}}, status=401)

    def redirect(destination):
        return SimpleNamespace(is_redirect=True, status_code=302, headers={"Location": destination})

    session = Mock()
    session.get.side_effect = [redirect(auth + callback), redirect(callback + "?code=sample"),
                               redirect(yd._NOTICE + "index.html#/inbox"), page({})]
    yd._notice_login(session, Budget(10), challenge)
    assert [c.args[0] for c in session.get.call_args_list] == [
        start, auth + callback, callback + "?code=sample", yd._NOTICE + "index.html"]
    for wrong in ("https://example.invalid/", auth + "https://example.invalid/", auth + callback + "&redirect_uri=other"):
        session = Mock()
        session.get.return_value = redirect(wrong)
        with pytest.raises(DirectBusinessError):
            yd._notice_login(session, Budget(10), challenge)
        assert session.get.call_count == 1
    session = Mock()
    with pytest.raises(DirectBusinessError):
        yd._notice_login(session, Budget(10), page({"error_code": 9901, "data": {"redirect_url": start + "/x"}}, 401))
    session.get.assert_not_called()


def test_yunda_business_day_not_calendar_day():
    spec = spec_for(yd, "网点交件明细")
    q = spec.payload({"date_from": "2026-12-31", "date_to": "2026-12-31", "page": 1},
                     {key: "test" for _, key in spec.bind})
    assert q["startTm"] == "2026-12-31 10:30:00" and q["endTm"] == "2027-01-01 10:29:59"


def test_finance_tab_is_not_an_arbitrary_menu_or_external_redirect():
    spec = spec_for(yd, "单号交易明细及汇总（按日汇总）")
    url = f"https://{spec.host}{spec.path}?templateCode={spec.menu_code}&applicationCode=PCTab@SYS:{spec.application}"
    assert spec.matches(url)
    for bad in (url + "&templateCode=a", url + "&destination=other", url.replace("SYS:", "SYS:X"),
                url + "#a", url.replace(".com/", ".com.example.invalid/")):
        assert not spec.matches(bad)
    wrapper = finance._Reads(Mock(), Budget(10))
    with pytest.raises(DirectBusinessError):
        wrapper.post(finance.bills.YUNDA_APPEPT + "save", headers={}, timeout=10, files={})
    assert not wrapper.session.post.called


def test_finance_one_sided_rows_are_not_filled_in_and_hidden_tabs_never_run(monkeypatch):
    spec = spec_for(yd, "单号交易明细及汇总（单号汇总）")
    app = Mock(user_id="synthetic")
    visible = {"template_code": spec.tab, "tab_conceal": "0", "interface_skip": spec.skip}
    app.post.return_value = {"rows": [visible]}
    app.columns.return_value = [{"field": name, "title": name} for name in spec.required.split()]
    row = {"shipment_id": "demo", "trade_date": DAY, "income_amount": "0.00", "unlisted": "never"}
    response = {"rows": [row], "total": 1}
    read = Mock(return_value=response)
    monkeypatch.setattr(finance.branch, "request_page", read)
    result = finance._read(spec, app, DATE)
    assert result["rows"] == [{"shipment_id": "demo", "trade_date": DAY, "income_amount": "0.00"}]
    for update in ({"trade_date": "2026-11-30"}, {"income_amount": ""}, {"income_amount": None}):
        read.return_value = {"rows": [{**row, **update}], "total": 1}
        with pytest.raises(DirectBusinessError):
            finance._read(spec, app, DATE)
    read.reset_mock()
    for tabs in ([], [visible] * 2, [{**visible, "tab_conceal": "1"}], [{**visible, "interface_skip": -1}]):
        app.post.return_value = {"rows": tabs}
        with pytest.raises(DirectBusinessError):
            finance._read(spec, app, DATE)
    app.post.return_value = {"rows": [visible]}
    app.columns.return_value = app.columns.return_value[:-1]
    with pytest.raises(DirectBusinessError):
        finance._read(spec, app, DATE)
    assert not read.called


def test_unread_notices_bind_same_person_site_company_and_never_mark_read():
    from agent.tms_runtime.session_best_adapter import TMSAuthStateError, best_notice_user

    context = {"userVo": {"id": 42, "companyId": 7},
               "siteVo": {"id": 5, "companyId": 7, "companyTreePath": "3|7"}}
    scope = ("5", 7, ("3", "7"))

    def response(data):
        return SimpleNamespace(text="shippingContext(" + json.dumps(data) + ")", status_code=200)

    assert best_notice_user(response(context), scope) == 42
    with pytest.raises(TMSAuthStateError):
        best_notice_user(response(context), ("6", *scope[1:]))
    for user in ({}, {"id": True}, {"id": 0}, {"id": 42, "companyId": 1}):
        with pytest.raises(TMSAuthStateError):
            best_notice_user(response({**context, "userVo": {"companyId": 7, **user}}), scope)
    report = spec_for(best, "消息查询（本人近一天未读）")
    reader = best.Reader.__new__(best.Reader)
    reader.scope = scope
    reader.entries = ((report.menu, report.path),)
    reader.identity = Mock(return_value=reader.scope)
    reader.notice_user = Mock(side_effect=[42, 42, 42, 43])
    record = {"readed": False, "specityPersonId": 42, "recSiteId": 5, "noticeType": "测试", "title": "不返回"}
    reader.request = Mock(return_value={"pageList": {
        "count": 1, "currentPage": 1, "pageSize": 20, "list": [record]}})
    result = reader.read(report, {"page": 1})
    assert result["rows"] == [{"noticeType": "测试"}]
    assert reader.request.call_count == 1 and reader.request.call_args.args[1].endswith("/searchNotice")
    payload = reader.request.call_args.kwargs["json"]
    assert (payload["recSiteId"], payload["specityPersonId"], payload["readed"]) == (5, 42, False)
    with pytest.raises(DirectBusinessError):
        reader.read(report, {"page": 1})


@pytest.mark.parametrize("title,limit", [("运单数据修改记录", 48), ("网点申请修改运单记录", 20)])
def test_modification_log_can_use_the_remaining_slow_report_budget_once(monkeypatch, title, limit):
    spec = spec_for(rh, title)
    raw = Mock(return_value={"total": 0, "rows": []})
    monkeypatch.setattr(rh, "_ronghui_rows", raw)
    monkeypatch.setattr(rh, "resolve_login_site_code", Mock(return_value="001"))
    monkeypatch.setattr(rh, "ronghui_columns", lambda *_: [{"field": "BILL_CODE", "title": "运单号"}])
    session = Mock()
    session.get.return_value = SimpleNamespace(status_code=200, text=spec.call)
    reader = SimpleNamespace(pages={spec.menu: [{"url": "https://example.invalid/test"}]}, site="001",
                             info={"loginSiteCode": "001"}, session=session)
    for seconds in (51, 12):
        reader.budget = Budget(seconds)
        assert rh.Reader.read(reader, spec, DATE)["status"] == "no_data"
        raw.assert_called_once()
        assert min(seconds, limit) - 1 < raw.call_args.args[-1] <= min(seconds, limit)
        raw.reset_mock()
