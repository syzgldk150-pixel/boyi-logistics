"""Exercise the station printer form with Jinja templates and intercepted requests only."""

from urllib.parse import urlsplit
from uuid import UUID

import pytest

from console.navigation import CONSOLE_NAVIGATION, NAVIGATION_GROUPS
from console.tests.test_driver_delivery import _screenshot
from console.tests.test_manual_saved_print_flow import CONSOLE_DIR, ORIGIN, app as app, browser as browser


expect = pytest.importorskip("playwright.sync_api").expect
HOST = "100.64.0.1"
SHARED = r"\\示例仓库门店电脑\大标签打印机 Gprinter GP-1334D"
DEFAULT = dict(host=HOST, printer="大标签打印机", source="default", revision="a" * 32)


def _desk(context, app, dispatch, *, superuser=True):
    document = app.template_env.get_template("driver_delivery.html").render(
        app_title="博益", can_edit=True, superuser=superuser,
        console_navigation=CONSOLE_NAVIGATION, navigation_groups=NAVIGATION_GROUPS,
    )

    def serve(route):
        path = urlsplit(route.request.url).path
        if path.startswith("/static/"):
            file = CONSOLE_DIR / path[1:]
            if file.is_file():
                return route.fulfill(path=file)
        if path == "/dispatch/drivers":
            return route.fulfill(content_type="text/html", body=document)
        if path == "/dispatch/drivers/data":
            return route.fulfill(json=dict(
                rows=[], drivers=[], arrival="12-23 09:12", r13="12-23 09:30", automatic=False,
                routeSettings={"station": None, "capacity": 6},
            ))
        if path.startswith("/dispatch/drivers/"):
            assert route.request.method == "POST"
            return dispatch(route, path.split("/")[-1], route.request.post_data_json)
        return route.fulfill(status=404)

    context.route("**/*", serve)
    page = context.new_page()
    page.set_default_timeout(5000)
    page.goto(ORIGIN + "/dispatch/drivers")
    expect(page.locator("#dd-sync")).to_contain_text("到货")
    return page


def _open(page):
    page.locator("[data-dd=settings]").first.click()
    page.locator("#dd-printer-tab").click()


def test_printer_selection_and_independent_save(app, browser):
    settings = DEFAULT.copy()
    calls = []
    pending = []

    def dispatch(route, op, payload):
        calls.append((op, payload))
        if op == "printer-read":
            return route.fulfill(json=settings)
        if op == "printer-detect":
            return route.fulfill(json=dict(printers=["示例打印机", settings["printer"], SHARED]))
        uid = route.request.headers["x-browser-request-uuid"]
        assert UUID(uid).version == 4
        if op == "printer-test":
            assert payload == dict(host=HOST, printer=SHARED, requestId=uid)
            return pending.append(route)
        assert op == "printer-save"
        assert payload == dict(host=HOST, printer=SHARED, revision=settings["revision"])
        settings.update(printer=SHARED, source="saved", revision="b" * 32)
        return route.fulfill(json=settings)

    with browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce") as context:
        page = _desk(context, app, dispatch)
        opener = page.locator("[data-dd=settings]").first
        opener.focus()
        page.keyboard.press("Enter")
        page.locator("#dd-capacity").fill("27")
        assert not calls
        page.locator("#dd-printer-tab").click()
        status = page.locator("#dd-print-status")
        expect(status).to_contain_text("在线")
        assert calls == [("printer-read", {}), ("printer-detect", {"host": HOST})]
        name = page.locator("#dd-print-name")
        expect(name).to_have_value(DEFAULT["printer"])
        save = page.locator("#dd-print-save")
        test = page.locator("#dd-print-test")
        expect(save).to_be_enabled()
        expect(test).to_be_enabled()
        dialog = page.locator("#dd-dialog")
        for width, height in [(1440, 900), (390, 844), (320, 650), (667, 375), (720, 450)]:
            page.set_viewport_size(dict(width=width, height=height))
            assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
            if width < 768:
                assert dialog.evaluate("""el=>[...el.querySelectorAll('button, input, select')].every(x=>
                  x.getClientRects().length===0 || x.offsetWidth>=44 && x.offsetHeight>=44)""")
            dialog.evaluate("el=>el.scrollTop=0")
            _screenshot(page, f"printer-{width}")
            if height <= 450:
                dialog.evaluate("el=>el.scrollTop=el.scrollHeight")
                expect(test).to_be_in_viewport()
                _screenshot(page, f"printer-actions-{width}")
        page.set_viewport_size(dict(width=390, height=844))
        name.select_option(SHARED)
        with page.expect_request("**/printer-test"):
            test.evaluate("b=>{b.click(); b.click()}")
        expect(save).to_be_disabled()
        expect(test).to_be_disabled()
        expect(page.locator("#dd-print-host")).to_be_disabled()
        assert len(pending) == 1
        pending.pop().fulfill(json={"state": "unknown", "reason": "请核对出纸"})
        expect(status).to_contain_text("请核对出纸")
        _screenshot(page, "printer-unknown")
        assert [op for op, _ in calls].count("printer-test") == 1
        with page.expect_request("**/printer-test"):
            test.click()
        pending.pop().fulfill(json={"state": "queued", "reason": ""})
        expect(status).to_contain_text("测试页已发送")
        _screenshot(page, "printer-queued")
        assert calls[-1][1]["requestId"] != calls[-2][1]["requestId"]
        save.click()
        expect(status).to_contain_text("已保存")
        expect(page.locator("#dd-print-current")).to_contain_text(SHARED)
        expect(save).to_be_disabled()
        _screenshot(page, "printer-saved")
        page.locator("#dd-general-tab").click()
        expect(page.locator("#dd-capacity")).to_have_value("27")
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        expect(opener).to_be_focused()
        assert [op for op, _ in calls].count("printer-save") == 1
        assert all(op != "settings" for op, _ in calls)


def test_printer_failure_empty_stale_and_retry(app, browser):
    reads = []
    scans = []
    newer = "100.127.255.254"

    def dispatch(route, op, payload):
        if op == "printer-read":
            reads.append(route)
        elif op == "printer-detect":
            scans.append((payload["host"], route))
        else:
            assert op == "printer-save"
            return route.fulfill(status=409, json={"error": "门店设置已变化"})

    with browser.new_context(viewport={"width": 320, "height": 650}) as context:
        page = _desk(context, app, dispatch)
        with page.expect_request("**/printer-read"):
            _open(page)
        status = page.locator("#dd-print-status")
        expect(status).to_contain_text("正在读取")
        reads.pop().fulfill(status=403, json={"error": "需要超级管理员权限"})
        expect(status).to_contain_text("需要超级管理员权限")
        with page.expect_request("**/printer-read"):
            page.locator("#dd-print-reload").click()
        reads.pop().fulfill(json=dict(DEFAULT, host=""))
        host = page.locator("#dd-print-host")
        detect = page.locator("#dd-print-detect")
        save = page.locator("#dd-print-save")
        test = page.locator("#dd-print-test")
        name = page.locator("#dd-print-name")
        expect(host).to_be_enabled()
        assert not scans
        for invalid in ("127.0.0.1", "100.128.0.1", "100.64.0.1:8000", "100.63.0.1"):
            host.fill(invalid)
            detect.click()
            expect(host).to_have_attribute("aria-invalid", "true")
            expect(status).to_contain_text("Tailscale")
        assert not scans
        host.fill(HOST)
        with page.expect_request("**/printer-detect"):
            detect.click()
        expect(status).to_contain_text("正在连接")
        _screenshot(page, "printer-busy")
        host.fill(newer)
        with page.expect_request("**/printer-detect"):
            host.press("Enter")
        assert [k for k, _ in scans] == [HOST, newer]
        scans.pop()[1].fulfill(status=503, json={"error": "无法连接门店电脑"})
        expect(status).to_contain_text("无法连接门店电脑")
        with page.expect_response("**/printer-detect"):
            scans.pop()[1].fulfill(json={"printers": ["迟到结果"]})
        _screenshot(page, "printer-error")
        expect(name).to_be_disabled()
        expect(status).to_contain_text("无法连接门店电脑")
        for reply, text in [({}, "不完整"), ({"printers": []}, "未找到打印机"),
                            ({"printers": ["重复", "重复"]}, "同名")]:
            with page.expect_request("**/printer-detect"):
                detect.click()
            scans.pop()[1].fulfill(json=reply)
            expect(status).to_contain_text(text)
            expect(save).to_be_disabled()
            expect(test).to_be_disabled()
        with page.expect_request("**/printer-detect"):
            detect.click()
        scans.pop()[1].fulfill(json={"printers": ["同一队列", "同一队列", SHARED, "<b>普通打印机</b>"]})
        expect(name.locator("option[value=同一队列]")).to_be_disabled()
        expect(name).to_be_enabled()
        expect(name).to_have_value("")
        expect(name.locator("b")).to_have_count(0)
        expect(save).to_be_disabled()
        name.select_option(SHARED)
        expect(save).to_be_enabled()
        expect(test).to_be_enabled()
        save.click()
        expect(status).to_contain_text("门店设置已变化")
        with page.expect_request("**/printer-read"):
            page.locator("#dd-print-reload").click()
        page.keyboard.press("Escape")
        with page.expect_request("**/printer-read"):
            _open(page)
        reads.pop().fulfill(json=dict(DEFAULT, host=""))
        with page.expect_response("**/printer-read"):
            reads.pop().fulfill(json=DEFAULT)
        expect(host).to_have_value("")
        expect(test).to_be_disabled()
        assert not scans


def test_keep_existing_printer_and_check_lost_response(app, browser):
    attempts = []

    def dispatch(route, op, payload):
        if op == "printer-read":
            return route.fulfill(json=DEFAULT)
        if op == "printer-detect":
            return route.fulfill(json={"printers": [DEFAULT["printer"]]})
        attempts.append(op)
        if op == "printer-test":
            return route.abort("connectionfailed")
        assert op == "printer-save"
        assert payload == {key: DEFAULT[key] for key in ("host", "printer", "revision")}
        return route.fulfill(json=dict(DEFAULT, source="saved", revision="c" * 32))

    with browser.new_context() as context:
        page = _desk(context, app, dispatch)
        _open(page)
        expect(page.locator("#dd-print-current")).to_contain_text("沿用原设置")
        page.locator("#dd-print-test").click()
        expect(page.locator("#dd-print-status")).to_contain_text("未自动重试，请先核对出纸")
        save = page.locator("#dd-print-save")
        save.click()
        expect(page.locator("#dd-print-current")).to_contain_text("当前设置")
        expect(save).to_be_disabled()
        assert attempts == ["printer-test", "printer-save"]


def test_printer_unavailable_to_non_admin(app, browser):
    calls = []
    with browser.new_context() as context:
        page = _desk(context, app, lambda _, op, __: calls.append(op), superuser=False)
        expect(page.locator("[data-dd=settings], #dd-printer-template")).to_have_count(0)
        assert not calls
