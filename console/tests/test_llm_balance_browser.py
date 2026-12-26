"""Model settings: ordinary page reads, explicit balance checks and recovery feedback."""
from pathlib import Path
from urllib.parse import parse_qs, urlparse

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
    if parsed.path == "/settings/llm/performance":
        assert route.request.method == "GET"
        query = parse_qs(parsed.query)
        channel, hours = query["channel"][0], int(query["hours"][0])
        state.setdefault("filters", []).append((channel, hours))
        if channel == "wechat" and not state.get("recovered"):
            return route.fulfill(status=503, json={"ok": False, "message": "无法读取对话统计，请稍后重试。"})
        empty = {"turns": 0, "errors": 0, "share_pct": None, "p50_ms": None, "p95_ms": None}
        groups = {
            "fixed": {"turns": 1, "errors": 0, "share_pct": 50, "p50_ms": 0, "p95_ms": 0},
            "model": {"turns": 1, "errors": 0, "share_pct": 50, "p50_ms": 2500, "p95_ms": 2500},
            "unclassified": {**empty, "share_pct": 0},
            "all": {"turns": 2, "errors": 0, "share_pct": 100, "p50_ms": 0, "p95_ms": 2500},
        }
        if channel == "console":
            groups = dict.fromkeys(groups, empty)
        return route.fulfill(json={"ok": True, "data": {
            "channel": channel, "hours": hours, "groups": groups, "cost": None,
        }})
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


@pytest.mark.parametrize("width", [320, 390, 1440])
def test_turn_performance_scroll_filters_and_recovery(width):
    api = pytest.importorskip("playwright.sync_api")
    html = _render()
    state = {"checks": 0, "blocked": False}
    with api.sync_playwright() as runtime:
        if not Path(runtime.chromium.executable_path).is_file():
            pytest.skip("Chromium is required for page regressions")
        with runtime.chromium.launch() as browser:
            page = browser.new_page(viewport={"width": width, "height": 844}, has_touch=width < 768)
            page.set_default_timeout(5000)
            page.route("**/*", lambda route: _serve(route, html, state))
            page.goto("https://console.test/settings/llm")
            panel = page.locator("[data-turn-performance]")
            rows = panel.locator("[data-turn-rows] tr")
            hint = panel.locator(".llm-performance-scroll")
            status = panel.locator("[data-turn-status]")
            table = panel.locator(".llm-table-wrap")
            api.expect(rows).to_have_count(4)
            assert state["filters"] == [("all", 24)]
            api.expect(rows.first.locator("td")).to_have_text(["1", "50.0%", "0", "0", "0"])
            api.expect(rows.nth(2).locator("td")).to_have_text(["0", "0.0%", "—", "—", "0"])
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            if width < 768:
                api.expect(hint).to_be_visible()
                api.expect(table).to_have_attribute("tabindex", "0")
                api.expect(table).to_have_accessible_name("对话处理耗时与样本（可左右滑动）")
                # At the right edge each recorded P95 still lines up with its pinned row header.
                assert table.evaluate("""wrap => {
                    wrap.scrollLeft = wrap.scrollWidth;
                    const rect = wrap.getBoundingClientRect();
                    return wrap.scrollLeft > 0 && Array.from(wrap.querySelectorAll("tr")).every(row => {
                        const name = row.cells[0].getBoundingClientRect();
                        const p95 = row.cells[4].getBoundingClientRect();
                        return Math.abs(name.left - rect.left) < 2
                            && name.right <= p95.left + 1 && p95.right <= rect.right + 1;
                    });
                }""")
            else:
                api.expect(hint).to_be_hidden()
                assert table.evaluate("wrap => wrap.scrollWidth <= wrap.clientWidth")
            panel.locator('[name="channel"]').select_option("console")
            api.expect(status).to_contain_text("无数据")
            api.expect(rows).to_have_count(0)
            api.expect(hint).to_be_hidden()
            panel.locator('[name="hours"]').select_option("168")
            api.expect(status).to_contain_text("无数据")
            assert state["filters"][-1] == ("console", 168)
            panel.locator('[name="channel"]').select_option("wechat")
            api.expect(status).to_contain_text("无法读取对话统计")
            api.expect(rows).to_have_count(0)
            state["recovered"] = True
            panel.get_by_role("button", name="刷新统计").click()
            api.expect(rows).to_have_count(4)
            api.expect(status).to_be_empty()
            assert state["filters"][-1] == ("wechat", 168)
            assert state["checks"] == 0
