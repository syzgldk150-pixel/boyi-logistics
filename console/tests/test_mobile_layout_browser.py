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
