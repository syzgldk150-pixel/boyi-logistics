"""Exercise the actual grid on initial render, Ajax replacement, failure and recovery."""

from urllib.parse import parse_qs, urlsplit

from console.tests.test_manual_saved_print_flow import (
    CONSOLE_DIR,
    ORIGIN,
    app as app,
    browser as browser,
)
from console.tests.test_waybill_photos_browser import render_signed


def test_waybill_grid_views_keep_query_scope_and_replace_stale_rows(app, browser):
    errors, requests = [], []
    state = {"failure": False}

    def serve(route):
        parsed = urlsplit(route.request.url)
        if parsed.netloc != "console.test":
            return route.abort()
        if parsed.path.startswith("/static/"):
            file = CONSOLE_DIR / parsed.path.lstrip("/")
            return route.fulfill(path=file) if file.is_file() else route.fulfill(status=404, body="")
        if parsed.path == "/waybills":
            query = parse_qs(parsed.query)
            requests.append((route.request.method, query))
            if state["failure"]:
                return route.fulfill(status=503, body="")
            return route.fulfill(content_type="text/html", body=render_signed(app, view=query.get("status", ["all"])[0]))
        return route.fulfill(json={"ok": True, "data": {"sign": [], "receipt": []}})

    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(6000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", serve)
        page.goto(ORIGIN + "/waybills")
        page.wait_for_selector("th[data-col=no] svg.table-field-icon.is-visible")
        assert page.locator("th[data-col=no]").text_content() == "运单号"
        assert page.locator("tbody .waybill-col-index").all_text_contents() == ["1", "2"]
        assert page.locator(".waybill-table th[data-col=no]").evaluate(
            """el => {
              const s = getComputedStyle(el);
              const probe = document.createElement('span');
              probe.style.color = 'var(--bg-surface)';
              el.append(probe);
              const white = getComputedStyle(probe).color;
              probe.remove();
              return s.height === '42px' && s.borderRightWidth === '1px' && s.backgroundColor === white;
            }"""
        )
        assert page.locator("th[data-col=no] svg").get_attribute("aria-hidden") == "true"
        assert page.locator("th[data-col=pick] svg").count() == 0
        assert page.locator("[data-waybill-view=signed] span").text_content() == "1"
        first = page.locator("[data-waybill-row]").first
        first.locator("input[type=checkbox]").first.check()
        page.mouse.move(1, 1)
        assert first.locator("td").first.evaluate("el => getComputedStyle(el).backgroundColor") != page.locator(
            "[data-waybill-row]").last.locator("td").first.evaluate("el => getComputedStyle(el).backgroundColor")
        assert page.locator("[data-waybill-export]").is_enabled()
        page.locator('[data-waybill-filter-form] [name="q"]').fill("尚未查询的条件")
        page.locator("[data-waybill-view=signed]").click()
        page.wait_for_selector('[data-waybill-view=signed][aria-pressed="true"]')
        assert requests[-1] == ("GET", {"date_from": ["2026-01-02"], "date_to": ["2026-01-02"],
                                       "status": ["signed"], "page": ["1"]})
        assert page.locator("[data-waybill-view=signed]").evaluate("el => el === document.activeElement")
        assert page.locator("[data-waybill-row]").count() == 1
        assert page.locator("[data-waybill-export]").is_disabled()
        page.wait_for_selector("th[data-col=no] svg.table-field-icon.is-visible")
        assert page.locator("th[data-col=no] svg").count() == 1
        for width, height in [(390, 844), (320, 720), (667, 375), (720, 450), (1440, 900)]:
            page.set_viewport_size({"width": width, "height": height})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if width < 640:
                assert page.locator(".waybill-table thead").is_hidden()
                assert page.locator("tbody .waybill-col-index").is_hidden()
                assert page.locator("[data-waybill-view=signed]").evaluate("el => el.offsetHeight >= 44")
                assert page.locator("[data-waybill-views]").evaluate("el => el.scrollWidth <= el.clientWidth")
                assert page.locator("[data-waybill-sort]").evaluate("el => el.offsetWidth >= 130")
                assert page.get_by_role("button", name="列设置").is_visible()
                assert page.get_by_role("button", name="导出", exact=True).is_disabled()
        page.locator("[data-waybill-view=cancelled]").click()
        page.get_by_text("没有符合条件的记录", exact=True).wait_for()
        assert page.locator(".waybill-total").text_content() == "共 0 条"
        state["failure"] = True
        page.locator("[data-waybill-view=all]").click()
        page.get_by_text("本次未能读取运单", exact=True).wait_for()
        assert page.locator(".waybill-total").text_content() == "查询失败"
        assert page.locator("[data-waybill-views]").count() == 0
        assert page.locator(".waybill-footer").is_hidden()
        state["failure"] = False
        page.reload()
        page.locator("[data-waybill-view=all]").click()
        page.wait_for_selector("[data-waybill-row]")
        assert page.locator("[data-waybill-row]").count() == 2
        assert not errors


def test_failed_server_read_cannot_render_a_successful_empty_list(app):
    html = render_signed(app, view="all", failed=True)
    assert "本次未能读取运单" in html and "没有符合条件的记录" not in html
    assert "共 0 条" not in html and "测试查询失败" in html


def test_module_document_grid_shares_assets_and_keeps_escaped_text(app):
    html = app.template_env.get_template("module.html").render(
        app_title="离线测试",
        module={"name": "图片识别", "slug": "ocr", "status": "ready", "inputs": ["图像"], "outputs": ["运单"],
                "summary": "合成单据", "dependencies": [], "consumers": [], "commands": [],
                "metric_label": "单据", "metric_value": 1},
        counts={"ready": 1}, related_modules=[],
        recent_documents=[{"id": 1, "status": "ready", "original_name": "测试<单据>.jpg",
                           "source_relpath": "sample/demo.jpg", "updated_at": "2026-12-26"}],
    )
    assert html.count("/static/data_tables.css?v=") == html.count("/static/data_tables.js?v=") == 1
    assert "测试&lt;单据&gt;.jpg" in html and "/documents/1" in html


def test_identity_list_keeps_permission_counts_and_edit_action_readable_on_phones(browser):
    from console.tests import test_console_pages_render as fixtures

    app = fixtures._app()
    user = fixtures.app_support._CURRENT_ADMIN_USER.set({"id": 1, "role": "super_admin", "username": "owner",
                                                         "is_legacy_basic_auth": False, "access_permissions": []})
    try:
        fixtures.PAGES["系统管理"](app, fixtures.handbook_console._handler({}))
    finally:
        fixtures.app_support._CURRENT_ADMIN_USER.reset(user)

    def serve(route):
        parsed = urlsplit(route.request.url)
        if parsed.netloc != "console.test":
            return route.abort()
        if parsed.path.startswith("/static/"):
            file = CONSOLE_DIR / parsed.path.lstrip("/")
            return route.fulfill(path=file) if file.is_file() else route.fulfill(status=404, body="")
        if parsed.path == "/settings/accounts":
            return route.fulfill(content_type="text/html", body=app.sent_html)
        return route.fulfill(status=404, body="")

    with browser.new_context(viewport={"width": 320, "height": 720}, is_mobile=True, has_touch=True) as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        page.route("**/*", serve)
        page.goto(ORIGIN + "/settings/accounts")
        row = page.locator("[data-identity-role-item] .identity-role-row").first
        for width in (320, 390, 667, 1440):
            page.set_viewport_size({"width": width, "height": 720})
            assert row.evaluate("""row => {
              const chip = row.querySelector('.identity-chip');
              const label = row.querySelector('.identity-role-meta');
              const button = row.querySelector('button');
              return row.clientWidth >= row.scrollWidth && chip.clientWidth >= chip.scrollWidth &&
                label.offsetHeight <= 40 && (innerWidth > 639 || button.offsetHeight >= 44);
            }""")
        row.locator("button").click()
        assert page.locator("[data-identity-role-form]").first.is_visible()


def test_filter_actions_fit_after_the_desktop_sidebar_appears(app, browser):
    """Intermediate widths used to push filters and save actions off the page."""
    from console.tests import test_complaint_cases_browser as cases
    from console.tests import test_handbook_browser as handbook
    from console.tests.test_receipts_audit_browser import PAGINATION, ROW

    def render(name, **values):
        return app.template_env.get_template(name + ".html").render(app_title="离线测试", **values)

    views = {
        "/receipts": (render("receipts", filters={}, rows=[ROW], pagination=PAGINATION, query_requested=True),
                      ".receipt-query-btn"),
        "/modules/customer-service": (render("customer_service", settings={}, accounts=[]), "[data-cs-settings-toggle]"),
        "/modules/customer-service/complaints": (cases._render(), ".cc-filters .bdp-trigger"),
        "/settings/llm": (render("llm_settings", is_super_admin=True, performance_windows={"24": "一天"}),
                          "[data-save-candidate]"),
        "/handbook": (handbook._render(handbook.EDITOR), ".fs-ws"),
        "/line-waybills": (render("line_waybills", can_edit=True, can_import=True), '[data-lw="daily"]'),
    }

    def serve(route):
        parsed = urlsplit(route.request.url)
        if parsed.netloc != "console.test":
            return route.abort()
        if route.request.resource_type == "document" and parsed.path in views:
            return route.fulfill(content_type="text/html", body=views[parsed.path][0])
        if parsed.path.startswith("/static/"):
            file = CONSOLE_DIR / parsed.path.lstrip("/")
            return route.fulfill(path=file) if file.is_file() else route.fulfill(status=404, body="")
        return route.fulfill(json={"ok": True, "data": {}})

    with browser.new_context(reduced_motion="reduce") as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", serve)
        for path, (_, selector) in views.items():
            page.goto(ORIGIN + path)
            action = page.locator(selector).first
            action.wait_for(state="visible")
            for width in (768, 900, 1024, 1101, 1120, 1200, 1281, 1366):
                page.set_viewport_size({"width": width, "height": 810})
                assert action.evaluate("""el => {
                    const box = el.getBoundingClientRect();
                    return document.documentElement.scrollWidth <= innerWidth &&
                           box.left >= 0 && box.right <= innerWidth + 0.5;
                }"""), (path, width)
                # The history strip must not cover the first action on tablets.
                header = page.locator(".top-header-actions--page")
                if header.count():
                    assert header.evaluate("""el => {
                        const tabs = el.closest('header').querySelector('[data-console-tabs]');
                        if (!tabs || !tabs.getClientRects().length) return true;
                        const a = el.getBoundingClientRect(), b = tabs.getBoundingClientRect();
                        return a.left >= b.right - .5 || a.top >= b.bottom - .5;
                    }"""), (path, width)
                if path == "/line-waybills":
                    action.click(trial=True)
            assert not errors, path


def test_ocr_queue_and_review_actions_are_reachable_within_their_panels(app, browser):
    """A zero-width figure column used to hide the queue actions without overflowing the page."""
    example = {"id": 7, "original_name": "A" * 80 + ".png", "status": "review_required"}
    app.repository.list_documents_by_status.return_value = [example]
    app._render_document(object(), None, {"mode": ["ocr"]})
    queue = app._send_html.call_args.args[1]
    review = app.template_env.get_template("document.html").render(
        app_title="离线测试", document=example, fields=[], counts={}, writers=[], auto_refresh=False,
        original_url="", processed_url="", preprocess_quality={}, raw_ocr={}, available_templates=[],
    )

    def serve(route):
        url = urlsplit(route.request.url)
        if url.netloc != "console.test":
            return route.abort()
        if route.request.resource_type == "document":
            return route.fulfill(content_type="text/html", body=queue if url.path == "/ocr" else review)
        if url.path.startswith("/static/"):
            file = CONSOLE_DIR / url.path.lstrip("/")
            return route.fulfill(path=file) if file.is_file() else route.fulfill(status=404, body="")
        return route.fulfill(json={"ok": True, "data": {}})

    with browser.new_context(reduced_motion="reduce") as context:
        page = context.new_page()
        page.set_default_timeout(3000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", serve)
        for path, actions in [
            ("/ocr?mode=ocr", (".ocr-template-btn", ".ocr-mode-upload-actions button", ".ocr-queue-panel .queue-item")),
            ("/documents/7", (".ocr-review-actions a", "button[value=save]", "button[value=confirm]")),
        ]:
            page.goto(ORIGIN + path)
            for width, height in ((320, 720), (390, 844), (667, 375), (720, 450), (1024, 768), (1140, 640), (1440, 900)):
                page.set_viewport_size({"width": width, "height": height})
                for action in actions:
                    control = page.locator(action).first
                    control.evaluate("el => el.scrollIntoView({block: 'center'})")
                    control.click(trial=True)
                    assert control.evaluate("""el => {
                        const b = el.getBoundingClientRect();
                        const panel = el.closest('.ocr-figure-panel, .ocr-review-panel').getBoundingClientRect();
                        const nav = document.querySelector('.mobile-bottom-nav')?.getBoundingClientRect();
                        return b.left >= panel.left && b.right <= Math.min(panel.right, innerWidth) &&
                               b.top >= 0 && b.bottom <= (nav?.height ? nav.top : innerHeight);
                    }"""), (path, width, action)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert not errors, path
