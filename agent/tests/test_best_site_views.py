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
