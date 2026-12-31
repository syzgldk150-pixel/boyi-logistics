"""BEST map read isolation. All locations, site IDs and rows here are fictional."""
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from agent.tms_runtime import best_embedded as embedded, best_map_history as history
from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.report_table import Budget
from shared.platform_reports import ZONE

SITE = ("23", "合成本站", "A007")
STAMP = "1800000000000"
TODAY = date(2026, 12, 31)
DAY = "2026-12-30"
TIME = DAY + " 10:12:50"
QUERY = {"date_from": DAY, "date_to": DAY, "page": 1}
ROW = {"siteId": 23, "siteName": SITE[1], "siteCode": SITE[2], "opType": 1, "createdTime": TIME,
       "operator": "不返回", "changeReason": "不返回"}
MAP = "https://" + history.HOST
ISSUE = embedded.BEST_ORIGIN + history.ISSUE + "?siteCode=A007&_=" + STAMP
FRAME = MAP + history.FRAME + "?token=fixture"
OPTIONS = MAP + history.SITES + "?name=&pageSize=100&_=" + STAMP
DATA = MAP + history.HISTORY + "?" + urlencode({
    "pageNumber": "1", "pageSize": "10", "createdStartTime": "2026-11-30 00:00:00",
    "createdEndTime": "2026-12-31 23:59:59", "_": STAMP,
})


def _request(frame, url, kind="xhr", **changes):
    return SimpleNamespace(**{"frame": frame, "url": url, "resource_type": kind, "method": "GET",
                              "post_data": None, "redirected_from": None, **changes})


def _response(body):
    return Mock(status=200, headers={"content-type": "text/html"}, json=lambda: body)


def _dispatch(gate, req, body):
    route = Mock(request=req)
    route.fetch.return_value = _response(body)
    gate.handle(route)
    route.fulfill.assert_called_once()
    assert route.fetch.call_args.kwargs["max_redirects"] == route.fetch.call_args.kwargs["max_retries"] == 0
    route.fetch.return_value.dispose.assert_called_once()
    return route


def _gate(monkeypatch):
    page = Mock()
    parent, child = Mock(page=page), Mock(page=page)
    page.main_frame, child.parent_frame = parent, parent
    monkeypatch.setattr(history, "current_site", lambda r: SITE)
    g = embedded._Gate(page, SimpleNamespace(budget=Budget(4)), embedded._HISTORY, QUERY)
    g.history.today = TODAY
    return g, parent, child


def test_page_authentication_is_once_only_and_never_sends_the_wide_original_dates(monkeypatch):
    gate, parent, child = _gate(monkeypatch)
    assert not gate.allow(_request(parent, ISSUE))
    page = _request(parent, embedded.BEST_ORIGIN + history.PATH, "document")
    _dispatch(gate, page, None)
    assert gate.opened and not gate.allow(page)
    for u in (ISSUE.replace("A007", "A008"), ISSUE + "&siteCode=A007", ISSUE.replace("https:", "http:"),
              ISSUE + "&action=change", ISSUE + "#fragment"):
        assert not gate.allow(_request(parent, u))
    with pytest.raises(DirectBusinessError):
        gate.allow(_request(parent, ISSUE.replace(STAMP, "1")))
    assert not gate.allow(_request(child, FRAME, "document"))
    _dispatch(gate, _request(parent, ISSUE), {"code": "200", "vo": "fixture"})
    assert not gate.allow(_request(parent, ISSUE))
    for bad in (FRAME + "&token=extra", FRAME.replace("fixture", "other"), FRAME.replace("His", ""),
                FRAME + "#login", FRAME.replace(history.HOST, "outside.invalid")):
        assert not gate.allow(_request(child, bad, "document"))
    frame = _dispatch(gate, _request(child, FRAME, "document"), None)
    assert frame.fulfill.call_args.kwargs["headers"]["referrer-policy"] == "no-referrer"
    assert gate.history.pending is None and not gate.allow(_request(child, FRAME, "document"))
    _dispatch(gate, _request(child, OPTIONS), {"code": 200, "voList": []})
    assert gate.history.ready and not gate.allow(_request(child, OPTIONS))
    assert gate.allow(_request(child, MAP + "/js/common.abc.js", "script")) == "asset"
    for req in (_request(child, DATA.replace("pageSize=10", "pageSize=50")), _request(child, DATA + "&siteId=9"),
                _request(child, DATA.replace("2026-11-30", "2026-11-29")), _request(child, DATA, method="POST"),
                _request(child, DATA, redirected_from=object()), _request(child, DATA, post_data="other"),
                _request(child, MAP + "/js/app.js?x=1", "script"), _request(child, MAP + "/js/../x.js", "script"),
                _request(child, MAP + "/web/open/dispatcherAreaMap", "document"),
                _request(child, MAP + "/kymap-service/ajax/v5/dispatcherAreaMapHis/save", method="POST"),
                _request(child, "https://outside.invalid/sdk.js", "script"), _request(parent, DATA),
                _request(Mock(page=gate.page, parent_frame=child), DATA)):
        route = Mock(request=req)
        gate.handle(route)
        route.fetch.assert_not_called()
        route.abort.assert_called_once()
    request = _request(child, DATA)
    sent = _dispatch(gate, request, {"code": 200, "udf1": 0})
    assert not gate.allow(request) and len(gate.results) == 1 and not gate.failure
    actual = urlsplit(sent.fetch.call_args.kwargs["url"])
    assert actual.netloc == history.HOST and actual.path == history.HISTORY
    assert parse_qs(actual.query) == {"pageNumber": ["1"], "pageSize": ["10"], "_": [STAMP],
                                      "createdStartTime": [DAY + " 00:00:00"], "createdEndTime": [DAY + " 23:59:59"]}


def test_calendar_month_default_is_checked_across_short_months_and_years():
    for when, start in (("2026-03-31", "2026-02-28"), ("2024-03-30", "2024-02-29"),
                        ("2026-01-01", "2025-12-01"), ("2026-12-31", "2026-11-30")):
        values = history._defaults(date.fromisoformat(when))
        assert values["createdStartTime"] == [start + " 00:00:00"]
        assert values["createdEndTime"] == [when + " 23:59:59"]


def _loaded(monkeypatch):
    gate, _, frame = _gate(monkeypatch)
    state = gate.history
    state.frame = frame
    state.requested = state.issued = state.ready = True
    return state


@pytest.mark.parametrize("bad", [
    {}, {"code": 403, "udf1": 0}, {"code": 200}, {"code": 200, "udf1": False}, {"code": 200, "udf1": -1},
    {"code": 200, "udf1": 1}, {"code": 200, "udf1": 0, "voList": [ROW]},
    {"code": 200, "udf1": 0, "voList": None}, {"code": 200, "udf1": 0, "error": "没有权限"},
    {"code": 200, "udf1": 11, "voList": [ROW]},
])
def test_incomplete_responses_do_not_establish_empty_pages(monkeypatch, bad):
    state = _loaded(monkeypatch)
    with pytest.raises(DirectBusinessError):
        state.render(state.frame, bad, QUERY, Budget(3))


def test_current_site_and_matching_visible_fields_only(monkeypatch):
    state = _loaded(monkeypatch)
    page = dict(QUERY, page=2)
    data = {"code": 200, "udf1": 11, "voList": [ROW]}
    shown = [SITE[1], "修改", TIME]
    state.frame.wait_for_function.return_value.json_value.return_value = [shown]
    result = state.render(state.frame, data, page, Budget(3))
    assert (result["total"], result["page"], result["has_more"]) == (11, 2, False)
    assert result["rows"] == [{"siteName": SITE[1], "opType": "修改", "createdTime": TIME}]
    assert "不返回" not in str(result)
    stamp = int(datetime.fromisoformat(TIME).replace(tzinfo=ZONE).timestamp() * 1000)
    assert state.checked(QUERY, [dict(ROW, createdTime=stamp)], 1, [shown])["rows"] == result["rows"]
    for change in ({"siteId": 999}, {"siteName": "其他网点"}, {"siteCode": "A008"}, {"opType": None},
                   {"createdTime": "2026-12-29 23:59:59"}):
        with pytest.raises(DirectBusinessError):
            state.checked(QUERY, [dict(ROW, **change)], 1, [shown])
    for bad in ([], [[SITE[1], "其他", TIME]], [["其他网点", "修改", TIME]], [[SITE[1], "修改", "未核验"]]):
        with pytest.raises(DirectBusinessError):
            state.checked(QUERY, [ROW], 1, bad)
    with pytest.raises(DirectBusinessError):
        state.render(state.frame, {"code": 200, "udf1": 0}, page, Budget(3))


def test_history_table_requires_matching_headers_and_explicit_empty_indicator(monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("Chromium required")
        with playwright.chromium.launch() as browser:
            page = browser.new_page()
            headers = "".join(f"<th>{h}</th>" for h in history._HEADERS)
            layout = ('<div class="ant-table-wrapper"><table><thead><tr>' + headers + '</tr></thead><tbody>{}'
                      '</tbody></table>{}</div>')
            empty = '<div class="ant-table-placeholder">No Data</div>'
            state = _loaded(monkeypatch)
            state.frame = page.main_frame
            page.set_content(layout.format("", empty))
            result = state.render(page.main_frame, {"code": 200, "udf1": 0}, QUERY, Budget(2))
            assert result["status"] == "no_data" and not result["rows"]
            row = '<tr class="ant-table-row">' + "".join(
                f"<td>{s}</td>" for s in [SITE[1], "其他", "不返回", "修改", "不返回", "", "", "", TIME]) + "</tr>"
            page.set_content(layout.format(row, ""))
            result = state.render(page.main_frame, {"code": 200, "udf1": 1, "voList": [ROW]}, QUERY, Budget(2))
            assert result["rows"][0]["opType"] == "修改" and "不返回" not in str(result)
            for markup in (layout.format("", ""), layout.format(row, empty), layout.format("", empty + "查询失败"),
                           layout.format("", empty).replace("修改时间", "未知时间")):
                page.set_content(markup)
                assert not page.evaluate(history._VIEW, [history._HEADERS, 0])
