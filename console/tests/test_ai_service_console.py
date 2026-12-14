from types import SimpleNamespace
import test_customer_service_module as base
from console.routes import ai_service
from shared.identity_routes import agent_permission, console_permission


def test_voice_roles_and_render():
    app = base.CustomerServiceModuleTests()._build_app()
    for role in ("super_admin", "admin"):
        handler = SimpleNamespace(
            current_admin_user={
                "id": 9,
                "role": role,
                "control_plane_role": role,
                "access_permissions": ["ai_service:view"],
            }
        )
        assert ai_service.handle_get(app, handler, "/modules/ai-service", "", {})
        assert "到货通知" in app.sent_html
        assert ('id="voice-preview"' in app.sent_html) == (role == "super_admin")
    for action, expect in {
        "status": "ai_service:view",
        "confirm": "ai_service:operate",
        "settings": "voice.device:operate",
        "devices": "voice.device:operate",
        "pair": "voice.device:operate",
        "revoke": "voice.device:operate",
        "accounts": "voice.device:operate",
        "play": "voice.media:view",
        "upload": "voice.media:operate",
        "publish": "voice.publish:operate",
    }.items():
        assert agent_permission("POST", "/internal/v1/admin/ai-service/" + action) == expect
        assert console_permission("POST", "/ai-service/" + action) == expect


def test_voice_browser_confirmation_search_and_failure():
    from pathlib import Path
    from urllib.parse import urlparse

    import pytest

    api = pytest.importorskip("playwright.sync_api")
    app = base.CustomerServiceModuleTests()._build_app()
    user = {"id": 9, "role": "super_admin", "control_plane_role": "super_admin"}
    assert ai_service.handle_get(app, SimpleNamespace(current_admin_user=user), "/modules/ai-service", "", {})
    directory = Path(__file__).resolve().parents[1]
    sample = {
        "device": {"connected": False},
        "calls": [],
        "versions": [],
        "blocked": [],
        "published": None,
        "knowledge": {"entries": []},
        "config": {"outbound": False, "sms": False, "incoming": False},
        "revision": 1,
        "counts": dict(incoming=0, outgoing=0, todo=0, sms=0, missed=0),
        "batches": [
            {
                "id": "b" * 32,
                "state": "DRAFT",
                "created": "2026-12-12T05:00:00",
                "items": [
                    {
                        "id": "c" * 32,
                        "phone": "130****0000",
                        "bills": ["R00000000001", "R00000000002"],
                        "state": "READY",
                        "reason": "",
                    }
                ],
            }
        ],
    }
    requests = []
    failed = False

    def serve(route):
        url = urlparse(route.request.url)
        if url.netloc != "console.test":
            return route.abort()
        if url.path == "/modules/ai-service":
            return route.fulfill(body=app.sent_html, content_type="text/html")
        if url.path.startswith("/static/"):
            path = (directory / url.path[1:]).resolve()
            if directory in path.parents and path.is_file():
                return route.fulfill(path=str(path))
            return route.abort()
        if url.path.startswith("/ai-service/"):
            name = url.path.split("/")[-1]
            requests.append((name, route.request.post_data_json))
            if name == "devices":
                return route.fulfill(json={"ok": True, "data": {"online": False, "paired": None}})
            if name == "pair":
                return route.fulfill(json={"ok": True, "data": {"code": "A" * 16}})
            if name == "accounts":
                return route.fulfill(
                    json={"ok": True, "data": {"accounts": [{"id": "example", "name": "测试业务账号"}]}}
                )
            if failed and name == "status":
                return route.fulfill(status=503, json={"ok": False, "message": "读取名单失败"})
            return route.fulfill(json={"ok": True, "data": sample["device"] if name == "signal" else sample})
        return route.fulfill(json={"ok": True, "data": {}})

    with api.sync_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("Chromium is required for the console regression")
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport=dict(width=390, height=844), is_mobile=True, has_touch=True)
            page.set_default_timeout(4500)
            page.route("**/*", serve)
            page.goto("https://console.test/modules/ai-service")
            page.locator(".v-counts").wait_for()
            page.locator('[data-view="device"]').click()
            page.get_by_role("button", name="生成配对码").click()
            page.locator("dialog.bf-confirm").get_by_role("button", name="确认", exact=True).click()
            page.get_by_text("一次性配对码", exact=False).wait_for()
            page.get_by_role("button", name="撤销授权").click()
            page.locator("dialog.bf-confirm").get_by_role("button", name="确认", exact=True).click()
            page.get_by_text("一次性配对码", exact=False).wait_for(state="hidden")
            assert len([1 for n, _ in requests if n == "revoke"]) == 1
            page.locator('[data-view="settings"]').click()
            page.get_by_label("业务账号").select_option("example")
            assert page.get_by_label("业务账号").input_value() == "example"
            page.locator('[data-view="batches"]').click()
            page.get_by_label("全选可通知客户").check()
            btn = page.get_by_role("button", name="确认批量拨号")
            btn.click()
            page.locator("dialog.bf-confirm[open]").wait_for()
            page.keyboard.press("Escape")
            page.locator("dialog.bf-confirm[open]").wait_for(state="hidden")
            assert not any(name == "confirm" for name, _ in requests)
            btn.click()
            with page.expect_request("**/ai-service/confirm"):
                page.locator("dialog.bf-confirm").get_by_role("button", name="确认", exact=True).click()
            page.wait_for_function("!document.querySelector('input[type=checkbox]:checked')")
            selected = [d for name, d in requests if name == "confirm"]
            assert len(selected) == 1 and selected[0]["ids"] == ["c" * 32] and len(selected[0]["request_id"]) == 32
            page.locator('[data-view="sessions"]').click()
            page.get_by_label("完整运单号").fill("R00000000001")
            page.get_by_label("完整运单号").press("Enter")
            page.get_by_text("单号 R00000000001", exact=True).wait_for()
            assert any(d.get("bill") == "R00000000001" for name, d in requests if name == "status")
            failed = True
            page.locator("#voice-refresh").click()
            page.get_by_text("读取名单失败", exact=True).wait_for()
            assert not page.locator("#voice-body").inner_text()
        finally:
            browser.close()
