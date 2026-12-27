"""Exercise the live contact template with fixture data and no external requests."""

from urllib.parse import urlparse

from console.tests import test_line_haul_contacts as contacts
from console.tests.test_manual_saved_print_flow import ORIGIN, browser as browser
from console.tests.test_spec_20261113_browser import serve_static


def test_company_time_and_actions_stay_inside_their_columns(browser):
    app = contacts.LineHaulRouteTests()._build_app()
    handler = contacts._Handler(path="/line-haul-contacts")
    app._render_line_haul_contacts(handler, {"q": ["武汉"], "status": ["all"]})

    def serve(route):
        parsed = urlparse(route.request.url)
        if parsed.netloc != "console.test" or route.request.method != "GET":
            return route.abort()
        if parsed.path == "/line-haul-contacts":
            return route.fulfill(content_type="text/html; charset=utf-8", body=handler.wfile.getvalue())
        if not serve_static(route, parsed):
            route.fulfill(status=404)

    with browser.new_context(reduced_motion="reduce") as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        page.route("**/*", serve)
        page.goto(ORIGIN + "/line-haul-contacts")
        page.evaluate("document.fonts.ready")
        assert "更新于" in page.locator(".line-haul-updated-at").first.inner_text()
        for width in (320, 390, 667, 720, 1024, 1280, 1440, 1692):
            page.set_viewport_size({"width": width, "height": 752})
            assert page.locator(".line-haul-table").evaluate("""table => {
                const targets = table.querySelectorAll('.line-haul-company-tools > *, .line-haul-row-actions button');
                return targets.length > 0 && [...targets].every(el => {
                    const box = el.getBoundingClientRect(), cell = el.closest('td').getBoundingClientRect();
                    const text = document.createRange();
                    text.selectNodeContents(el);
                    return box.left >= cell.left && box.right <= cell.right &&
                        (!el.matches('button') || (text.getClientRects().length === 1 &&
                            (innerWidth > 767 || Math.min(box.width, box.height) >= 44)));
                }) && document.documentElement.scrollWidth <= innerWidth;
            }"""), width
        page.locator("[data-line-haul-company-edit]").first.click()
        assert page.locator("[data-line-haul-company-name]").is_visible()
        page.keyboard.press("Escape")
        assert not page.locator("[data-line-haul-company-name]").is_visible()
