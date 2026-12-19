"""Authenticated account-backed pages may only expose actions after a good read."""
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlparse

import pytest

from console.tests.test_manual_saved_print_flow import ORIGIN, app as app, browser as browser
from console.tests.test_spec_20261113_browser import serve_static


PAGES = (
    ("/automation-accounts", "_render_automation_accounts", ".automation-account-page"),
    ("/modules/customer-service", "_render_customer_service", "[data-customer-service-workbench]"),
)


@pytest.mark.parametrize("route,method,selector", PAGES)
@pytest.mark.parametrize("response,status", (
    ({"ok": False, "status": 403}, 403),
    ({"ok": False, "status": 401}, 401),
    ({"ok": False, "status": 504}, 503),
    ({"ok": True, "data": {"accounts": [], "stale": True}}, 503),
    ({"ok": True, "data": {"accounts": ["bad"]}}, 503),
    ({"ok": True, "data": {}}, 503),
))
def test_slow_or_failed_directory_cannot_render_controls(app, route, method, selector, response, status):
    handler = SimpleNamespace(command="GET", headers={}, path=route)
    app._agent_request = Mock(return_value=response)
    app._send_json = Mock()
    render = getattr(app, method)
    render(handler, {})
    app._agent_request.assert_not_called()
    body = app._send_html.call_args.args[1]
    assert "data-directory-loading" in body and selector.strip(".[]") not in body
    handler.headers["X-Boyi-Account-Page"] = "1"
    render(handler, {})
    app._agent_request.assert_called_once()
    app._send_html.assert_called_once()
    assert app._send_json.call_args.args[1] == status
    assert app._send_json.call_args.args[2]["retryable"] == (status == 503)


@pytest.mark.parametrize("route,method,selector", PAGES)
def test_live_directory_page_binds_after_verified_read(app, browser, route, method, selector):
    handler = SimpleNamespace(command="GET", headers={}, path=route)
    app._agent_request = Mock(return_value={"ok": True, "data": {"accounts": [], "stale": False}})
    render = getattr(app, method)
    render(handler, {})
    shell = app._send_html.call_args.args[1]
    handler.headers["X-Boyi-Account-Page"] = "1"
    render(handler, {})
    ready = app._send_html.call_args.args[1]
    reads, errors = [], []

    def serve(request):
        url = urlparse(request.request.url)
        if url.path == route:
            assert request.request.method == "GET"
            live = request.request.headers.get("x-boyi-account-page") == "1"
            reads.append((live, url.query))
            request.fulfill(content_type="text/html", body=ready if live else shell)
        elif not serve_static(request, url):
            request.fulfill(status=403, json={"ok": False})

    with browser.new_context(viewport={"width": 667, "height": 375}) as context:
        context.route("**/*", serve)
        page = context.new_page()
        page.set_default_timeout(6500)
        page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
        page.add_init_script("""
          const original = window.fetch;
          window.fetch = async (url, options) => {
            if (new URL(url, location.href).pathname === location.pathname) {
              await new Promise(resolve => { window.completeRead = resolve; });
            }
            return original.call(window, url, options);
          };
        """)
        page.goto(ORIGIN + route + "?q=test")
        page.wait_for_function("typeof window.completeRead === 'function'")
        page.locator('[data-directory-loading][aria-busy="true"]').wait_for(state="visible")
        assert not page.locator('[data-list-retry]').is_visible()
        assert not page.locator('[data-list-login]').is_visible()
        assert not page.locator(selector).count()
        page.evaluate("completeRead()")
        page.wait_for_function("s => document.querySelector(s) && !document.querySelector(s).closest('[inert]')", arg=selector)
        assert reads == [(False, "q=test"), (True, "q=test")]
        if route == "/automation-accounts":
            page.locator(".automation-account-create-popover > summary").click()
            button = page.locator(".automation-account-create button[type=submit]")
            button.click(trial=True)
            assert button.evaluate("""button => {
                const rect = button.getBoundingClientRect();
                return button.contains(document.elementFromPoint(
                    rect.left + rect.width / 2, rect.top + rect.height / 2));
            }""")
        else:
            for part, title, text in (
                ("main", "cs-problem-body-title", "问题内容"),
                ("side", "cs-problem-meta-title", "关键信息"),
            ):
                region = page.locator(f".customer-service-problem-{part}")
                assert region.evaluate("node => node.tabIndex === 0")
                assert region.get_attribute("aria-labelledby") == title
                assert region.locator(f"#{title}").text_content() == text
        assert not errors


@pytest.mark.parametrize("status", [401, 403])
def test_live_directory_denied_never_offers_retry(app, browser, status):
    shell = app.template_env.get_template("automation_loading.html").render(
        app_title="测试", settings={}, directory_title="业务账号",
    )
    calls = []

    def serve(route):
        url = urlparse(route.request.url)
        if url.path == "/automation-accounts":
            if route.request.headers.get("x-boyi-account-page") == "1":
                calls.append(url.path)
                route.fulfill(status=status, json={"ok": False})
            else:
                route.fulfill(content_type="text/html", body=shell)
        elif not serve_static(route, url):
            route.abort()

    with browser.new_context(viewport={"width": 667, "height": 375}) as context:
        context.route("**/*", serve)
        page = context.new_page()
        page.goto(ORIGIN + "/automation-accounts")
        page.locator('[data-directory-loading][aria-busy="false"]').wait_for(timeout=5000)
        assert not page.locator("[data-list-retry]").is_visible()
        assert page.locator("[data-list-login]").is_visible() == (status == 401)
        assert not page.locator(".automation-account-page").count()
        assert calls == ["/automation-accounts"]
