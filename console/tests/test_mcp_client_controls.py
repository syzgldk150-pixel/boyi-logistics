"""Real Console MCP route and UI, with a synthetic signed Agent boundary."""
import io
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from console.routes import auth
from console.services.auth import AuthServiceMixin
from console.services.http_io import ConsoleHTTPIO
from console.services.mcp_client_tools import TITLES
from console.tests import test_console_pages_render as fixtures
from console.tests.test_manual_saved_print_flow import CONSOLE_DIR, ORIGIN, browser as browser
from shared.identity_routes import agent_permission, console_permission

USER = {"id": 1, "role": "super_admin", "username": "owner", "is_legacy_basic_auth": False, "access_permissions": []}
PATH = "/settings/accounts/mcp-clients"
API = "/internal/v1/admin/mcp-clients"
CHANGE = {"client_id": "dispatch-office", "version": "a" * 64, "action": "suspend"}
ITEM = {"client_id": CHANGE["client_id"], "account_id": 7, "person_id": 1, "platforms": ["best", "ronghui", "yunda"],
        "revision": 0, "version": CHANGE["version"], "tools": ["query_tracking", "request_route_quotes", "register_transport_order"],
        "write_tools": ["register_transport_order"], "changed_at": "2026-12-25 17:30",
        "expires_at": "2099-01-01 00:00", "suspended": False, "expired": False, "eligible": True}


def _invoke(call, user=USER):
    scope = fixtures.app_support._CURRENT_ADMIN_USER.set(user)
    try:
        return call()
    finally:
        fixtures.app_support._CURRENT_ADMIN_USER.reset(scope)


@pytest.mark.parametrize("case", ["success", "admin", "cross_origin", "forged", "stale", "unknown"])
def test_change_is_closed_and_signed(case):
    assert agent_permission("POST", API) == agent_permission("GET", API) == console_permission("POST", PATH) == "super_admin"
    app = fixtures._app()
    app._send_text, app._send_json, app._redirect_with_message = Mock(), Mock(), Mock()
    app._parse_urlencoded_form = ConsoleHTTPIO._parse_urlencoded_form.__get__(app)
    app._require_same_origin_write = AuthServiceMixin._require_same_origin_write.__get__(app)
    app._agent_request = Mock(return_value={"ok": case != "stale", "data": {
        "client_id": "other" if case == "unknown" else ITEM["client_id"], "suspended": True}})
    body = urlencode({**CHANGE, **({"actor_id": "2"} if case == "forged" else {})}).encode()
    user = {**USER, "role": "admin"} if case == "admin" else USER
    handler = SimpleNamespace(headers={"Host": "console.test", "Content-Length": str(len(body)),
                                       "Origin": "https://foreign.invalid" if case == "cross_origin" else ORIGIN},
                              rfile=io.BytesIO(body))
    assert _invoke(lambda: auth.handle_post(app, handler, PATH, PATH, {}), user)
    if case in {"admin", "forged", "cross_origin"}:
        app._agent_request.assert_not_called()
        assert (app._send_json if case == "cross_origin" else app._send_text).call_args.args[1] == (400 if case == "forged" else 403)
        return
    app._agent_request.assert_called_once_with("POST", API, payload=CHANGE, timeout=8)
    assert app._redirect_with_message.call_args.args[-1] == ("success" if case == "success" else "warning")


def test_status_is_explicit_when_private_service_unavailable_or_off():
    for response, label in (({"ok": False}, "暂时无法读取"), ({"ok": True, "data": {}}, "暂时无法读取"),
                            ({"ok": True, "data": {"configured": False, "clients": []}}, "入口当前未启用")):
        app = fixtures._app()
        app._agent_request = Mock(return_value=response)
        _invoke(lambda: auth.handle_get(app, object(), "/settings/accounts", "/settings/accounts", {}))
        assert label in app.sent_html and "合成员工甲" in app.sent_html and PATH not in app.sent_html


def test_client_authorization_table_and_explicit_change(browser):
    app = fixtures._app()
    projects = [{"plugin": "sync_scan_codes_v2", "instance": "outbound", "state": "package_changed"},
                {"plugin": "quote_prices_v2", "instance": "routes", "state": "matched"}]
    clients = [{**ITEM, "projects": projects}, {**ITEM, "client_id": "desk-2", "suspended": True, "tools": sorted(TITLES)},
               {**ITEM, "client_id": "desk-3", "suspended": True, "expired": True, "eligible": False}]
    app._agent_request = Mock(return_value={"ok": True, "data": {"configured": True, "clients": clients}})
    _invoke(lambda: auth.handle_get(app, object(), "/settings/accounts", "/settings/accounts", {}))
    app._agent_request.assert_called_once_with("GET", API, timeout=4)
    posts, errors, reads = [], [], []

    def serve(route):
        parsed = urlsplit(route.request.url)
        if parsed.netloc != "console.test":
            return route.abort()
        if parsed.path.startswith("/static/"):
            file = CONSOLE_DIR / parsed.path.lstrip("/")
            return route.fulfill(path=file) if file.is_file() else route.fulfill(status=404, body="")
        if parsed.path == "/settings/accounts":
            reads.append(parsed.path)
            return route.fulfill(content_type="text/html", body=app.sent_html)
        if parsed.path == PATH:
            posts.append({key: item[0] for key, item in parse_qs(route.request.post_data).items()})
            return route.fulfill(status=204)
        return route.fulfill(status=404, body="")

    with browser.new_context(viewport={"width": 1440, "height": 820}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", serve)
        page.goto(ORIGIN + "/settings/accounts#identity-mcp")
        section = page.locator("#identity-mcp")
        assert section.locator("tbody tr").count() == 3
        assert "合成员工甲" in section.inner_text() and "百世、融辉、韵达" in section.inner_text()
        assert not section.get_by_role("button", name="恢复 desk-3").count()
        section.get_by_role("button", name="查看 dispatch-office 的工具授权").click()
        details = page.locator("dialog[open]")
        assert "1 个插件待核对" in section.inner_text()
        assert section.get_by_role("button", name="3 项工具").count() == 2
        region = details.get_by_role("region", name="客户端授权明细")
        region.focus()
        assert region.evaluate("node => document.activeElement === node")
        assert details.locator("details[open]").count() == 1
        assert "融辉发件扫描" in details.inner_text() and "当前安装包不在授权范围内" in details.inner_text()
        assert "三平台报价" in details.inner_text() and "绑定匹配" in details.inner_text()
        assert "query_tracking" in details.inner_text() and "查询物流轨迹" in details.inner_text()
        assert "登记待人工开单的订单" in details.inner_text() and "2026-12-25 17:30" in details.inner_text()
        assert [s.strip() for s in details.locator("h3").all_inner_texts()] == ["可执行操作 1", "只读检查 2"]
        page.keyboard.press("Escape")
        with page.expect_response(lambda r: urlsplit(r.url).path == "/settings/accounts"):
            section.get_by_role("button", name="刷新列表").click()
        assert len(reads) == 2
        for width in (320, 390, 768, 1440):
            page.set_viewport_size({"width": width, "height": 760})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert section.locator(".identity-mcp-list").evaluate("el => el.scrollWidth <= el.clientWidth")
            if width < 800:
                assert section.locator("td button").evaluate_all(
                    "(buttons) => buttons.every(el => el.offsetHeight >= 44 && el.offsetWidth >= 44)")
            section.get_by_role("button", name="查看 desk-2 的工具授权").click()
            search = details.get_by_role("searchbox", name="搜索已授权工具")
            assert search.input_value() == "" and details.locator("li:visible").count() == len(TITLES)
            search.fill("  QUERY_TRACKING ")
            assert details.locator("li:visible").count() == 2
            assert details.locator("h3:visible").all_inner_texts() == ["只读检查 2"]
            search.fill("登记待人工开单")
            assert details.locator("h3:visible").all_inner_texts() == ["可执行操作 1"]
            search.fill("未授权示例")
            assert details.get_by_role("status").is_visible() and not details.locator("li:visible").count()
            details.get_by_role("button", name="关闭").click()
            section.get_by_role("button", name="查看 dispatch-office 的工具授权").click()
            assert details.evaluate("(dialog) => dialog.scrollWidth <= dialog.clientWidth")
            page.keyboard.press("Escape")
            section.get_by_role("button", name="恢复 desk-2").click()
            page.locator("dialog[open]").get_by_text("取消").click()
        assert not posts
        section.get_by_role("button", name="停用 dispatch-office").click()
        with page.expect_response("**" + PATH):
            page.locator("dialog[open]").get_by_text("确认停用").click()
        assert posts == [CHANGE] and not errors
