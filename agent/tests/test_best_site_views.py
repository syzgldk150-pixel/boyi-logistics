"""Local site-only, staff-free projections and live arrival response checks."""
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from agent.tms_runtime import best_arrivals as live, best_embedded as embedded, best_site_views as site
from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.report_table import Budget

QUERY = {"page": 1}
SCOPE = ("7", 11, "01")
DAY = "2026-12-30"


def reader(spec):
    return SimpleNamespace(scope=SCOPE, available=lambda: [spec], identity=Mock(return_value=SCOPE),
                           request=Mock(), notice_user=Mock(return_value=42))


def network(monkeypatch, **update):
    r = reader(site.NETWORK)
    identity = {"name": "本站", "code": "0083", "parentSiteId": 9}
    info = {**identity, "id": 7, "status": "ENABLE", "siteAttr": "JOIN", "typeName": "服务站",
            "parentName": "上级站", "parentId": 9, "parentDistance": 120, "latestLeaveTime": DAY + " 18:20:00",
            "address": "不可见", "phone": "不可见", **update}
    r.request.side_effect = [{"siteVo": identity}, {"vo": {"site": info, "childSite": [{"name": "不可见"}]}}]
    monkeypatch.setattr(site, "_site_scope", lambda *args, **kwargs: SCOPE)
    return r


def test_network_is_bound_to_the_identity_and_the_exact_response(monkeypatch):
    r = network(monkeypatch)
    result = site.read(r, site.NETWORK, QUERY)
    assert r.request.call_args.kwargs["json"] == {"siteId": "7", "fourCantonId": None}
    row, = result["rows"]
    assert row["latestLeaveTime"] == "18:20" and row["code"] == "0083"
    assert row["status"] == "在用" and row["siteAttr"] == "加盟" and "不可见" not in str(result)
    assert len(row) == len(result["columns"]) == 8
    for extra in ({"id": 3}, {"name": "其他"}, {"code": "0010"}, {"latestLeaveTime": "13:01"},
                  {"status": "OTHER"}, {"parentId": 2}, {"siteAttr": ""}, {"parentDistance": False}):
        with pytest.raises(DirectBusinessError):
            site.read(network(monkeypatch, **extra), site.NETWORK, QUERY)


def test_driver_count_never_includes_personal_details():
    r = reader(site.DRIVERS)
    block = {"count": 1, "currentPage": 1, "pageSize": 30, "list": [{"siteId": 7, "name": "不可见"}]}
    r.request.return_value = {"pageList": block}
    data = site.read(r, site.DRIVERS, QUERY)
    assert data["rows"] == [{"registered": 1}] and "不可见" not in str(data)
    assert r.request.call_args.kwargs["json"] == {"pageNumber": 1, "pageSize": 30}
    for change in ({"count": False}, {"currentPage": 0}, {"pageSize": 20}, {"list": []},
                   {"list": [{"siteId": 8}]}):
        r.request.return_value = {"pageList": {**block, **change}}
        with pytest.raises(DirectBusinessError):
            site.read(r, site.DRIVERS, QUERY)
    r.request.return_value = {"pageList": {"count": 0, "pageSize": 0, "currentPage": 0, "list": []}}
    assert site.read(r, site.DRIVERS, QUERY)["rows"] == [{"registered": 0}]


def test_task_count_stays_within_the_requested_time_and_rechecks_current_staff():
    q = {**QUERY, "date_from": DAY, "date_to": DAY}
    r = reader(site.TASKS)
    r.request.return_value = {"voList": [{"name": "不可见"}]}
    result = site.read(r, site.TASKS, q)
    assert result["rows"] == [{"returned": 1}]
    assert r.request.call_args.kwargs["json"] == {
        "createdTimeStart": DAY + " 00:00:00", "createdTimeEnd": DAY + " 23:59:59"}
    for bad in ({}, {"voList": [], "total": 1}, {"voList": [{}]}, {"voList": None}):
        r.request.return_value = bad
        with pytest.raises(DirectBusinessError):
            site.read(r, site.TASKS, q)
    r.request.return_value = {"voList": []}
    r.notice_user.side_effect = [42, 43]
    with pytest.raises(DirectBusinessError):
        site.read(r, site.TASKS, q)
    with pytest.raises(DirectBusinessError):
        site.read(r, site.TASKS, {**q, "page": 2})
    with pytest.raises(DirectBusinessError):
        site.read(r, site.NETWORK, QUERY)


def test_old_dispatch_only_requests_tasks_and_disallows_cross_site_or_date():
    q = {**QUERY, "date_from": "2026-12-31", "date_to": "2026-12-31"}
    r = reader(site.DISPATCH_TASKS)
    item = {"siteId": 7, "createdTime": "2026-12-31 22:15:00", "driver": "不可见"}
    r.request.return_value = {"voList": [item]}
    data = site.read(r, site.DISPATCH_TASKS, q)
    assert data["rows"] == [{"returned": 1}] and "不可见" not in str(data)
    assert r.request.call_count == 1 and r.request.call_args.args[:3] == (
        "POST", "/ltlv5-war/web/dispatchTask/searchDispatchTask", "/settings/attendManage/dispatchCarList")
    assert r.request.call_args.kwargs["json"] == {
        "createdTimeStart": "2026-12-31 00:00:00", "createdTimeEnd": "2027-01-01 00:00:00", "siteId": None}
    for extra in ({"siteId": 8}, {"createdTime": "2027-01-01 00:00:00"}, {"createdTime": None}):
        r.request.return_value = {"voList": [{**item, **extra}]}
        with pytest.raises(DirectBusinessError):
            site.read(r, site.DISPATCH_TASKS, q)


def make_gate():
    page = SimpleNamespace()
    page.main_frame = SimpleNamespace(page=page, parent_frame=None)
    gate = embedded._Gate(page, SimpleNamespace(budget=Budget(15)), embedded._ARRIVALS, QUERY)
    gate.opened = True
    schedule = SimpleNamespace(frame=page.main_frame, method="POST", resource_type="xhr", redirected_from=None,
                               url=live.BEST_ORIGIN + live.SCHEDULE, post_data_json={"type": "ACQUIRE", "status": "ENABLE"})
    query = SimpleNamespace(frame=page.main_frame, method="GET", resource_type="xhr", redirected_from=None,
                            url=live.BEST_ORIGIN + live.ARRIVALS + "?currentPage=1&pageSize=30&hubCode=A50&_=1234567890123")
    return gate, schedule, query


def test_only_the_single_original_hub_can_be_queried_by_the_main_frame():
    gate, schedule, query = make_gate()
    assert not gate.allow(query)
    schedule.post_data_json["other"] = 1
    assert not gate.allow(schedule)
    del schedule.post_data_json["other"]
    assert gate.allow(schedule) == "schedule" and not gate.allow(schedule)
    gate.arrivals.accept({"code": "200", "voList": [{"hubCode": "A50"}]})
    assert gate.allow(query) == "query" and not gate.allow(query)
    url = gate.arrivals.page_url(query, {"page": 2})
    assert url.startswith(live.BEST_ORIGIN + live.ARRIVALS + "?")
    assert parse_qs(urlsplit(url).query) == {"currentPage": ["2"], "pageSize": ["30"],
                                           "hubCode": ["A50"], "_": ["1234567890123"]}


@pytest.mark.parametrize("mutation", ["empty", "several", "wrong_code", "different", "duplicate", "extra"])
def test_reject_ambiguous_hub_or_changed_form(mutation):
    gate, schedule, query = make_gate()
    assert gate.allow(schedule) == "schedule"
    hub = {"hubCode": "A50"}
    with pytest.raises(DirectBusinessError):
        gate.arrivals.accept({"code": "401" if mutation == "wrong_code" else 200,
                              "voList": {"empty": [], "several": [hub, hub]}.get(mutation, [hub])})
        query.url = {"different": query.url.replace("A50", "B51"), "duplicate": query.url + "&hubCode=A50",
                     "extra": query.url + "&submit=1"}[mutation]
        gate.allow(query)


def test_empty_arrivals_require_an_explicit_matching_dom_and_no_page_errors():
    gate, schedule, query = make_gate()
    assert gate.allow(schedule)
    gate.arrivals.accept({"code": 200, "voList": [{"hubCode": "A50"}]})
    assert gate.allow(query)
    handle = Mock()
    frame = Mock()
    frame.wait_for_function.return_value = handle
    handle.json_value.return_value = {"empty": True, "rows": []}
    data = gate.arrivals.render(frame, {"code": "200"}, QUERY, Budget(10))
    assert data["status"] == "no_data" and data["total"] == 0
    assert all(col["title"] not in {"收件地址", "货物名称"} for col in data["columns"])
    handle.dispose.assert_called_once()
    handle.json_value.return_value = {"empty": False, "rows": []}
    for body in ({"code": 401}, {"code": 200, "error": 1}, {"code": 200}, {"code": 200, "pageList": None}):
        with pytest.raises(DirectBusinessError):
            gate.arrivals.render(frame, body, QUERY, Budget(10))
    block = {"pageSize": 30, "currentPage": 1, "count": 1, "list": [{"hubCode": "A50", "transOrderCode": "8800000001"}]}
    handle.json_value.return_value = {"empty": False, "rows": [["8800000001"] + [""] * (len(live._FIELDS) - 1)]}
    data = gate.arrivals.render(frame, {"code": 200, "pageList": block}, QUERY, Budget(10))
    assert data["rows"][0]["bill"] == "8800000001"
    for key in (None, "8800000002"):
        wrong = {**block, "list": [{"hubCode": "A50", "code": key, "memo": "8800000001"}]}
        with pytest.raises(DirectBusinessError):
            gate.arrivals.render(frame, {"code": 200, "pageList": wrong}, QUERY, Budget(10))
    block["list"][0]["hubCode"] = "OTHER"
    with pytest.raises(DirectBusinessError):
        gate.arrivals.render(frame, {"code": 200, "pageList": block}, QUERY, Budget(10))


DEST = "湖南省/长沙市/雨花区"
AREA = {"name": "雨花区", "namePath": "中国|湖南省|长沙市|雨花区", "parentName": "长沙市",
        "status": "ENABLE", "id": 23, "parentId": 9}
ROUTE_ROW = {"outletCenterId": 11, "outletCenterCode": "100", "outletCenterName": "目的分拨",
             "centerRoute": "始发分拨[0 13:40]->目的分拨[1 04:30]", "customer": "不可见"}
RQ = {**QUERY, "destination": DEST, "date_from": DAY, "date_to": DAY}


@pytest.mark.parametrize("weekday,date,label", [(3, DAY, "星期三"), (7, "2026-12-27", "星期日"), (1, "2026-12-28", "星期一")])
def test_route_resolves_the_enabled_path_and_passes_the_specific_weekday(weekday, date, label):
    r = reader(site.ROUTE)
    r.request.side_effect = [{"voList": [dict(AREA, namePath="中国|其他省|同名市|雨花区"), AREA]},
                             {"voList": [ROUTE_ROW]}]
    result = site.read(r, site.ROUTE, dict(RQ, date_from=date, date_to=date))
    first, second = r.request.call_args_list
    assert first.args[:3] == ("POST", "/ltlv5-war/web/cantonInfo/searchCantonInfo", site.ROUTE.path)
    assert first.kwargs["json"] == {"name": "雨花区"}
    assert second.args[:3] == ("POST", "/ltlv5-war/web/coolBeeRoute/searchCenterRoute", site.ROUTE.path)
    assert second.kwargs["json"] == {"dayOfWeek": weekday, "cityId": "9", "areaId": "23"}
    assert [c["title"] for c in result["columns"]] == ["序列号", "查询日期", "目的分拨", "路由"]
    assert result["rows"] == [{"sequence": 1, "weekday": label, "outletCenterName": "目的分拨",
                               "centerRoute": "始发分拨[0 13:40]→目的分拨[1 04:30]"}]
    assert r.notice_user.call_count == 2 and r.identity.called


@pytest.mark.parametrize("candidates", [[], [AREA, AREA], [dict(AREA, status="DISABLE")], [dict(AREA, id=True)],
                                        [dict(AREA, namePath="中国|别省|别市|雨花区")], [dict(AREA, parentId=-1)],
                                        [dict(AREA, parentName="别市")], [AREA, dict(AREA, status="DISABLE")]])
def test_no_route_for_a_missing_ambiguous_or_conflicting_area(candidates):
    r = reader(site.ROUTE)
    r.request.return_value = {"voList": candidates}
    with pytest.raises(DirectBusinessError) as error:
        site.read(r, site.ROUTE, RQ)
    assert error.value.code == "DESTINATION_UNRESOLVED" and r.request.call_count == 1


def test_route_empty_invalid_content_changed_scope_and_extra_filters():
    r = reader(site.ROUTE)
    for extra in ({"page": 2}, {"date_to": "2026-12-31"}, {"waybill_no": "ABC123"}, {"destination": "雨花区"}):
        with pytest.raises(DirectBusinessError):
            site.read(r, site.ROUTE, {**RQ, **extra})
        r.request.assert_not_called()
    for reply in ({}, {"voList": [], "hasMore": True}, {"voList": [None]}, {"voList": [dict(ROUTE_ROW, dayOfWeek=4)]},
                  {"voList": [dict(ROUTE_ROW, centerRoute="<script>")]},
                  {"voList": [dict(ROUTE_ROW, centerRoute="分拨[0 25:60]")]},
                  {"voList": [dict(ROUTE_ROW, centerRoute="分拨[0 00:00]->")]},
                  {"voList": [ROUTE_ROW] * 501}):
        r.request.side_effect = [{"voList": [AREA]}, reply]
        with pytest.raises(DirectBusinessError):
            site.read(r, site.ROUTE, RQ)
    r.request.side_effect = [{"voList": [AREA]}, {"voList": []}] * 2
    assert site.read(r, site.ROUTE, RQ)["status"] == "no_data"
    r.notice_user.side_effect = [42, 43]
    with pytest.raises(DirectBusinessError):
        site.read(r, site.ROUTE, RQ)


_DELAY_NUMBER = "82900000001"
_DELAY_QUERY = {**QUERY, "waybill_no": _DELAY_NUMBER}
_DELAY_PAGE = {"count": 0, "currentPage": 1, "pageSize": 50, "list": []}
_DELAY_ENTRY = {"transOrderCode": _DELAY_NUMBER, "registerSiteName": "本站", "registerSiteId": 7,
                "createdTime": "2026-12-19 08:09:10", "applyDays": 2, "approvalTime": "2026-12-19 08:12:16",
                "approvalDays": 0, "delayApplyReason": "不可见", "approvalInstruction": "不可见", "approvalStatus": "不可见"}


def test_delay_only_looks_up_the_explicit_bill_without_new_withhold_or_registration():
    r = reader(site.DELAY)
    assert site.DELAY.describe()["requires_waybill"] and "不提交" in site.DELAY.describe()["scope_note"]
    with pytest.raises(ValueError):
        site.DELAY.prepare({"platform": "best", **QUERY})
    for bad in (QUERY, {**_DELAY_QUERY, "date_from": DAY}, {**_DELAY_QUERY, "waybill_no": "123X"}):
        with pytest.raises(DirectBusinessError):
            site.read(r, site.DELAY, bad)
    r.request.assert_not_called()
    r.request.return_value = {"pageList": _DELAY_PAGE}
    data = site.read(r, site.DELAY, _DELAY_QUERY)
    assert data["status"] == "no_data" and data["total"] == 0 and not data["rows"] and len(data["columns"]) == 6
    r.request.assert_called_once_with("POST", "/ltlv5-war/web/withhold/delayApply/searchCodWithholdDelayApplyList",
                                      "/examineAndException/others/withholdDelayApply", site._json,
                                      json={"pageNumber": 1, "currentPage": 1, "pageSize": 50,
                                            "transOrderCode": _DELAY_NUMBER})
    r.notice_user.side_effect = [42, 43]
    with pytest.raises(DirectBusinessError):
        site.read(r, site.DELAY, _DELAY_QUERY)


@pytest.mark.parametrize("change", [
    {"list": None}, {"count": True}, {"count": 1}, {"currentPage": True}, {"pageSize": 20},
    {"currentPage": 0, "pageSize": 0}, {"count": -1}, {"list": "[]"},
])
def test_delay_is_not_empty_when_server_page_is_invalid(change):
    r = reader(site.DELAY)
    r.request.return_value = {"pageList": {**_DELAY_PAGE, **change}}
    with pytest.raises(DirectBusinessError):
        site.read(r, site.DELAY, _DELAY_QUERY)


def test_delay_scopes_every_row_and_only_returns_verified_visible_columns(monkeypatch):
    r = reader(site.DELAY)
    monkeypatch.setattr(site, "_site_scope", lambda *args, **kwargs: SCOPE)

    def fetch(**changes):
        r.request.side_effect = [
            {"pageList": {**_DELAY_PAGE, "currentPage": 2, "count": 51, "list": [{**_DELAY_ENTRY, **changes}]}},
            {"siteVo": {"name": "本站", "code": "0083"}}]
        return site.read(r, site.DELAY, {**_DELAY_QUERY, "page": 2})

    result = fetch()
    assert result["total"] == 51 and result["page_size"] == 50 and not result["has_more"]
    assert r.request.call_args_list[0].kwargs["json"] == {
        "pageNumber": 2, "currentPage": 2, "pageSize": 50, "transOrderCode": _DELAY_NUMBER}
    assert len(result["rows"][0]) == 6 and result["rows"][0]["approvalDays"] == 0 and "不可见" not in str(result)
    assert fetch(approvalTime=None, approvalDays=None)["rows"][0]["approvalDays"] is None
    for bad in ({"transOrderCode": "82900000002"}, {"registerSiteId": 8}, {"registerSiteName": "外站"},
                {"registerSiteCode": "9999"}, {"applyDays": True}, {"approvalTime": "2026-02-30 12:30:31"}, {"approvalDays": -1},
                {"createdTime": "2026-12-19"}, {"approvalDays": False}):
        with pytest.raises(DirectBusinessError):
            fetch(**bad)
    r.identity.return_value = ("8", 11, "01")
    with pytest.raises(DirectBusinessError):
        fetch()


_ISSUE_DATE = "2026-12-18"
_ISSUE_QUERY = {"date_from": _ISSUE_DATE, "date_to": _ISSUE_DATE, "page": 1}
_ISSUE_SITE = {"name": "本站", "code": "007"}
_ISSUE = {"id": 501, "code": "82900000001", "acceptSiteIds": [7], "acceptSites": "本站",
          "registerSiteId": 9, "registerSiteCode": "009", "registerSiteName": "寄件网点",
          "registerTime": _ISSUE_DATE + " 11:30:00", "scanCode": "DEMO-001", "processStatus": "处理中",
          "urgent": False, "description": "不可展示", "replyContent": "不可展示", "creator": "不可展示"}
_REPORTED_ISSUE = {**_ISSUE, "registerSiteId": 7, "registerSiteCode": "007", "registerSiteName": "本站",
                   "acceptSiteIds": [9], "acceptSites": "接收网点"}


def _issues(monkeypatch, spec, records, **overrides):
    r = reader(spec)
    monkeypatch.setattr(site, "verified_site", lambda ref: _ISSUE_SITE)
    r.request.return_value = {"pageList": {"currentPage": 1, "pageSize": 500, "count": len(records),
                                           "list": records, **overrides}}
    return r


@pytest.mark.parametrize("spec,base,endpoint", [
    (site._RECEIVED, _ISSUE, "searchProblemNewsForAccepter"),
    (site._REPORTED, _REPORTED_ISSUE, "searchProblemNewsForRegister"),
])
def test_problem_directions_never_drop_the_site_or_period_and_keep_each_issue(monkeypatch, spec, base, endpoint):
    items = [base, {**base, "id": 502}, {**base, "id": 503, "code": "82900000002"}]
    r = _issues(monkeypatch, spec, items)
    result = site.read(r, spec, {**_ISSUE_QUERY, "waybill_no": base["code"]})
    assert result["total"] == 2 and [row["code"] for row in result["rows"]] == [base["code"]] * 2
    assert "不可展示" not in str(result) and all(row["urgent"] is False and "id" not in row for row in result["rows"])
    assert r.request.call_count == 1 and r.request.call_args.args[:3] == (
        "POST", "/ltlv5-war/web/problemNew/" + endpoint, "/examineAndException/others/problemHandle")
    form = r.request.call_args.kwargs["json"]
    assert form == {"currentPage": 1, "pageSize": 500, "status": "ENABLE", "operSiteId": 7,
                    "sorts": [], "exportFull": False, "urgent": None, "processStatus": None,
                    "registerStartTime": _ISSUE_DATE + " 00:00:00", "registerEndTime": _ISSUE_DATE + " 23:59:59",
                    "problemTypeId": None, "registerSiteId": None, **({"acceptSiteId": None} if spec == site._REPORTED else {})}
    assert site.read(r, spec, {**_ISSUE_QUERY, "waybill_no": "82900000003"})["status"] == "no_data"
    assert site.read(r, spec, _ISSUE_QUERY)["total"] == 3
    r.notice_user.side_effect = [41, 42]
    with pytest.raises(DirectBusinessError):
        site.read(r, spec, _ISSUE_QUERY)


@pytest.mark.parametrize("bad", [
    {"acceptSiteIds": [9]}, {"acceptSiteIds": [7, 7]}, {"acceptSiteIds": "7"}, {"operSiteId": 9},
    {"acceptSiteIds": [7, 9], "acceptSites": "他站、本站"},
    {"acceptSites": "本站二部"}, {"registerTime": "2026-12-19 00:00:00"}, {"registerTime": None},
    {"scanCode": ""}, {"id": 501}, {"id": True}, {"code": None},
])
def test_problem_filter_must_verify_unmatched_rows_too(monkeypatch, bad):
    rows = [_ISSUE, {**_ISSUE, "code": "82900000002", "id": 502, **bad}]
    r = _issues(monkeypatch, site._RECEIVED, rows)
    with pytest.raises(DirectBusinessError):
        site.read(r, site._RECEIVED, {**_ISSUE_QUERY, "waybill_no": _ISSUE["code"]})


def test_registrations_require_own_site_and_complete_one_request_result(monkeypatch):
    for change in ({"registerSiteId": 8}, {"registerSiteName": "异地"}, {"registerSiteCode": "008"}):
        r = _issues(monkeypatch, site._REPORTED, [{**_REPORTED_ISSUE, **change}])
        with pytest.raises(DirectBusinessError):
            site.read(r, site._REPORTED, _ISSUE_QUERY)
    for broken in ({"currentPage": 2}, {"pageSize": 30}, {"list": None}, {"count": 1}, {"count": False}, {"count": 501}):
        r = _issues(monkeypatch, site._REPORTED, [], **broken)
        with pytest.raises(DirectBusinessError):
            site.read(r, site._REPORTED, _ISSUE_QUERY)
    records = [{**_REPORTED_ISSUE, "id": index, "scanCode": f"P-{index:03d}"} for index in range(1, 25)]
    r = _issues(monkeypatch, site._REPORTED, records)
    first = site.read(r, site._REPORTED, _ISSUE_QUERY)
    records.reverse()
    last = site.read(r, site._REPORTED, {**_ISSUE_QUERY, "page": 2})
    assert first["snapshot"] == last["snapshot"] and len(last["rows"]) == 4 and not last["has_more"]
    assert len({row["scanCode"] for row in first["rows"] + last["rows"]}) == 24
    assert r.request.call_args.kwargs["json"]["currentPage"] == 1
    with pytest.raises(DirectBusinessError):
        site.read(r, site._REPORTED, {**_ISSUE_QUERY, "page": 3})
