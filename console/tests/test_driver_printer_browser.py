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
    settings = dict(DEFAULT, source="saved", printer=r"\\示例店\小标签打印机")
    queues = [SHARED, settings["printer"]]
    calls = []
    pending = []

    def dispatch(route, op, payload):
        calls.append((op, payload))
        if op == "printer-read":
            return route.fulfill(json=settings)
        if op == "printer-detect":
            return route.fulfill(json=dict(printers=queues))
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
        panel = page.locator("#dd-printer")
        radios = panel.get_by_role("radio")
        expect(radios).to_have_count(2)
        expect(radios.first).to_be_checked()
        expect(radios.first).to_have_accessible_name("小标签打印机 当前默认")
        expect(panel.locator("input:not([type=radio]),select")).to_have_count(0)
        for hidden in (HOST, "示例仓库", "示例店", "8000", "Tailscale", "检测连接"):
            expect(panel).not_to_contain_text(hidden)
        assert calls == [("printer-read", {}), ("printer-detect", {"host": HOST})]
        save = panel.get_by_role("button", name="设为默认", exact=True)
        test = page.locator("#dd-print-test")
        expect(save).to_be_disabled()
        expect(test).to_be_enabled()
        dialog = page.locator("#dd-dialog")
        for width, height in [(1440, 900), (390, 844), (320, 650), (667, 375), (720, 450)]:
            page.set_viewport_size(dict(width=width, height=height))
            assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
            if width < 768:
                assert dialog.evaluate("""el=>[...el.querySelectorAll('button, label, select')].every(x=>
                  x.getClientRects().length===0 || x.offsetWidth>=44 && x.offsetHeight>=44)""")
            dialog.evaluate("el=>el.scrollTop=0")
            _screenshot(page, f"printer-{width}")
            if height <= 450:
                dialog.evaluate("el=>el.scrollTop=el.scrollHeight")
                expect(test).to_be_in_viewport()
                _screenshot(page, f"printer-actions-{width}")
        page.set_viewport_size(dict(width=390, height=844))
        radios.first.focus()
        page.keyboard.press("ArrowDown")
        expect(radios.last).to_be_checked()
        expect(save).to_be_enabled()
        expect(radios.first).to_have_accessible_name("小标签打印机 当前默认")
        assert len(calls) == 2
        _screenshot(page, "printer-selected")
        with page.expect_request("**/printer-test"):
            test.evaluate("b=>{b.click(); b.click()}")
        expect(save).to_be_disabled()
        expect(test).to_be_disabled()
        expect(radios.last).to_be_disabled()
        assert len(pending) == 1
        pending.pop().fulfill(json={"state": "unknown", "reason": "请核对出纸"})
        expect(status).to_contain_text("请核对出纸")
        _screenshot(page, "printer-unknown")
        assert [op for op, _ in calls].count("printer-test") == 1
        with page.expect_request("**/printer-test"):
            test.click()
        pending.pop().fulfill(json={"state": "queued", "reason": ""})
        expect(status).to_contain_text("测试页已发送")
        expect(status).not_to_contain_text("示例仓库")
        _screenshot(page, "printer-queued")
        assert calls[-1][1]["requestId"] != calls[-2][1]["requestId"]
        save.evaluate("b=>{b.click(); b.click()}")
        expect(status).to_contain_text("已设为默认")
        expect(radios.last).to_have_accessible_name("大标签打印机 Gprinter GP-1334D 当前默认")
        expect(save).to_be_disabled()
        _screenshot(page, "printer-saved")
        page.locator("#dd-general-tab").click()
        expect(page.locator("#dd-capacity")).to_have_value("27")
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        expect(opener).to_be_focused()
        _open(page)
        expect(radios.first).to_be_checked()
        expect(radios.first).to_have_value(SHARED)
        expect(save).to_be_disabled()
        assert [op for op, _ in calls].count("printer-save") == 1
        assert all(op != "settings" for op, _ in calls)


def test_printer_failure_empty_stale_and_retry(app, browser):
    reads = []
    scans = []

    def dispatch(route, op, payload):
        if op == "printer-read":
            reads.append(route)
        elif op == "printer-detect":
            assert payload == dict(host=HOST)
            scans.append(route)
        else:
            assert op == "printer-save"
            return route.fulfill(status=409, json={"error": "门店设置已变化"})

    with browser.new_context(viewport={"width": 320, "height": 650}) as context:
        page = _desk(context, app, dispatch)
        with page.expect_request("**/printer-read"):
            _open(page)
        status = page.locator("#dd-print-status")
        retry = page.locator("#dd-print-reload")
        save = page.locator("#dd-print-save")
        test = page.locator("#dd-print-test")
        name = page.locator("#dd-print-name")
        expect(status).to_contain_text("正在读取")
        reads.pop().fulfill(status=403, json={"error": "需要超级管理员权限"})
        expect(status).to_contain_text("需要超级管理员权限")
        with page.expect_request("**/printer-read"):
            retry.click()
        reads.pop().fulfill(json=dict(DEFAULT, host=""))
        expect(status).to_contain_text("联系管理员")
        expect(page.locator("#dd-print-host")).to_have_count(0)
        assert not scans
        _screenshot(page, "printer-unavailable")

        def redetect():
            with page.expect_request("**/printer-read"):
                retry.click()
            with page.expect_request("**/printer-detect"):
                reads.pop().fulfill(json=DEFAULT)
            expect(status).to_contain_text("正在获取")

        redetect()
        expect(status).to_contain_text("正在获取")
        _screenshot(page, "printer-busy")
        page.keyboard.press("Escape")
        with page.expect_request("**/printer-read"):
            _open(page)
        with page.expect_request("**/printer-detect"):
            reads.pop().fulfill(json=DEFAULT)
        expect(status).to_contain_text("正在获取")
        assert len(scans) == 2
        scans.pop().fulfill(status=503, json={"error": "未能连接门店打印服务，请检查电脑地址、C-Lodop 和 8000 端口"})
        expect(status).to_contain_text("无法连接门店打印服务")
        with page.expect_response("**/printer-detect"):
            scans.pop().fulfill(json={"printers": ["迟到结果"]})
        _screenshot(page, "printer-error")
        expect(name).to_be_hidden()
        expect(status).to_contain_text("无法连接门店打印服务")
        expect(status).not_to_contain_text("8000")
        for reply, text in [({}, "不完整"), ({"printers": []}, "未找到可用"),
                            ({"printers": ["重复", "重复"]}, "同名")]:
            redetect()
            scans.pop().fulfill(json=reply)
            expect(status).to_contain_text(text)
            expect(save).to_be_disabled()
            expect(test).to_be_disabled()
        redetect()
        scans.pop().fulfill(json={"printers": [r"\\示例甲\同一队列", r"\\示例乙\同一队列", SHARED, "<b>普通打印机</b>"]})
        expect(name.get_by_role("radio", name="同一队列").first).to_be_disabled()
        expect(name.locator("input:checked,b")).to_have_count(0)
        expect(save).to_be_disabled()
        name.get_by_text("大标签打印机 Gprinter GP-1334D").click()
        expect(save).to_be_enabled()
        expect(test).to_be_enabled()
        save.click()
        expect(status).to_contain_text("门店设置已变化")
        expect(name).to_be_hidden()
        with page.expect_request("**/printer-read"):
            retry.click()
        page.keyboard.press("Escape")
        with page.expect_request("**/printer-read"):
            _open(page)
        reads.pop().fulfill(json=dict(DEFAULT, host=""))
        with page.expect_response("**/printer-read"):
            reads.pop().fulfill(json=DEFAULT)
        expect(status).to_contain_text("联系管理员")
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
        expect(page.locator("#dd-print-current")).to_have_text("当前默认")
        page.locator("#dd-print-test").click()
        expect(page.locator("#dd-print-status")).to_contain_text("未自动重试，请先核对出纸")
        save = page.locator("#dd-print-save")
        save.click()
        expect(page.locator("#dd-print-status")).to_contain_text("已设为默认")
        expect(save).to_be_disabled()
        assert attempts == ["printer-test", "printer-save"]


def test_only_hide_known_virtual_printers_and_do_not_fallback(app, browser):
    virtual = ["导出为WPS PDF", "OneNote (Desktop)", "Microsoft XPS Document Writer", "Microsoft Print to PDF", "Fax"]
    real = [r"\\示例门店\大标签打印机", "HPRT N31C", "HP LaserJet"]
    queues = virtual + real

    def dispatch(route, op, payload):
        if op == "printer-read":
            return route.fulfill(json=dict(DEFAULT, printer="Fax", source="saved"))
        assert op == "printer-detect"
        return route.fulfill(json=dict(printers=queues))

    with browser.new_context(viewport={"width": 390, "height": 844}) as context:
        page = _desk(context, app, dispatch)
        _open(page)
        expect(page.locator("#dd-print-status")).to_contain_text("原默认打印机「Fax」不可用")
        name = page.locator("#dd-print-name")
        expect(name.locator("label")).to_have_text(["大标签打印机", "HPRT N31C", "HP LaserJet"])
        expect(name.locator("input:checked")).to_have_count(0)
        expect(page.locator("#dd-print-save")).to_be_disabled()
        expect(page.locator("#dd-print-test")).to_be_disabled()
        _screenshot(page, "printer-missing")
        queues[:] = [r"\\示例门店\Fax", "HP LaserJet Fax", "PDF 实体标签机"]
        page.locator("#dd-print-reload").click()
        expect(name.locator("label")).to_have_text(["HP LaserJet Fax", "PDF 实体标签机"])
        queues[:] = virtual
        page.locator("#dd-print-reload").click()
        expect(page.locator("#dd-print-status")).to_contain_text("未找到可用")
        expect(name).to_be_hidden()


def test_printer_unavailable_to_non_admin(app, browser):
    calls = []
    with browser.new_context() as context:
        page = _desk(context, app, lambda _, op, __: calls.append(op), superuser=False)
        expect(page.locator("[data-dd=settings], #dd-printer-template")).to_have_count(0)
        assert not calls
