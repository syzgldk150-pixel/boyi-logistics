"""手机排版（用户 2026-12-02：“字都是乱的”、录单先地址解析）：在 390px 宽的手机尺寸下，
页面不能被撑出屏幕；录单页顶部的“地址解析”粘贴框识别后填入收货人、电话、地址与到站（数据虚构）。"""
import json
from urllib.parse import urlparse

from console.tests.test_manual_saved_print_flow import app as app, browser as browser, render_frame  # noqa: F401
from console.tests.test_spec_20261113_browser import render_automation, serve_static
from console.tests.test_waybill_photos_browser import render_signed

ORIGIN = "https://console.test"
# 页面里可见、比屏幕还宽的元素（在自带横向滚动的表格容器里的除外）。
OVERFLOW = """() => {
  const vw = document.documentElement.clientWidth;
  const inScroller = (el) => { for (let p = el.parentElement; p; p = p.parentElement) {
    const o = getComputedStyle(p).overflowX; if (o === 'auto' || o === 'scroll') return true; } return false; };
  return { page: document.documentElement.scrollWidth, vw,
    wide: [...document.querySelectorAll('body *')].filter((el) => el.offsetParent !== null
      && el.getBoundingClientRect().width > vw + 1 && !inScroller(el)).map((el) => el.className.toString()).slice(0, 5) };
}"""


def _phone(browser, html):
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    page = context.new_page()
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def serve(route):
        parsed = urlparse(route.request.url)
        if parsed.netloc != "console.test":
            return route.abort()
        if parsed.path == "/page":
            return route.fulfill(content_type="text/html", body=html)
        if parsed.path.startswith("/static/"):
            return serve_static(route, parsed)
        return route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": {}}))

    page.route("**/*", serve)
    page.goto(f"{ORIGIN}/page")
    return context, page, errors


def _fits(page):
    result = page.evaluate(OVERFLOW)
    assert result["page"] <= result["vw"] and result["wide"] == [], result


def test_automation_and_waybill_pages_fit_the_phone(app, browser):
    for html in (render_automation(app, ["receipt_demo", "gone_demo"]), render_signed(app)):
        context, page, errors = _phone(browser, html)
        with context:
            page.wait_for_timeout(300)
            _fits(page)


def test_entry_quick_parse_fills_receiver_on_phone(app, browser):
    context, page, errors = _phone(browser, render_frame(app))
    with context:
        _fits(page)
        box = page.locator("[data-quick-parse]")
        assert box.is_visible() and not page.is_visible("[data-address-parser-trigger]")
        # 地址解析框在运单号前面（录单第一步）。
        assert page.evaluate("""() => document.querySelector('[data-quick-parse]').compareDocumentPosition(
            document.getElementById('field_waybill_no')) & Node.DOCUMENT_POSITION_FOLLOWING""")
        page.fill("[data-quick-parse-input]", "合成收件人 13800000000 湖南省邵阳市双清区虚构路1号")
        page.click("[data-quick-parse-apply]")
        assert page.input_value("#field_receiver_name") == "合成收件人"
        assert page.input_value("#field_receiver_phone") == "13800000000"
        assert "虚构路1号" in page.input_value("#field_receiver_address")
        assert "已填入" in page.inner_text("[data-quick-parse-note]")
        assert page.input_value("[data-quick-parse-input]") == ""
        page.fill("[data-quick-parse-input]", "只有几个字")
        page.click("[data-quick-parse-apply]")
        assert page.get_attribute("[data-quick-parse-note]", "data-tone") == "error"
        assert errors == []


def test_entry_quick_parse_is_hidden_on_desktop(app, browser):
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.route("**/*", lambda route: route.fulfill(content_type="text/html", body=render_frame(app))
               if urlparse(route.request.url).path == "/page" else serve_static(route, urlparse(route.request.url))
               if urlparse(route.request.url).path.startswith("/static/") else route.abort())
    with context:
        page.goto(f"{ORIGIN}/page")
        assert not page.is_visible("[data-quick-parse]") and page.is_visible("[data-address-parser-trigger]")


def test_tracking_routes_are_cards_on_phone(app, browser):
    """用户 2026-12-02 截图：手机上扫描轨迹表时间压在描述上。改成一条一张卡片，不超出屏幕、文字不重叠。"""
    from console.tests.test_spec_20261113_browser import SIGNED_RONGHUI, render_tracking

    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    with context:
        page = context.new_page()
        page.set_default_timeout(5000)

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                return route.abort()
            if parsed.path == "/tracking":
                return route.fulfill(content_type="text/html", body=render_tracking(app))
            if parsed.path == "/tracking/query":
                return route.fulfill(content_type="application/json", body=json.dumps(SIGNED_RONGHUI["data"]))
            if parsed.path.startswith("/static/") and serve_static(route, parsed):
                return None
            return route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": {}}))

        page.route("**/*", serve)
        page.goto(f"{ORIGIN}/tracking")
        page.fill("#trackingInput", "R900000003")
        page.click("#searchBtn")
        page.locator("#shipmentRoutes tbody tr").first.wait_for()
        _fits(page)
        boxes = page.evaluate("""() => [...document.querySelectorAll('#shipmentRoutes tbody tr')].map((tr) => {
          const r = (k) => tr.querySelector('td[data-key="' + k + '"]').getBoundingClientRect();
          return { time: r('scan_time'), desc: r('description'), width: tr.getBoundingClientRect().width };
        })""")
        for box in boxes:
            assert box["desc"]["top"] >= box["time"]["bottom"] - 1, box  # 描述在时间下面，不再叠在一起
            assert box["width"] <= 390, box
        if __import__("os").environ.get("TRACKING_SHOT"):
            page.screenshot(path=__import__("os").environ["TRACKING_SHOT"], full_page=True)


# 手机点按区不小于 44px（DESIGN.md）；段落里的文字链接、被 44px 以上标签包住的复选框除外。
SMALL_TARGETS = """(scope) => [...document.querySelectorAll(scope)].flatMap((root) =>
  [...root.querySelectorAll('a[href], button, input:not([type=hidden]), select, textarea, [role=tab]')])
  .filter((el) => el.offsetParent !== null && !el.closest('label'))
  .map((el) => [el.textContent.trim() || el.getAttribute('aria-label') || el.name || el.tagName, el.getBoundingClientRect()])
  .filter(([, r]) => Math.round(r.width) < 44 || Math.round(r.height) < 44)
  .map(([name, r]) => `${name} ${Math.round(r.width)}×${Math.round(r.height)}`)"""


def test_bill_pages_fit_the_phone_and_controls_are_tappable(browser):
    """用户 2026-12-03：派件账单在手机上被撑宽（页面 445px／屏幕 390px），模块切换、日期快捷项、状态页签太小。"""
    from console.tests.test_finance_delivery_bills_browser import _render as render_delivery
    from console.tests.test_finance_platform_bills_browser import _render as render_platform

    for html in (render_delivery(), render_platform("ronghui")):
        context, page, errors = _phone(browser, html)
        with context:
            page.wait_for_timeout(300)
            _fits(page)
            assert page.evaluate(SMALL_TARGETS, ".pb-modules, .pb-quick, .pb-views") == []
