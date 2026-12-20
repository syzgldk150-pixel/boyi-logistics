from contextlib import contextmanager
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
        "labtry": "ai_service:view",
        "draft": "ai_service:operate",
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


@contextmanager
def _voice_browser(role="super_admin", width=390, height=844):
    from pathlib import Path
    from urllib.parse import urlparse

    import pytest

    api = pytest.importorskip("playwright.sync_api")
    app = base.CustomerServiceModuleTests()._build_app()
    user = {"id": 9, "role": role, "control_plane_role": role, "access_permissions": ["ai_service:view"]}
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
    responses = {}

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
            if name in responses:
                status, data = responses[name]
                return route.fulfill(status=status, json=data)
            return route.fulfill(json={"ok": True, "data": sample["device"] if name == "signal" else sample})
        return route.fulfill(json={"ok": True, "data": {}})

    with api.sync_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("Chromium is required for the console regression")
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(
                viewport=dict(width=width, height=height), is_mobile=width < 768, has_touch=width < 768
            )
            page.set_default_timeout(4500)
            page.route("**/*", serve)
            yield page, sample, requests, responses
            page.close()
        finally:
            browser.close()


def test_voice_browser_confirmation_search_and_failure():
    with _voice_browser() as (page, _, requests, responses):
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
        responses["status"] = (503, {"ok": False, "message": "读取名单失败"})
        page.locator("#voice-refresh").click()
        page.get_by_text("读取名单失败", exact=True).wait_for()
        assert not page.locator("#voice-body").inner_text()


def test_maxkb_preview_is_read_only_and_uses_published_version_only():
    with _voice_browser(role="admin", width=320) as (page, sample, requests, responses):
        version = "a" * 32
        sample["published"] = version
        lab = {"state": "ready", "version": version, "preview": True, "reason": ""}
        sample["device"]["lab"] = lab
        result = {"reply": "请出示提货凭证。", "action": "answer", "published": version, "hits": 1, "elapsed_ms": 51}
        responses["labtry"] = (200, {"ok": True, "data": result})
        page.goto("https://console.test/modules/ai-service#book")
        field = page.get_by_label("通用业务问题")
        field.wait_for()
        btn = page.get_by_role("button", name="MaxKB 试问")
        reply = page.locator("#voice-lab-result")
        assert btn.is_enabled()
        assert not page.get_by_role("button", name="保存新草稿").count()
        assert page.evaluate("document.documentElement.scrollWidth<=window.innerWidth")
        field.fill("请查询R00000000001")
        field.press("Enter")
        reply.get_by_text("请改为通用中文问题", exact=False).wait_for()
        assert not any(name == "labtry" for name, _ in requests)
        field.fill("家人可以代领吗？")
        field.press("Enter")
        reply.get_by_text(result["reply"]).wait_for()
        assert "命中 1 条" in reply.inner_text() and "51 毫秒" in reply.inner_text()
        posted = [d for name, d in requests if name == "labtry"]
        assert len(posted) == 1
        assert set(posted[0]) == {"request_id", "text", "published"}
        assert posted[0]["published"] == version and posted[0]["text"] == "家人可以代领吗？"
        result.update(reply="该问题需要工作人员确认。", action="handoff", hits=0, elapsed_ms=0)
        field.fill("报价是多少？")
        assert not reply.inner_text()
        btn.click()
        reply.get_by_text("建议转人工").wait_for()
        assert "命中 0 条" in reply.inner_text()
        result.update(published="b" * 32, reply="不应该显示的旧答复")
        btn.click()
        reply.get_by_text("发布版本已变更", exact=False).wait_for()
        assert result["reply"] not in reply.inner_text()
        responses["labtry"] = (403, {"ok": False, "message": "没有试问权限"})
        btn.click()
        reply.get_by_text("没有试问权限", exact=False).wait_for()
        assert {name for name, _ in requests} <= {"labtry", "signal", "status"}


def test_maxkb_preview_disabled_on_pause_disconnect_and_version_drift():
    with _voice_browser(width=1440, height=900) as (page, sample, requests, responses):
        version = "a" * 32
        sample["published"] = version
        lab = {"state": "paused", "version": version, "preview": False, "reason": "可用内存不足，AI 电话已暂停。"}
        sample["device"]["lab"] = lab
        page.clock.install()
        page.goto("https://console.test/modules/ai-service#book")
        btn = page.get_by_role("button", name="MaxKB 试问")
        btn.wait_for()
        assert btn.is_disabled()
        assert "内存不足" in page.locator("#voice-lab-note").inner_text()
        field = page.get_by_label("通用业务问题")

        def poll():
            with page.expect_response("**/ai-service/signal"):
                page.clock.fast_forward(2600)

        lab.update(state="ready", reason="", preview=False)
        poll()
        page.locator("#voice-lab-note").get_by_text("切换至试问模式", exact=False).wait_for()
        assert field.is_disabled()
        lab.update(preview=True, version="b" * 32)
        poll()
        page.locator("#voice-lab-note").get_by_text("版本不一致", exact=False).wait_for()
        assert btn.is_disabled()
        lab.update(version=version)
        poll()
        field.fill("代领需要哪些证件？")
        assert btn.is_enabled()
        # Mid-request polling reports busy for this same preview, then idle again.
        pending = []
        page.route("**/ai-service/labtry", lambda route: pending.append(route))
        with page.expect_request("**/ai-service/labtry"):
            field.press("Enter")
        lab.update(state="busy")
        poll()
        page.locator("#voice-lab-state").get_by_text("使用中").wait_for()
        assert page.get_by_role("button", name="检索中…").is_disabled()
        data = {"published": version, "reply": "出示凭证。", "action": "answer", "hits": 1, "elapsed_ms": 2800}
        pending[0].fulfill(json={"ok": True, "data": data})
        reply = page.locator("#voice-lab-result")
        reply.get_by_text(data["reply"]).wait_for()
        lab.update(state="ready")
        poll()
        page.locator("#voice-lab-state").get_by_text("已就绪").wait_for()
        assert btn.is_enabled() and len(pending) == 1
        responses["signal"] = (503, {"ok": False, "message": "工作站已离线"})
        poll()
        page.locator("#voice-lab-state").get_by_text("状态未知").wait_for()
        assert btn.is_disabled()
        assert not reply.inner_text()
        responses.pop("signal")
        poll()
        page.locator("#voice-lab-state").get_by_text("已就绪").wait_for()
        assert btn.is_enabled()
        assert all(name in {"signal", "status"} for name, _ in requests)
