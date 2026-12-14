"""Browser contract for the local finder, with synthetic scanning data only."""
import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from console import app_support
from console.tests import test_console_pages_render as render


def test_warehouse_piece_actions_and_no_stale_link():
    api = pytest.importorskip("playwright.sync_api")
    app = render._app()
    app.settings.warehouse_video_lan_url = "http://warehouse.test"
    app.settings.warehouse_video_token = "x" * 40
    token = app_support._CURRENT_ADMIN_USER.set({"id": 1, "role": "super_admin", "username": "owner",
                                                "is_legacy_basic_auth": False, "access_permissions": []})
    try:
        app._render_warehouse_monitor(render.handbook_console._handler({}), {"code": ["R00000001234"]})
    finally:
        app_support._CURRENT_ADMIN_USER.reset(token)
    rows = [{"raw_code": "R000000012340001", "code_type": "child", "scanned_at": "2026-12-12 08:20:01",
             "find_link": "http://warehouse.test/find#example", "destination": "示例网点"},
            {"raw_code": "R000000012340002", "code_type": "child", "scanned_at": ""}]

    def handle(route):
        path = urlsplit(route.request.url).path
        if path == "/warehouse-monitor":
            route.fulfill(content_type="text/html", body=app.sent_html)
        elif path == "/warehouse-monitor/lookup":
            if "DENIED" in route.request.url:
                route.fulfill(status=403, json={"ok": False, "message": "无权限"})
            else:
                route.fulfill(json={"ok": True, "data": {"rows": rows, "video_link": "http://warehouse.test/open"}})
        elif path.startswith("/static/") and (asset := Path(__file__).parents[1] / path[1:]).is_file():
            route.fulfill(path=asset)
        else:
            route.abort()

    with api.sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("Chromium unavailable")
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.route("**/*", handle)
        page.goto("https://console.test/warehouse-monitor?code=R00000001234")
        link = page.get_by_role("link", name="AI 查找货物")
        assert link.get_attribute("href") == "http://warehouse.test/find#example"
        assert link.count() == 1 and page.get_by_role("link", name="看录像", exact=True).count() == 1
        for width, height in [(1440, 920), (390, 844), (320, 688), (667, 375), (720, 460)]:
            page.set_viewport_size({"width": width, "height": height})
            link.scroll_into_view_if_needed()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if dest := os.environ.get("WM_SHOTS"):
                page.screenshot(path=str(Path(dest) / f"result-{width}.png"), full_page=True)
        page.locator("[data-wm-code]").fill("DENIED")
        page.locator("[data-wm-submit]").click()
        page.get_by_text("无权限", exact=True).wait_for()
        assert link.count() == 0
        browser.close()
