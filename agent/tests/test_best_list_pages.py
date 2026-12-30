"""New BEST lists are isolated by menu, original filter, scope, table and visible columns."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent.tms_runtime import best_embedded as embedded, best_list_pages as lists
from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.report_table import Budget
from shared.platform_reports import ZONE

SITE = (9, "合成网点", "21")
DAY = "2026-12-30"
QUERY = {"date_from": DAY, "date_to": DAY, "page": 1}
SPECS = tuple(lists.LISTINGS.values())


def _original(spec):
    today = datetime.now(ZONE).date()
    begin = today.replace(day=1) if spec == lists.DECLARE else today - timedelta(days=6 if spec == lists.APPEAL else 7)
    return lists._form(spec, SITE, begin.isoformat(), today.isoformat(), 1)


@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.path)
def test_bound_filters_require_the_fresh_pages_defaults(spec):
    original = _original(spec)
    result = lists.payload(spec, SITE, original, {**QUERY, "page": 2})
    assert result == lists._form(spec, SITE, DAY, DAY, 2)
    assert result["pageNumber" if spec.system == 'CRM' else "currentPage"] == 2
    for invalid in (None, {}, {**original, "confirm": True}, {**original, "currentPage": True}):
        with pytest.raises(DirectBusinessError):
            lists.payload(spec, SITE, invalid, QUERY)
    if spec in (lists.DISPATCH, lists.REQUEST):
        with pytest.raises(DirectBusinessError):
            lists.payload(spec, SITE, {**original, "siteId": 8}, QUERY)
    if spec == lists.REQUEST:
        assert result["dispatchingDateBegin"] == "2026-12-29T16:00:00.000Z"
        assert result["dispatchingDateEnd"] == "2026-12-30T15:59:59.999Z"


def test_fine_warning_list_accepts_only_its_unfiltered_date_form():
    original = _original(lists.FINE)
    assert lists.payload(lists.FINE, SITE, original, QUERY) == {
        "expressCode": "", "issueCode": "", "tag": "", "pageType": "ACCEPT",
        "pageNumber": 1, "objectsPerPage": 10, "assessmentDateStart": 1798560000000,
        "assessmentDateEnd": 1798646399999, "createTimeStart": None, "createTimeEnd": None,
    }
    for change in ({"issueCode": "synthetic"}, {"optype": "ACCEPT"}, {"status": 1}, {"pageType": "FEEDBACK"},
                   {"expressCode": "123456"}, {"objectsPerPage": 100}, {"pageNumber": True}):
        with pytest.raises(DirectBusinessError):
            lists.payload(lists.FINE, SITE, {**original, **change}, QUERY)


def _data(spec, records, *, page=1):
    return {"code": "200", "pageList": {
        "currentPage": page, "pageSize": spec.size, "list": records, "count": len(records),
    }}


def _row(**updates):
    return {**{"siteId": 9, "currentSite": True, "code": "DEMO-123", "dispatchingDate": DAY}, **updates}


@pytest.mark.parametrize("spec", [lists.DISPATCH, lists.REQUEST])
def test_transport_task_must_belong_to_the_verified_site(spec):
    own, parent = _row(), _row(siteId=21)
    assert lists._page(_data(spec, [own]), spec, QUERY, SITE)[1] == [own]
    faults = [_row(currentSite=False), _row(siteId=21, currentSite=False), _row(siteId=21, currentSite=None),
              _row(siteId=88), _row(dispatchingDate="2026-12-29"), _row(dispatchingDate=DAY + " 66:27:01")]
    if spec == lists.DISPATCH:
        assert lists._page(_data(spec, [parent]), spec, QUERY, SITE)[1] == [parent]
    else:
        faults.append(parent)
    for entry in faults:
        with pytest.raises(DirectBusinessError):
            lists._page(_data(spec, [entry]), spec, QUERY, SITE)
    assert lists._in_range("2026-12-29T16:00:00.000Z", QUERY)
    assert not lists._in_range("2026-12-30T16:00:00.000Z", QUERY)


@pytest.mark.parametrize("spec", [lists.DISPATCH, lists.REQUEST, lists.DECLARE, lists.APPEAL])
def test_counts_page_metadata_and_response_status_are_required(spec):
    valid = _data(spec, [])
    assert lists._page(valid, spec, QUERY, SITE)[0] == 0
    for invalid in ({"count": -1}, {"list": None}, {"count": 1}, {"pageSize": False}, {"currentPage": 2}):
        with pytest.raises(DirectBusinessError):
            lists._page({**valid, "pageList": {**valid["pageList"], **invalid}}, spec, QUERY, SITE)
    with pytest.raises(DirectBusinessError):
        lists._page({**valid, "code": "401"}, spec, QUERY, SITE)
    zero = _data(spec, [])
    zero["pageList"].update(pageSize=0, currentPage=0)
    if spec in (lists.DISPATCH, lists.REQUEST):
        assert lists._page(zero, spec, QUERY, SITE)[0] == 0
    else:
        with pytest.raises(DirectBusinessError):
            lists._page(zero, spec, QUERY, SITE)


@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.path)
def test_visible_fields_must_align_and_cannot_include_driver_or_complaint_details(spec):
    labels = [col[2] for col in spec.columns]
    data = {"bill": "82900000001", "job": "DEMO-123", "issue": "ISSUE-123", spec.date_column: DAY}
    row = [data.get(key, "") for _, key, _ in spec.columns]
    payload = [_row(driverName="excluded", licensePlate="excluded", description="excluded")]
    result = lists._visible(spec, QUERY, 1, 1, [labels, [row]], payload)
    assert result["status"] == "read" and "excluded" not in str(result)
    assert all("操作" != v["title"] and "凭证" not in v["title"] and "车牌" not in v["title"]
               for v in result["columns"])
    assert lists._visible(spec, QUERY, 0, 0, [labels, []], [])["status"] == "no_data"
    for view in ((labels[:-1], [row]), (labels, []), (labels, [row[1:]]), (labels, [[""] * len(row)])):
        with pytest.raises(DirectBusinessError):
            lists._visible(spec, QUERY, 1, 1, view, payload)
    if spec in (lists.DISPATCH, lists.REQUEST):
        with pytest.raises(DirectBusinessError):
            lists._visible(spec, QUERY, 1, 1, [labels, [row]], [_row(code="OTHER")])


@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.path)
def test_gate_rejects_other_lists_and_all_action_routes(spec, monkeypatch):
    monkeypatch.setattr(lists, "site_context", lambda _: SITE)
    page = SimpleNamespace()
    page.main_frame = SimpleNamespace(page=page, parent_frame=None)
    nested = SimpleNamespace(page=page, parent_frame=page.main_frame)
    board, = [b for b in embedded.BOARDS if b.name == spec.name]
    gate = embedded._Gate(page, SimpleNamespace(budget=Budget(5)), board, QUERY)

    def request(path):
        return SimpleNamespace(frame=page.main_frame if spec.system == "V5" else nested,
                               url="https://" + board.host + path, method="POST",
                               resource_type="fetch" if spec.system == "CRM" else "xhr",
                               post_data_json={}, redirected_from=None)
    assert not gate.allow(request(spec.route))
    gate.opened = True
    if spec.system == "CRM":
        assert not gate.allow(request(spec.route))
        gate.signed_in = True
    assert gate.allow(request(spec.route)) == "query"
    for path in (spec.route + "?other=1", "/api/v1/issue/site/accept", "/api/v1/fine/accept", "/submit",
                 "/hong-qiao/appeal/duty/summary", "/api/v1/issue/query",
                 *(s.route for s in SPECS if s != spec)):
        route = Mock(request=request(path))
        gate.handle(route)
        route.abort.assert_called_once()
        route.fetch.assert_not_called()
    # Even the allowlisted path cannot run with an unrecognized request form.
    malformed = Mock(request=request(spec.route))
    gate.handle(malformed)
    malformed.fetch.assert_not_called()
    malformed.abort.assert_called_once()
