"""Same-origin signed reads and the real Console template, with synthetic records."""
import csv
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from console import app_support
from console.routes import harness
from console.services.platform_reports import render_platform_reports
from console.tests import test_handbook_console as fixtures
from console.tests.test_harness import _Handler, _HarnessApp
from shared.identity_routes import console_permission
from shared.platform_reports import ACCOUNTS, BEST_ROUTE_MENU, OPERATION, SCOPE_NOTES

ADMIN = {"id": 17, "role": "super_admin", "control_plane_role": "super_admin", "is_legacy_basic_auth": False}
PATH = "/harness/platform-reports"
BASE = {"account_id": "best_default", "platform": "best", "action": "list"}
SPEC = {"menu": "派送/签收查询", "report": "签收查询", "date_basis": "签收日期",
        "max_days": 7, "requires_waybill": False, "waybill_filter": False}


def envelope(query, *, moved=False):
    label = dict(ACCOUNTS[query["platform"]]).get(query["account_id"], "不匹配")
    data = {**query, "account": label, "status": "read", "fetched_at": "2026-12-30 12:34:00"}
    if query["action"] == "list":
        data.update(total=1, reports=[SPEC])
    else:
        data.setdefault("date_from", "2026-12-30")
        data.setdefault("date_to", "2026-12-30")
        p = query["page"]
        data.update(**SPEC, page_size=1, total=3 if moved else 2, has_more=p == 1,
                    columns=[{"field": "code", "title": "单号"}, {"field": "qty", "title": "件数"}],
                    rows=[{"code": "=2+3" if p == 1 else "0202", "qty": p - 1}])
    return {"ok": True, "data": data}


@pytest.mark.parametrize("method", ["GET", "HEAD", "POST"])
def test_report_permissions_are_super_admin_only(method):
    assert console_permission(method, PATH) == "super_admin"
    assert console_permission("GET", "/harness") == "ai_assistant:view"


@pytest.mark.parametrize("user,origin,body,status", [
    ({**ADMIN, "role": "admin"}, "console.test", {"query": BASE}, 403),
    ({**ADMIN, "is_legacy_basic_auth": True}, "console.test", {"query": BASE}, 403),
    (ADMIN, "other.test", {"query": BASE}, 403),
    (ADMIN, "console.test", {"query": BASE, "principal": {}}, 400),
    (ADMIN, "console.test", {"query": {**BASE, "url": "/save"}}, 400),
    (ADMIN, "console.test", {"query": {**BASE, "account_id": "price_default"}}, 400),
    (ADMIN, "console.test", {"query": {**BASE, "action": "save"}}, 400),
])
def test_no_request_is_sent_for_untrusted_inputs(user, origin, body, status):
    app = _HarnessApp({})
    h = _Handler(body, user=user, origin="https://" + origin)
    assert harness.handle_post(app, h, PATH, PATH, {})
    assert app.sent[0][0] == status and not app.agent_calls


def test_console_sends_one_pinned_operation_and_rejects_wrong_account():
    for mismatched in [False, True]:
        app = _HarnessApp(envelope({**BASE, "account_id": "unexpected"} if mismatched else BASE))
        app._normalize_browser_request_uuid = lambda _: ""
        h = _Handler({"query": BASE}, user=ADMIN)
        assert harness.handle_post(app, h, PATH, PATH, {})
        call, = app.agent_calls
        assert call["endpoint"] == "/internal/v1/mcp/business/" + OPERATION
        assert call["console_principal"] == app.principal
        assert call["payload"]["params"] == BASE
        assert app.sent[0][0] == (502 if mismatched else 200)


def _render():
    app, _ = fixtures._ConsoleCase()._app(lambda *_: None)
    token = app_support._CURRENT_ADMIN_USER.set(ADMIN)
    try:
        render_platform_reports(app, _Handler({}, user=ADMIN))
    finally:
        app_support._CURRENT_ADMIN_USER.reset(token)
    return app.sent_html


@pytest.fixture(scope="module")
def browser():
    with pytest.importorskip("playwright.sync_api").sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("Chromium required")
        with pw.chromium.launch() as instance:
            yield instance


def _open(browser, *, width=1300, hold=False, moved=False, drift=False, route_menu=False):
    html = _render()
    context = browser.new_context(viewport={"width": width, "height": 820}, accept_downloads=True)
    page = context.new_page()
    page.set_default_timeout(5000)
    root = Path(__file__).resolve().parents[1]
    calls, pending, errors = [], [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))

    def serve(route):
        req = route.request
        url = urlsplit(req.url)
        if url.netloc != "console.test":
            return route.abort()
        if url.path.startswith("/static/"):
            file = root / url.path.lstrip("/")
            return route.fulfill(path=str(file)) if file.is_file() else route.fulfill(status=404, body="")
        if url.path != PATH:
            return route.fulfill(status=404, body="")
        if req.method == "GET":
            return route.fulfill(content_type="text/html", body=html)
        query = req.post_data_json["query"]
        calls.append(query)
        if hold and len(calls) == 2:
            pending.append(route)
            return None
        result = envelope(query, moved=moved and query.get("page") == 2)
        if route_menu and query["platform"] == "best":
            item = dict(SPEC, menu=BEST_ROUTE_MENU, report="路由查询", max_days=1, date_basis="查询日期对应的星期",
                        requires_destination=True, scope_note=SCOPE_NOTES[BEST_ROUTE_MENU])
            if query["action"] == "list":
                result["data"].update(total=2, reports=[SPEC, item])
            elif query["report"] == "路由查询":
                result["data"].update(**item, total=1, has_more=False, rows=[{"weekday": "星期三"}],
                                      columns=[{"field": "weekday", "title": "查询日期"}])
        if drift and query.get("page") == 1 and len(calls) >= 5:
            result["data"]["rows"][0]["qty"] = 3
        return route.fulfill(json=result)

    page.route("**/*", serve)
    page.goto("https://console.test" + PATH)
    page.select_option("[name=account]", "best_default")
    page.select_option("[name=report]", "签收查询")
    page.click("[data-pr-submit]")
    return context, page, calls, pending, errors


@pytest.mark.parametrize("width", [1380, 390, 320])
def test_report_pages_csv_zero_formula_and_scope(browser, width):
    context, page, calls, _, errors = _open(browser, width=width)
    try:
        page.wait_for_selector("[data-pr-next]:enabled")
        assert page.locator("[data-pr-table] tbody td").all_text_contents() == ["=2+3", "0"]
        assert page.evaluate("document.body.scrollWidth <= innerWidth + 1")
        if width < 768:
            # The shared date picker takes the native date fields out of the tab order.
            assert page.locator(".original-reports .bdp-trigger:visible").count() == 2
            controls = page.locator(".original-reports :is(button,input:not(.bdp-native),select):visible")
            assert controls.count() >= 10
            assert controls.evaluate_all(
                "items => items.every(el => {const r=el.getBoundingClientRect(); return r.width >= 44 && r.height >= 44})"
            )
        with page.expect_download() as download:
            page.click("[data-pr-all]")
        with download.value.path().open(encoding="utf-8-sig", newline="") as stream:
            assert list(csv.reader(stream)) == [["单号", "件数"], ["'=2+3", "0"], ["'0202", "1"]]
        assert calls[0] == BASE and [q["page"] for q in calls[1:]] == [1, 1, 2, 1]
        page.click("[data-pr-next]")
        page.wait_for_selector("[data-pr-prev]:enabled")
        assert page.locator("[data-pr-table] tbody td").all_text_contents() == ["0202", "1"]
        page.select_option("[name=account]", "yunda_default")
        page.wait_for_selector("[name=report]:enabled")
        assert page.locator("[data-pr-grid]").is_hidden() and not page.locator("tbody td").count()
        assert calls[-1]["platform"] == "yunda" and not errors
    finally:
        context.close()


def test_changing_account_discards_stale_response(browser):
    context, page, calls, pending, errors = _open(browser, hold=True)
    try:
        page.wait_for_selector("[data-pr-cancel]:visible")
        page.select_option("[name=account]", "yunda_default")
        page.wait_for_selector("[name=report]:enabled")
        assert pending and calls[-1]["account_id"] == "yunda_default"
        pending[0].fulfill(json=envelope(calls[1]))
        assert page.locator("[data-pr-grid]").is_hidden() and not errors
    finally:
        context.close()


@pytest.mark.parametrize("drift", [False, True])
def test_export_stops_if_original_total_or_first_page_changed(browser, drift):
    context, page, calls, _, errors = _open(browser, moved=not drift, drift=drift)
    downloads = []
    try:
        page.on("download", lambda artifact: downloads.append(artifact))
        page.click("[data-pr-all]")
        page.wait_for_selector("[data-pr-state][data-error]")
        assert "停止导出" in page.locator("[data-pr-state]").inner_text()
        assert not downloads and not errors
        if drift:
            assert [q["page"] for q in calls[1:]] == [1, 1, 2, 1]
    finally:
        context.close()


@pytest.mark.parametrize("width", [1380, 390])
def test_route_destination_is_required_visible_and_cleared_on_scope_change(browser, width):
    context, page, calls, _, errors = _open(browser, width=width, route_menu=True)
    try:
        page.wait_for_selector("[data-pr-next]:enabled")
        district = page.locator("[name=destination]")
        assert district.is_hidden() and district.is_disabled()
        page.select_option("[name=report]", "路由查询")
        assert district.is_visible() and district.evaluate("e => e.required")
        page.click("[data-pr-submit]")
        assert len(calls) == 2 and page.locator("[data-pr-grid]").is_hidden()
        district.fill("湖南省/长沙市/雨花区")
        page.click("[data-pr-submit]")
        page.wait_for_selector("[data-pr-grid]:visible")
        assert calls[-1]["destination"] == district.input_value() and "waybill_no" not in calls[-1]
        assert district.input_value() in page.locator("[data-pr-title]").inner_text()
        assert page.evaluate("document.body.scrollWidth <= innerWidth + 1")
        with page.expect_download() as download:
            page.click("[data-pr-download]")
        assert "湖南省_长沙市_雨花区" in download.value.suggested_filename
        district.fill("湖南省/邵阳市/大祥区")
        assert page.locator("[data-pr-download]").is_hidden() and not page.locator("tbody td").count()
        page.select_option("[name=report]", "签收查询")
        assert district.is_disabled() and district.is_hidden() and not district.input_value()
        page.click("[data-pr-submit]")
        page.wait_for_selector("[data-pr-next]:enabled")
        assert "destination" not in calls[-1] and not errors
    finally:
        context.close()
