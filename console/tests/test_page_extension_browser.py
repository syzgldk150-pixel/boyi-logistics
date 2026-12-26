"""Same-page updates, replay, unmounts and narrow-screen handling with synthetic data."""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from console import app_support
from console.tests import test_console_pages_render as render

CODE = "TEST000123456"
AT = "2026-12-14T08:20:01.000+08:00"


def _point(kind="drop"):
    return {"event": "a" * 64, "at": AT, "camera": 6, "kind": kind, "zones": ["武冈"], "link": "piece"}


def _result(params, revision):
    point = _point()
    issue = revision == 1
    if not issue:
        point = dict(point, kind="relocate", at=AT.replace("08:20", "08:36"), zones=["隆回"])
    first = {
        "id": "one", "code": CODE, "day": AT[:10], "destinations": ["隆回"], "expected": "隆回",
        "pallet": "", "state": "piece", "scanned_at": ["2026-12-14 08:18:00"], "zones": point["zones"],
        "alerts": ["疑似错放"] if issue else [], "path": [point] if issue else [_point(), point], "omitted": 0,
        "note": "落点与目的网点不同，请现场核对是否临时借位。" if issue else "单件确认落点。",
    }
    items = [first] if params["code"] else [first, dict(
        first, id="two", code="TEST000123457", state="border", zones=["隆回", "武冈"], alerts=[],
        note="标牌交界，候选区域待现场确认。", path=[dict(_point(), zones=["隆回", "武冈"])],
    )]
    return {
        **params, "revision": revision, "as_of": AT, "last_contact": AT, "items": items,
        "gaps": [_point("gap")], "candidates": [_point("move")] if len(items) > 1 else [],
        "unlinked": 1, "omitted": 0, "total": len(items), "pending": len(items) - 1, "suspected": int(issue),
    }


def _warehouse_html():
    app = render._app()
    app.settings.warehouse_video_lan_url = "http://warehouse.test"
    app.settings.warehouse_video_token = "x" * 36
    token = app_support._CURRENT_ADMIN_USER.set({"id": 1, "role": "super_admin", "username": "owner",
                                                "is_legacy_basic_auth": False, "access_permissions": []})
    try:
        app._render_warehouse_monitor(render.handbook_console._handler({}), {})
    finally:
        app_support._CURRENT_ADMIN_USER.reset(token)
    return app.sent_html


def test_live_tracking_and_unplug_in_an_open_page():
    api = pytest.importorskip("playwright.sync_api")
    html = _warehouse_html()
    state = {"handle": "a" * 64, "revision": 1, "failed": False}
    opened, calls, failures = [], [], []

    def handle(route):
        parsed = urlsplit(route.request.url)
        path = parsed.path
        if parsed.hostname == "warehouse.test":
            opened.append(parse_qs(parsed.query))
            return route.fulfill(content_type="text/html", body="回放")
        if path == "/warehouse-monitor":
            return route.fulfill(content_type="text/html", body=html)
        if path == "/page-extensions/warehouse_monitor":
            items = [{"title": "卸车追踪", "handle": state["handle"], "kind": "tab", "view": "warehouse"},
                     {"title": "复核说明", "handle": "c" * 64, "kind": "button", "view": "summary"}]
            return route.fulfill(json={"ok": True, "data": {"items": items if state["handle"] else [], "sync": {
                "revision": state["revision"], "as_of": AT, "last_contact": AT if not state["failed"] else None}}})
        if path == "/page-extensions/warehouse_monitor/open":
            params = route.request.post_data_json
            calls.append(params)
            if params["handle"] == "c" * 64:
                return route.fulfill(json={"ok": True, "data": {"view": "summary", "data": {"说明": "<em>样本</em>"}}})
            if params["handle"] != state["handle"]:
                return route.fulfill(status=409, json={"ok": False})
            if state["failed"]:
                return route.fulfill(status=503, json={"ok": False, "message": "采样服务无法读取"})
            return route.fulfill(json={"ok": True, "data": {"view": "warehouse",
                "data": _result(params["inputs"], state["revision"])}})
        if path == "/warehouse-monitor/video-link":
            return route.fulfill(json={"ok": True, "data": {"video_link": "http://warehouse.test/open?example=1"}})
        if path == "/warehouse-monitor/lookup":
            return route.fulfill(json={"ok": True, "data": {"rows": [{"raw_code": CODE, "scanned_at": "2026-12-14 08:18:00",
                "code_type": "main", "destination": "隆回"}]}})
        if path.startswith("/static/") and (asset := Path(__file__).parents[1] / path[1:]).is_file():
            return route.fulfill(path=asset)
        route.abort()

    with api.sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("Chromium unavailable")
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1440, "height": 920})
        context.route("**/*", handle)
        page = context.new_page()
        page.set_default_timeout(6000)
        page.on("pageerror", lambda e: failures.append(str(e)))
        page.clock.set_fixed_time("2026-12-14T08:45:30+08:00")
        page.goto("https://console.test/warehouse-monitor")
        root = page.locator("[data-page-extensions]")
        root.get_by_text("疑似错放", exact=True).wait_for()
        assert len(calls) == 1 and calls[0]["inputs"]["day"]
        page.get_by_role("button", name="疑似异常 1").click()
        assert root.locator(".wt-row").count() == 1
        page.get_by_role("button", name="全部 2").click()
        root.locator(".wt-summary").first.click()
        for width, height in [(1440, 920), (390, 844), (320, 688), (667, 375), (720, 460)]:
            page.set_viewport_size({"width": width, "height": height})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.evaluate("[...document.querySelectorAll('.page-extensions button')].every(b => !b.offsetWidth || b.getBoundingClientRect().right <= innerWidth)")
            if output := os.environ.get("WM_SHOTS"):
                page.screenshot(path=str(Path(output) / f"tracking-{width}.png"), full_page=True)
        with page.expect_popup() as popup:
            root.get_by_role("button", name="回看 6 号机位", exact=False).first.click()
        popup.value.wait_for_url("http://warehouse.test/open?**", timeout=5000)
        assert opened[-1]["channel"] == ["6"] and opened[-1]["code"] == [CODE]
        assert opened[-1]["scan"] == ["2026-12-14 08:20:01"]
        popup.value.close()
        state["revision"] = 2
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        root.get_by_text("二次落位 · 隆回", exact=True).wait_for()
        assert not root.get_by_text("疑似错放", exact=True).count()
        page.locator("[data-wm-code]").fill(CODE)
        page.locator("[data-wm-submit]").click()
        root.get_by_text("货物轨迹 · " + CODE, exact=True).wait_for()
        assert calls[-1]["inputs"] == {"code": CODE, "day": ""}
        state["failed"] = True
        root.get_by_role("button", name="刷新", exact=True).click()
        root.get_by_text("采样服务无法读取").wait_for()
        state.update(handle="b" * 64, failed=False)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        root.get_by_text("货物轨迹 · " + CODE, exact=True).wait_for()
        assert calls[-1]["handle"] == "b" * 64
        root.get_by_role("button", name="复核说明").click()
        root.get_by_text("<em>样本</em>", exact=True).wait_for()
        assert not root.locator("em").count()
        help_button = root.get_by_role("button", name="复核说明")
        base_tab = root.get_by_role("tab", name="扫码录像")
        assert help_button.get_attribute("aria-expanded") == "true"
        assert root.locator('[role="tab"][tabindex="0"]').count() == 1
        page.keyboard.press("Shift+Tab")
        assert base_tab.evaluate("el => el === document.activeElement")
        page.keyboard.press("Tab")
        page.keyboard.press("Escape")
        assert help_button.get_attribute("aria-expanded") == "false"
        assert help_button.evaluate("el => el === document.activeElement")
        assert root.locator(".pe-panel").is_hidden()
        page.keyboard.press("Shift+Tab")
        page.keyboard.press("ArrowRight")
        root.get_by_text("货物轨迹 · " + CODE, exact=True).wait_for()
        assert root.get_by_role("tab", name="卸车追踪").get_attribute("aria-selected") == "true"
        summary = root.locator(".wt-summary").first
        if not root.locator(".wt-row").first.evaluate("el => el.open"):
            summary.click()
        root.get_by_role("button", name="回看 6 号机位", exact=False).first.press("Escape")
        assert not root.locator(".wt-row").first.evaluate("el => el.open")
        assert summary.evaluate("el => el === document.activeElement")
        help_button.click()
        root.get_by_text("<em>样本</em>", exact=True).wait_for()
        state["handle"] = ""
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        root.wait_for(state="hidden")
        assert not root.locator("button[data-handle]").count()
        page.locator("[data-wm-rows]").get_by_text(CODE, exact=True).wait_for()
        assert not failures
        browser.close()


def test_unverifiable_catalog_and_inactive_tab_retire_buttons_before_navigation():
    api = pytest.importorskip("playwright.sync_api")
    html = _warehouse_html()
    mount = {"handle": "e" * 64, "kind": "button", "title": "核对计划", "view": "automation"}
    state = {"catalog": {"items": [mount]}, "opened": 0, "lists": 0}
    failures = []

    def handle(route):
        path = urlsplit(route.request.url).path
        if path == "/warehouse-monitor":
            return route.fulfill(content_type="text/html", body=html)
        if path == "/page-extensions/warehouse_monitor":
            state["lists"] += 1
            return route.fulfill(json={"ok": True, "data": state["catalog"]})
        if path == "/page-extensions/warehouse_monitor/open":
            state["opened"] += 1
            return route.fulfill(json={"ok": True, "data": {
                "view": "automation", "location": "/automations?open_task=fixture",
            }})
        if path.startswith("/static/") and (asset := Path(__file__).parents[1] / path[1:]).is_file():
            return route.fulfill(path=asset)
        return route.abort()

    with api.sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("Chromium unavailable")
        with pw.chromium.launch() as browser:
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.route("**/*", handle)
            page.on("pageerror", lambda error: failures.append(str(error)))
            page.set_default_timeout(5000)
            # Hold an already returned response, even if the tab later aborts its fetch.
            page.add_init_script("""{
              const original = window.fetch.bind(window);
              window.fetch = async (url, options) => {
                const result = await original(url, options);
                if (String(url).endsWith('/warehouse_monitor/open')) {
                  const json = await result.json();
                  await new Promise(resolve => {window.releaseOpen = resolve;});
                  return new Response(JSON.stringify(json), {headers: {'Content-Type':'application/json'}});
                }
                return result;
              };
            }""")
            url = "https://console.test/warehouse-monitor"
            page.goto(url)
            root = page.locator("[data-page-extensions]")
            action = root.get_by_role("button", name="核对计划")
            action.wait_for()
            for catalog in ({}, {"items": [mount, mount]}, {"items": [None]}):
                state["catalog"] = catalog
                page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                root.get_by_text("暂时无法核验插件入口", exact=False).wait_for()
                assert not root.locator("button[data-handle]").count()
                assert page.locator("[data-wm-submit]").is_visible()
                state["catalog"] = {"items": [mount]}
                root.get_by_role("button", name="重新加载").click()
                action.wait_for()
            assert state["opened"] == 0
            action.click()
            page.wait_for_function("typeof window.releaseOpen === 'function'")
            page.evaluate("document.querySelector('[data-console-main]').hidden = true")
            page.wait_for_function("!document.querySelector('[data-page-extensions] [aria-busy=true]')")
            checks = state["lists"]
            page.evaluate("document.querySelector('[data-console-main]').hidden = false")
            page.evaluate("async () => {window.releaseOpen(); await new Promise(requestAnimationFrame);}")
            assert state["lists"] == checks
            assert page.url == url and state["opened"] == 1
            assert action.get_attribute("aria-expanded") == "false"
            state["catalog"] = {"items": []}
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            root.wait_for(state="hidden")
            assert not failures
