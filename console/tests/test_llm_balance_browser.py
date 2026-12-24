"""Model settings: ordinary page reads, explicit balance checks and recovery feedback."""
from pathlib import Path
from urllib.parse import urlparse

import pytest

from console import app_support
from console.tests import test_llm_settings as settings


def _render():
    case = settings.LLMSettingsConsoleTests()
    case.setUp()
    handler = settings._Handler(user=case._user("super_admin"))
    token = app_support._CURRENT_ADMIN_USER.set(handler.current_admin_user)
    try:
        case.app._send_html = lambda handler, body: setattr(case, "html", body)
        case.app.llm_settings.render(handler, {})
        return case.html
    finally:
        app_support._CURRENT_ADMIN_USER.reset(token)


def _serve(route, html, state):
    parsed = urlparse(route.request.url)
    if parsed.netloc != "console.test":
        return route.abort()
    if parsed.path.startswith("/static/"):
        file = Path(__file__).resolve().parents[1] / parsed.path.lstrip("/")
        return route.fulfill(path=str(file)) if file.is_file() else route.fulfill(status=404, body="")
    if parsed.path == "/settings/llm":
        return route.fulfill(content_type="text/html", body=html)
    if parsed.path == "/settings/llm/balance/refresh":
        assert route.request.method == "POST" and route.request.post_data_json == {}
        state["checks"] += 1
        if state["error"]:
            return route.fulfill(status=422, json={"ok": False, "message": "余额查询超时，请稍后重试。"})
        state["blocked"] = not state["available"]
        return route.fulfill(json={"ok": True, "data": {"checked": True, "changed": state["available"],
                              "available": state["available"], "config_version_id": 1,
                              "totals": {"CNY": "12.34" if state["available"] else "0.00"}}})
    if parsed.path == "/settings/llm/status":
        item = {"id": 1, "provider": "deepseek", "model_id": "deepseek-flash", "status": "active"}
        data = {"active": item, "versions": [item], "providers": [{"provider": "deepseek", "configured": True,
                 "base_url": "https://api.deepseek.com/v1"}, {"provider": "glm", "configured": False}],
                "runtime": {"configured": True, "provider": "deepseek", "model": "deepseek-flash",
                            "source": "database", "config_version_id": 1, "balance_blocked": state["blocked"],
                            "health": "error" if state["blocked"] else "ready"}}
        return route.fulfill(json={"ok": True, "data": data})
    return route.fulfill(json={"ok": True, "data": {"items": []}})


def test_refresh_balance_error_empty_and_recovery():
    api = pytest.importorskip("playwright.sync_api")
    html = _render()
    state = {"checks": 0, "blocked": True, "available": False, "error": True}
    with api.sync_playwright() as runtime:
        if not Path(runtime.chromium.executable_path).is_file():
            pytest.skip("Chromium is required for page regressions")
        with runtime.chromium.launch() as browser:
            page = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True)
            page.set_default_timeout(5000)
            page.route("**/*", lambda route: _serve(route, html, state))
            page.goto("https://console.test/settings/llm")
            button = page.locator("[data-refresh-page]")
            feedback = page.locator("[data-feedback]")
            api.expect(page.locator("[data-health]")).to_contain_text("已暂停")
            assert state["checks"] == 0
            button.evaluate("(b) => {b.click(); b.click();}")
            api.expect(feedback).to_contain_text("超时")
            api.expect(button).to_be_enabled()
            assert state["checks"] == 1
            state["error"] = False
            button.click()
            api.expect(feedback).to_contain_text("0.00 元")
            api.expect(page.locator("[data-health]")).to_contain_text("已暂停")
            state["available"] = True
            button.press("Enter")
            api.expect(feedback).to_contain_text("12.34 元。已恢复")
            api.expect(page.locator("[data-health]")).to_have_text("运行正常")
            api.expect(button).to_have_text("刷新状态")
            api.expect(page.locator(".bf-toast")).to_have_count(1)
            assert state["checks"] == 3
