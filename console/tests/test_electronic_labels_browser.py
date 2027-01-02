"""Offline label workstation checks. The browser never opens a carrier or a printer."""
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from console.navigation import CONSOLE_NAVIGATION, NAVIGATION_GROUPS
from console.tests.test_manual_saved_print_flow import CONSOLE_DIR, ORIGIN, app as app, browser as browser


def _row(number="BY00041", **changes):
    return {
        "id": 41, "source": "manual", "waybill_no": number, "platform": "yunda", "platform_name": "韵达",
        "platform_no": "TEST-YD-41", "open_date": "2027-01-02", "destination_site": "合成测试站",
        "quantity": "100", "receipt_required": True, "label_types": ["main", "child", "receipt"], **changes,
    }


def _serve(page, app, *, can_print=True):
    html = app.template_env.get_template("electronic_labels.html").render(
        app_title="离线合成测试", can_print=can_print, console_navigation=CONSOLE_NAVIGATION,
        navigation_groups=NAVIGATION_GROUPS,
    )
    state = SimpleNamespace(response={"ok": True, "waybill": _row()}, status=200, requests=[], errors=[], writes=[])
    page.on("pageerror", lambda error: state.errors.append(str(error)))

    def route_request(route):
        req = route.request
        parsed = urlparse(req.url)
        if req.method != "GET":
            state.writes.append(parsed.path)
            return route.abort()
        if parsed.netloc != "console.test":
            return route.abort()
        if parsed.path == "/electronic-labels":
            return route.fulfill(content_type="text/html", body=html)
        if parsed.path.startswith("/static/"):
            path = CONSOLE_DIR / parsed.path.lstrip("/")
            return route.fulfill(path=path) if path.is_file() else route.fulfill(status=404, body="")
        if parsed.path == "/electronic-labels/lookup":
            state.requests.append(parse_qs(parsed.query))
            return route.fulfill(status=state.status, json=state.response)
        return route.fulfill(status=404, body="")

    page.set_default_timeout(5000)
    page.route("**/*", route_request)
    page.goto(ORIGIN + "/electronic-labels")
    if can_print:
        page.evaluate("""() => {
          window.jobs = [];
          window.BoyiPlatformLabel.openForWaybill = async (target, status) => {
            jobs.push(target);
            window.lastStatus = status;
            status('已打开原站预览');
          };
          window.BoyiPlatformLabel.openOriginal = async (target, status) => {
            jobs.push(target);
            status('原站已打开');
          };
        }""")
    return state


@pytest.fixture
def desk(app, browser):
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        state = _serve(page, app)
        yield page, state
        assert not state.errors and not state.writes


def _lookup(page, number="BY00041"):
    field = page.locator("[data-label-number]")
    field.fill(number)
    field.press("Enter")
    page.wait_for_function("!document.querySelector('[data-label-query]').disabled")


def test_manual_number_selects_actual_platform_labels_only_on_user_click(desk):
    page, state = desk
    assert not state.requests
    assert page.get_by_text("下载原页助手").get_attribute("href") == "/ocr/browser-extension.zip"
    assert not page.locator("[data-label-result]").is_visible()
    _lookup(page, "  BY00041 ")
    assert state.requests == [{"number": ["BY00041"]}]
    assert page.locator("[data-label-platform-no]").inner_text() == "TEST-YD-41"
    assert page.locator("[data-label-quantity]").inner_text() == "100"
    assert page.locator("[data-label-destination]").inner_text() == "合成测试站"
    assert page.evaluate("jobs.length") == 0
    target = {"source": "manual", "id": 41, "platform": "yunda", "number": "TEST-YD-41", "queryNumber": "BY00041"}
    for index, kind in enumerate(("main", "child", "receipt")):
        page.locator(f"[data-label-kind={kind}]").press("Enter")
        assert page.evaluate("jobs.length") == index + 1
        assert page.evaluate("jobs.at(-1)") == (target if kind == "main" else {**target, "kind": kind})
    page.locator("[data-label-next]").click()
    assert page.locator("[data-label-number]").evaluate("e => document.activeElement === e && !e.value")
    assert not page.locator("[data-label-result]").is_visible()
    page.evaluate("lastStatus('旧票已打印')")
    assert "旧票" not in page.locator("[data-label-status]").inner_text()


def test_invalid_empty_error_and_mismatched_results_never_print(desk):
    page, state = desk
    for number in ("  ", "BAD!123", "X" * 41, "BY00041 BY00042"):
        _lookup(page, number)
        assert "完整单号" in page.locator("[data-label-status]").inner_text()
    assert not state.requests
    _lookup(page)
    for status, response, hint in (
        (200, {"ok": True, "waybill": None}, "无数据"),
        (409, {"ok": False, "message": "匹配到多张运单"}, "匹配到多张运单"),
        (403, {"ok": False}, "没有查询权限"),
        (200, {"ok": True, "waybill": _row("ANOTHER")}, "不完整"),
        (200, {"ok": True, "waybill": _row(source="ronghui")}, "不完整"),
        (200, {"ok": True, "waybill": _row(platform_name="融辉")}, "不完整"),
        (200, {"ok": True, "waybill": _row(receipt_required=False)}, "不完整"),
        (200, {"ok": True, "waybill": _row(label_types=[])}, "暂无可用"),
    ):
        state.status, state.response = status, response
        _lookup(page)
        assert hint in page.locator("[data-label-status]").inner_text()
        assert not page.locator("[data-label-kind]:visible").count()
    state.response = {"ok": True, "waybill": _row(
        "TEST-RH-42", source="ronghui", platform="ronghui", platform_name="融辉", platform_no="TEST-RH-42",
        quantity=0, destination_site="<b>测试站</b>", receipt_required=None, label_types=["main"],
    )}
    _lookup(page, "TEST-RH-42")
    assert page.locator("[data-label-quantity]").inner_text() == "0"
    assert page.locator("[data-label-receipt]").inner_text() == "待核实"
    assert page.locator("[data-label-destination]").inner_text() == "<b>测试站</b>"
    assert page.locator("[data-label-kind]:visible").all_inner_texts() == ["打印主面单"]
    assert not page.evaluate("jobs.length")


def test_switching_numbers_rejects_late_queries_and_locks_preview(desk):
    page, state = desk
    page.evaluate("""() => {
      window.first = new Promise(resolve => { window.release = resolve; });
      window.BoyiPlatformLabel.openForWaybill = async (target, status) => {
        jobs.push(target);
        await first;
        throw new Error('原站标签读取失败');
      };
    }""")
    delayed = []
    page.route("**/electronic-labels/lookup?number=LATE", lambda route: delayed.append(route))
    page.locator("[data-label-number]").fill("LATE")
    page.locator("[data-label-number]").press("Enter")
    page.locator("[data-label-loading]").wait_for(state="visible")
    _lookup(page)
    assert page.locator("[data-label-platform-no]").inner_text() == "TEST-YD-41"
    delayed[0].fulfill(json={"ok": True, "waybill": _row("LATE", platform_no="OTHER")})
    preview = page.locator("[data-label-kind=main]")
    preview.click()
    assert preview.is_disabled() and page.locator("[data-label-next]").is_disabled()
    assert not page.locator("[data-label-number]").is_editable()
    page.evaluate("release()")
    page.get_by_text("原站标签读取失败").wait_for()
    assert not preview.is_disabled() and page.locator("[data-label-number]").is_editable()
    assert page.evaluate("jobs.length") == 1
    assert state.requests == [{"number": ["BY00041"]}]
    page.locator("[data-label-number]").fill("NEW-TICKET")
    assert not preview.is_visible()


def test_read_only_permission_does_not_load_label_controls(app, browser):
    with browser.new_context() as context:
        page = context.new_page()
        state = _serve(page, app, can_print=False)
        _lookup(page)
        assert page.locator("[data-label-platform-no]").inner_text() == "TEST-YD-41"
        assert "仅可查询" in page.locator(".label-readonly").inner_text()
        assert not page.locator("[data-label-kind]").count()
        assert not page.get_by_text("下载原页助手").count()
        assert page.evaluate("typeof window.BoyiPlatformLabel") == "undefined"
        state.response = {"ok": True, "waybill": None, "original": {
            "query_number": "SHIP-1", "number": "SHIP-1", "platforms": ["ronghui", "yunda", "best"]}}
        _lookup(page, "SHIP-1")
        assert not page.locator("[data-label-open]").count()
        assert not state.errors and not state.writes


def test_scan_and_actions_fit_at_mobile_and_zoom_sizes(desk):
    page, state = desk
    number = "Y" * 40
    state.response = {"ok": True, "waybill": _row(number, source="yunda", platform_no=number)}
    page.locator("[data-label-number]").fill(number)
    page.locator("[data-label-query]").click()
    page.locator("[data-label-result]").wait_for()
    for width, height in [(1440, 900), (720, 450), (667, 375), (390, 844), (320, 640)]:
        page.set_viewport_size({"width": width, "height": height})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator("[data-label-receipt]").bounding_box()["y"] < page.locator(".label-actions").bounding_box()["y"]
        for item in page.locator("[data-label-desk] :is(input, button, a):visible, [data-label-query]").all():
            box = item.bounding_box()
            assert box and box["x"] >= 0 and box["x"] + box["width"] <= width + 1
            if width <= 767:
                assert min(box["width"], box["height"]) >= 44


def test_original_site_selection_is_explicit_and_limited_to_matched_source(desk):
    page, state = desk
    page.set_viewport_size({"width": 320, "height": 640})
    original = {"query_number": "SHIP-1", "number": "SHIP-1", "platforms": ["ronghui", "yunda", "best"]}
    state.response = {"ok": True, "waybill": None, "original": original}
    _lookup(page, "SHIP-1")
    select = page.locator("[data-label-origin]")
    action = page.locator("[data-label-open]")
    assert select.input_value() == ""
    assert action.is_disabled() and not page.evaluate("jobs.length")
    assert not page.locator("[data-label-kind]:visible").count()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for item in [select, action]:
        assert item.bounding_box()["height"] >= 44
    select.select_option("yunda")
    assert not page.evaluate("jobs.length")
    action.click()
    assert page.evaluate("jobs") == [{
        "platform": "yunda", "number": "SHIP-1", "kind": "child", "queryNumber": "SHIP-1",
        "originalOnly": True, "chooseSite": True}]
    state.response["original"] = {"query_number": "BY00041", "number": "TEST-BEST-41", "platforms": ["best"],
                                  "manual_id": 41}
    _lookup(page)
    assert select.is_disabled() and select.input_value() == "best"
    assert page.locator("[data-label-original-number]").inner_text() == "TEST-BEST-41"
    assert select.locator("option").count() == 1
    action.click()
    assert page.evaluate("jobs.at(-1)") == {
        "platform": "best", "number": "TEST-BEST-41", "kind": "main", "queryNumber": "BY00041",
        "originalOnly": True, "chooseSite": False, "id": 41, "source": "manual"}
    state.response["original"] = {**original, "query_number": "BY00041"}
    _lookup(page)
    assert not action.is_visible()
    assert "未核实" in page.locator("[data-label-status]").inner_text()
    state.response["original"] = {"query_number": "OTHER", "number": "TEST-42", "platforms": ["ronghui"]}
    _lookup(page)
    assert not action.is_visible()
    assert page.evaluate("jobs.length") == 2
