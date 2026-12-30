"""Only the exact original view can produce a business result."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent.tms_runtime import best_embedded as embedded, report_browser, reports_best as best
from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.report_table import Budget
from agent.tms_runtime.session_best_adapter import BEST_ORIGIN

DAY = "2026-12-30"
Q = {"date_from": DAY, "date_to": DAY, "page": 1}
SITE = ("8", 6, ("1", "6"))


def _reader(spec, payload):
    reader = object.__new__(best.Reader)
    reader.entries = [(spec.menu, spec.path)]
    reader.scope = SITE
    reader.identity = Mock(return_value=SITE)
    reader.request = Mock(return_value=payload)
    return reader


def test_forecast_checks_both_clock_ranges_and_site():
    spec = next(s for s in best.REPORTS if s.name == "到件预报查询")
    row = {"siteId": 8, "scanDate": DAY + " 12:34:56", "amount": 0, "hidden": "x"}
    reader = _reader(spec, {"pageList": {"currentPage": 1, "pageSize": 20, "count": 1, "list": [row]}})
    data = reader.read(spec, Q)
    assert data["rows"] == [{"scanDate": row["scanDate"], "amount": 0}]
    assert reader.request.call_args.kwargs["json"] == {
        "currentPage": 1, "pageSize": 20, "forecastSiteIds": ["8"], "companyId": 6, "isSubCode": False,
        "scanDateStart": DAY + " 00:00:00", "scanDateEnd": DAY + " 23:59:59",
        "startForecastTime": DAY + " 00:00:00", "endForecastTime": DAY + " 23:59:59",
    }
    for invalid in ({"siteId": 1}, {"forecastSiteId": "7"}, {"scanDate": DAY}, {"scanDate": "2026-12-31 00:00:00"}):
        reader.request.return_value["pageList"]["list"] = [{**row, **invalid}]
        with pytest.raises(DirectBusinessError):
            reader.read(spec, Q)
    with pytest.raises(ValueError):
        spec.prepare({**Q, "date_from": "2026-12-29"})


def _quality_fixture():
    rows = [[k, "0", "0", "---", "---", "0", "---", "---", "0", "---"] for k in sorted(embedded._TYPES)]
    body = {"code": "200", "voList": [{"errorTypeId": i} for i in range(len(rows))]}
    return body, [["", *embedded._LAYOUT, "实时差错", *embedded._TITLES], rows]


def test_quality_reads_displayed_classifications_and_never_converts_a_placeholder_to_zero():
    data = embedded._quality({"page": 1}, *_quality_fixture())
    assert data["total"] == len(embedded._TYPES)
    assert data["rows"][0]["c3"] == "---" and data["rows"][0]["c2"] == "0"


@pytest.mark.parametrize("change", ["rejected", "missing", "column", "kind", "duplicate", "cell", "empty", "item"])
def test_cannot_confuse_broken_or_ambiguous_view_with_no_data(change):
    body, view = _quality_fixture()
    titles, rows = view
    if change == "rejected":
        body["code"] = "403"
    if change == "missing":
        body.pop("voList")
    if change == "column":
        titles[2], titles[3] = titles[3], titles[2]
    if change == "kind":
        rows[0][0] = "未核实"
    if change == "duplicate":
        rows[0] = rows[1]
    if change == "cell":
        rows[0][3] = "not-a-count"
    if change == "empty":
        rows.clear()
    if change == "item":
        body["voList"][0] = {}
    with pytest.raises(DirectBusinessError):
        embedded._quality({"page": 1}, body, view)


def _gate(spec, query=Q):
    page, reader = SimpleNamespace(), SimpleNamespace(budget=Budget(3))
    page.main_frame = SimpleNamespace(page=page, parent_frame=None)
    gate = embedded._Gate(page, reader, spec, query)
    child = SimpleNamespace(page=page, parent_frame=page.main_frame)

    def request(path, *, origin=BEST_ORIGIN, frame=None, kind="xhr", payload=None, method="GET"):
        return SimpleNamespace(url=origin + path, frame=frame or page.main_frame, method=method,
                               resource_type=kind, post_data_json=payload, redirected_from=None)

    return gate, request, child


def test_embedded_browser_only_admits_original_sign_in_and_one_read_for_this_menu():
    spec = embedded.BOARDS[0]
    gate, request, child = _gate(spec)
    parent = request(spec.path, kind="document")
    assert gate.allow(parent) == "document"
    session = request(embedded._SESSION, method="POST", payload={"systemType": spec.system})
    query = request(embedded._QUALITY, origin="https://" + spec.host, frame=child, payload={}, method="POST")
    assert not gate.allow(query)
    for wrong in ("CRM", "OTHER"):
        launch = request(embedded._SESSION, method="POST", payload={"systemType": wrong})
        assert not gate.allow(launch)
    assert gate.allow(session) == "session" and not gate.allow(session)
    assert gate.allow(query) == "query"
    assert not gate.allow(request("/anything", kind="document"))
    for method, path in (("POST", "/ltlv5-war/web/site/changeSite"),
                         ("GET", "/ltlv5-war/web/user/refreshGrayEnv"),
                         ("POST", "/ltlv5-war/web/notice/markRead"),
                         ("POST", "/hong-qiao/appeal/duty/submit"),
                         ("POST", "/api/v1/issue/query")):
        for origin, frame in ((BEST_ORIGIN, None), ("https://" + spec.host, child)):
            assert not gate.allow(request(path, method=method, origin=origin, frame=frame))
    for origin in ("http://" + spec.host, "https://" + spec.host + ".invalid", "https://v5.800best.com"):
        assert not gate.allow(request(embedded._QUALITY, origin=origin, frame=child, payload={}, method="POST"))
    query.post_data_json = {"site": 1}
    assert not gate.allow(query)
    parent.redirected_from = object()
    assert not gate.allow(parent)


def test_binding_drift_and_unregistered_menu_are_rejected_without_launch():
    spec = embedded.BOARDS[0]
    reader = _reader(spec, {})
    reader.notice_user = Mock()
    for altered in (replace(spec, path="/anything"), replace(spec, system="anything")):
        with pytest.raises(DirectBusinessError):
            embedded.read_board(reader, altered, Q)
    reader.entries.append(reader.entries[0])
    with pytest.raises(DirectBusinessError):
        embedded.read_board(reader, spec, Q)
    reader.notice_user.assert_not_called()


def test_only_original_site_role_and_fresh_crm_form_can_request_a_different_date():
    today = embedded.datetime.now(embedded.ZONE).date().isoformat()
    form = embedded._site_form(81, today)
    request = embedded._complaint_request(form, {**Q, "page": 4})
    assert request["loginUserId"] == 81 and request["issueGroupType"] == "SITE"
    assert request["pageNumber"] == 4 and request["createBeginTimeStr"] == DAY
    assert request["createEndTime"] - request["createBeginTime"] == 86399999
    for mismatch in ({"loginUserId": None}, {"name": "HQ"}, {"pageNumber": True},
                     {"issueGroupTypeList": [1]}, {"unexpected": ""}, {"telephone": "not-empty"},
                     {"createEndTime": 0}, {"loginUserId": "81"}, {"issueGroupType": "ALL"}):
        with pytest.raises(DirectBusinessError):
            embedded._complaint_request({**form, **mismatch}, Q)


def test_complaints_require_original_paging_status_and_visible_titles():
    block = {"list": [{}], "fullListSize": 1, "pageNumber": 1, "objectsPerPage": 10, "pages": 1}
    doc = dict(result=True, error=None, data=block)
    header = [title for _, title in embedded._CRM_FIELDS.values()]
    row = ["TST0001", "网点", "类型甲", "类型乙", "", "", "", "已处理", "完成", "", "0", "已关闭"]
    assert embedded._complaint_block(doc, Q) == (1, 1)
    assert embedded._complaints(Q, 1, 1, [header, [row]])["rows"][0]["call_count"] == "0"
    for bad in ({**doc, "result": False}, {**doc, "error": "original error"},
                {**doc, "data": {**block, "list": []}}, {**doc, "data": {**block, "pageNumber": 3}},
                {**doc, "data": {**block, "objectsPerPage": 100}}, {**doc, "data": {**block, "pages": 2}}):
        with pytest.raises(DirectBusinessError):
            embedded._complaint_block(bad, Q)
    for view in ([list(reversed(header)), [row]], [header, [row, row]], [header, []],
                 [header, [row[:-1]]], [header, [[""] + row[1:]]]):
        with pytest.raises(DirectBusinessError):
            embedded._complaints(Q, 1, 1, view)


def test_websocket_route_never_connects_or_closes_from_inside_dispatcher():
    sock = Mock()
    assert report_browser._local_socket(sock) is None
    assert not sock.method_calls


def test_expired_browser_wait_cannot_exceed_report_budget():
    with pytest.raises(DirectBusinessError) as error:
        report_browser.timeout_ms(Budget(0))
    assert error.value.code == "REPORT_TIMEOUT"


def test_duplicate_dispatch_projection_keeps_every_verified_row_without_internal_identifiers():
    from agent.tms_runtime import reports_ronghui as rh

    reader = SimpleNamespace(site="7", info={"loginSiteName": "本站"})
    sample = dict(SCAN_SITE="本站", SCAN_SITE_CODE="7", SCAN_DATE=DAY + " 11:20:23", PIECE_NUMBER=5)
    rows = [{**sample, "ROW_ID": i} for i in range(1, 51)]
    cols = (("PIECE_NUMBER", "件数"),)
    pages = [rh._dispatch_list(reader, {**Q, "page": n}, cols, rows, 50) for n in (1, 2, 3)]
    assert len({page["snapshot"] for page in pages}) == 1
    assert [r for p in pages for r in p["rows"]] == [
        {"result_row": i, "PIECE_NUMBER": 5} for i in range(1, 51)
    ]
    for change in ({"ROW_ID": 2}, {"ROW_ID": ""}, {"SCAN_SITE": "其他站"}, {"SCAN_SITE_CODE": "6"},
                   {"SCAN_DATE": "2026-12-29 11:00:00"}):
        invalid = [{**rows[0], **change}, *rows[1:]]
        with pytest.raises(DirectBusinessError):
            rh._dispatch_list(reader, Q, cols, invalid, 50)
    with pytest.raises(DirectBusinessError):
        rh._dispatch_list(reader, Q, cols, rows, 51)
