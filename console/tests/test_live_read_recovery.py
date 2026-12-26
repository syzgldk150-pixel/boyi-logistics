"""Real browser reads, synthetic data only. Never submit a job to test recovery."""

from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse
from unittest.mock import Mock

import pytest

from console.navigation import NAVIGATION_BY_ROUTE
from console.services.agent_api import _share_read
from console.tests.test_manual_saved_print_flow import ORIGIN, app as app, browser as browser
from console.tests.test_monitoring_all_tab_browser import ITEMS, SNAPSHOT
from console.tests.test_spec_20261113_browser import render_automation, serve_static


def test_share_only_overlapping_identical_reads(monkeypatch):
    entered, release, waiting = Event(), Event(), Event()

    class ObservedFuture(Future):
        def result(self, timeout=None):
            waiting.set()
            return super().result(timeout)

    monkeypatch.setattr("console.services.agent_api.Future", ObservedFuture)
    calls = []

    def read():
        calls.append("live")
        entered.set()
        assert release.wait(3)
        return {"items": []}

    with ThreadPoolExecutor(3) as pool:
        first = pool.submit(_share_read, ("1", "pending"), read, 3)
        assert entered.wait(3)
        second = pool.submit(_share_read, ("1", "pending"), read, 3)
        assert waiting.wait(3)
        assert _share_read(("2", "pending"), lambda: {"other": True}, 3) == {"other": True}
        release.set()
        a, b = first.result(), second.result()
        assert a == b and a["items"] is not b["items"]
    assert calls == ["live"]
    assert _share_read(("1", "pending"), lambda: {"new": True}, 1) == {"new": True}


def test_automation_shell_does_no_database_or_catalog_work_and_errors_are_distinct(app):
    handler = SimpleNamespace(headers={"Accept": "text/html"}, command="GET", current_admin_user=None)
    app._load_automation_plugin_catalog = Mock()
    app._send_json = Mock()
    app._render_automations(handler, {})
    cold = app._send_html.call_args.args[1]
    assert "data-automation-loading" in cold
    loader = (Path(__file__).resolve().parents[1] / "static" / "automation_loading.js").read_text(encoding="utf-8")
    assert "</script" not in loader.lower()
    assert cold.count(f"<script data-initial-list>{loader}</script>") == 1
    assert cold.index("data-initial-list") < cold.index('rel="stylesheet"')
    assert "/static/automation_loading.js" not in cold
    handler.headers["X-Requested-With"] = "ConsolePartialNavigation"
    app._render_automations(handler, {})
    partial = app._send_html.call_args.args[1]
    assert 'src="/static/automation_loading.js?' in partial and "data-initial-list" not in partial
    handler.headers.pop("X-Requested-With")
    for page in ("automations", "automation_accounts", "customer_service"):
        shell = app.template_env.get_template("automation_loading.html").render(
            app_title="离线测试", settings={}, current_extension_page=lambda: page,
        )
        assert "data-page-extensions" not in shell
        assert "/static/page_extensions.js" not in shell
    app.repository.list_scheduled_tasks.assert_not_called()
    app._load_automation_plugin_catalog.assert_not_called()
    handler.headers["X-Boyi-Automation-List"] = "1"
    app.repository.list_scheduled_tasks.side_effect = RuntimeError()
    app._render_automations(handler, {})
    assert app._send_json.call_args.args[2]["error_code"] == "SCHEDULE_DB_UNAVAILABLE"
    app.repository.list_scheduled_tasks.side_effect = None
    app.repository.list_scheduled_tasks.return_value = []
    app._load_automation_plugin_catalog.return_value = ([], [], [], frozenset(), "目录失败", False)
    app._render_automations(handler, {})
    assert app._send_json.call_args.args[2]["error_code"] == "CATALOG_UNAVAILABLE"
    assert app._send_json.call_args.args[2]["retryable"]
    from console.services.automation_projects import AUTOMATION_CATALOG_CHANGED

    def changed(*args, **kwargs):
        handler.catalog_http_status = changed.status
        return ([], [], [], frozenset(), AUTOMATION_CATALOG_CHANGED, False)

    app._load_automation_plugin_catalog.side_effect = changed
    for upstream, expected in ((200, 503), (403, 403), (401, 401)):
        changed.status = upstream
        app._render_automations(handler, {})
        _, status, result = app._send_json.call_args.args
        assert status == expected
        assert result["retryable"] is (expected == 503)
        assert result["error_code"] == ("CATALOG_CHANGED" if expected == 503 else "CATALOG_ACCESS_DENIED")


@pytest.mark.parametrize("partial", [True, False])
def test_catalog_recovers_in_place_without_zero_or_writes(app, browser, partial):
    headers = {"Accept": "text/html"}
    if partial:
        headers["X-Requested-With"] = "ConsolePartialNavigation"
    app._render_automations(SimpleNamespace(headers=headers, command="GET", current_admin_user=None), {})
    shell = app._send_html.call_args.args[1]
    ready = render_automation(app, [])
    reads, writes, errors = [], [], []

    def serve(route):
        url = urlparse(route.request.url)
        if route.request.method != "GET":
            writes.append(url.path)
            route.abort()
        elif url.path == "/automations":
            if not route.request.headers.get("x-boyi-automation-list"):
                route.fulfill(content_type="text/html", body=shell)
            else:
                reads.append(url.query)
                if len(reads) == 1:
                    route.fulfill(status=502, json={"ok": False, "message": "目录超时。", "retryable": True})
                else:
                    route.fulfill(content_type="text/html", body=ready)
        elif not serve_static(route, url):
            route.fulfill(status=404, body="")

    with browser.new_context(viewport={"width": 390, "height": 844}) as context:
        page = context.new_page()
        page.set_default_timeout(6500)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        context.route("**/*", serve)
        page.add_init_script("""
            const original = window.fetch;
            window.fetch = async (url, options) => {
              if (String(url).includes('/static/extensions.js')) {
                await new Promise(resolve => { window.releaseScript = resolve; });
              }
              return original.call(window, url, options);
            };
        """)
        page.goto(ORIGIN + "/automations?open_task=quote_demo")
        page.locator("[data-list-retry]").wait_for()
        assert page.locator("[data-list-retry]").bounding_box()["height"] >= 44
        assert "暂时无法获取自动化任务" in page.inner_text("body")
        assert "暂无自动化任务" not in page.inner_text("body")
        assert not page.locator("[data-total-count]").count()
        page.wait_for_function("typeof window.releaseScript === 'function'")
        # The script can already be in flight during the failed catalog GET.
        page.locator(".auto-page[inert]").wait_for(state="attached")
        assert page.locator(".auto-page[inert]").count() == 1
        page.evaluate("window.releaseScript()")
        page.locator(".auto-page:not([inert])").wait_for(state="attached")
        assert page.inner_text("[data-total-count]") == "2"
        assert reads == ["open_task=quote_demo"] * 2
        assert not writes and not errors


@pytest.mark.parametrize("status", [401, 403, 502])
def test_failure_clears_previous_numbers_and_only_transient_reads_retry(app, browser, status):
    html = app.template_env.get_template("portal.html").render(
        app_title="离线验收", settings={}, navigation_for_user=lambda: [NAVIGATION_BY_ROUTE["/modules/customer-service"]],
    )
    requests, errors = [], []
    reads = 0

    def serve(route):
        nonlocal reads
        url = urlparse(route.request.url)
        requests.append((route.request.method, url.path))
        if url.path == "/":
            route.fulfill(content_type="text/html", body=html)
        elif url.path == "/monitoring/summary":
            reads += 1
            assert parse_qs(url.query)["force"] == ["1"]
            if reads == 2:
                route.fulfill(status=status, json={"ok": False})
            else:
                route.fulfill(json=SNAPSHOT)
        elif url.path == "/monitoring/items":
            params = parse_qs(url.query)
            assert params["force"] == ["1"]
            route.fulfill(json={"ok": True, "items": ITEMS[params["category_id"][0]]})
        elif not serve_static(route, url):
            route.fulfill(status=404, body="")

    with browser.new_context() as context:
        page = context.new_page()
        page.set_default_timeout(5500)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        context.route("**/*", serve)
        page.goto(ORIGIN)
        page.locator("[data-monitoring-items] li").first.wait_for()
        count = page.locator("[data-monitoring-todo-count]")
        assert count.inner_text() == "2"
        assert page.locator(".overview-todo-btn").get_attribute("href") == "/modules/customer-service"
        page.locator("[data-monitoring-refresh]").click()
        page.locator("[data-monitoring-agent-status]").wait_for()
        assert count.inner_text() == "—"
        assert "3 条待办" not in page.inner_text("[data-monitoring-systems]")
        assert not page.locator("[data-monitoring-items] li").count()
        if status == 502:
            page.locator("[data-monitoring-items] li").first.wait_for()
            assert count.inner_text() == "2"
            assert reads == 3
        else:
            page.wait_for_timeout(2300)
            assert reads == 2
        assert ("GET", "/customer-service/pending-summary") not in requests
        assert ("GET", "/monitoring/stream") not in requests
        assert not errors
        assert all(method == "GET" for method, _ in requests)


def test_slow_reads_timeout_backoff_and_obsolete_tab_result(browser):
    """Virtual browser time verifies long waits without sleeping in CI."""
    with browser.new_context() as context:
        page = context.new_page()
        page.clock.install(time="2026-01-01T00:00:00Z")
        page.clock.pause_at("2026-01-01T00:00:01Z")
        page.set_content('<main class="main-content"><div id="test"></div></main>')
        page.add_script_tag(path=str(Path(__file__).resolve().parents[1] / "static" / "live_read.js"))
        page.evaluate("""() => {
          window.events = [];
          window.reads = [];
          const reader = BoyiLiveRead.create(document.querySelector('#test'), {
            read: signal => new Promise((resolve, reject) => {
              window.reads.push({ resolve, reject, signal });
              // Simulate a late response from the old tab ignoring cancellation.
              if (window.reads.length !== 4) signal.addEventListener('abort', () => reject(new Error()));
            }),
            success: value => events.push(value),
            slow: text => events.push('slow'),
            error: err => events.push(err.status),
          });
          window.reloadRead = reader.load;
          reader.load();
          reader.load();
        }""")
        assert page.evaluate("reads.length") == 1
        page.clock.fast_forward(3000)
        page.evaluate("reads[0].resolve('3s')")
        page.evaluate("void reloadRead()")
        page.clock.fast_forward(8000)
        assert page.evaluate("events") == ["3s", "slow"]
        page.clock.fast_forward(7000)
        page.evaluate("reads[1].resolve('15s')")
        page.evaluate("void reloadRead()")
        page.clock.fast_forward(55000)
        assert page.evaluate("events") == ["3s", "slow", "15s", "slow", 504]
        page.clock.fast_forward(2000)
        assert page.evaluate("reads.length") == 4
        page.evaluate("document.querySelector('main').hidden = true")
        page.clock.fast_forward(90000)
        assert page.evaluate("reads.length === 4 && reads[3].signal.aborted")
        page.evaluate("document.querySelector('main').hidden = false")
        page.evaluate("reads[4].resolve('latest')")
        page.evaluate("reads[3].resolve('old')")
        assert page.evaluate("events.slice(-1)") == ["latest"]
        page.evaluate("void reloadRead()")
        for index, delay in enumerate((2000, 5000, 15000, 60000), start=5):
            page.evaluate("(n) => reads[n].reject(BoyiLiveRead.failure(502))", index)
            page.clock.fast_forward(delay - 1)
            assert page.evaluate("reads.length") == index + 1
            page.clock.fast_forward(1)
            assert page.evaluate("reads.length") == index + 2


def test_partial_source_preserves_current_rows_and_marks_total_unknown(app, browser):
    body = app.template_env.get_template("portal.html").render(app_title="离线验收", settings={})
    state = {**SNAPSHOT, "systems": [
        SNAPSHOT["systems"][0],
        {**SNAPSHOT["systems"][1], "status": "error", "message": "融辉暂不可用"},
    ]}
    items = []

    def serve(route):
        url = urlparse(route.request.url)
        if url.path == "/":
            route.fulfill(content_type="text/html", body=body)
        elif url.path == "/monitoring/summary":
            route.fulfill(json=state)
        elif url.path == "/monitoring/items":
            key = parse_qs(url.query)["category_id"][0]
            items.append(key)
            route.fulfill(json={"ok": True, "items": ITEMS[key]})
        elif not serve_static(route, url):
            route.fulfill(status=404, body="")

    with browser.new_context() as context:
        context.route("**/*", serve)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.goto(ORIGIN)
        page.locator("[data-monitoring-items] li").nth(1).wait_for()
        assert items == ["yunda:problems"]
        assert "—" in page.inner_text("[data-monitoring-systems]")
        assert "融辉暂不可用" in page.inner_text("[data-monitoring-source-alert]")


def test_problem_total_includes_older_rows_and_ignores_duplicate_pages(app, browser):
    body = app.template_env.get_template("portal.html").render(
        app_title="离线验收", settings={}, navigation_for_user=lambda: [NAVIGATION_BY_ROUTE["/modules/customer-service"]],
    )
    older = {"id": "r2", "title": "七天前仍未回复", "occurred_at": "2025-12-26 10:00:00"}
    ronghui = SNAPSHOT["systems"][1]
    snapshot = {**SNAPSHOT, "systems": [SNAPSHOT["systems"][0], {
        **ronghui, "categories": [
            {**item, "count": 1} if item["category_id"] == "ronghui:problems" else item
            for item in ronghui["categories"]
        ],
    }]}

    def serve(route):
        url = urlparse(route.request.url)
        if url.path == "/":
            route.fulfill(content_type="text/html", body=body)
        elif url.path == "/monitoring/summary":
            route.fulfill(json=snapshot)
        elif url.path == "/monitoring/items":
            params = parse_qs(url.query)
            key = params["category_id"][0]
            if key == "ronghui:problems":
                route.fulfill(json={"ok": True, "items": [older], "has_more": params["page"] == ["1"]})
            else:
                route.fulfill(json={"ok": True, "items": ITEMS[key]})
        elif not serve_static(route, url):
            route.fulfill(status=404, body="")

    with browser.new_context() as context:
        context.route("**/*", serve)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.goto(ORIGIN)
        rows = page.locator("[data-monitoring-items] .monitor-item-title")
        rows.nth(3).wait_for()
        assert page.inner_text("[data-monitoring-systems]") == "共 4 条待办"
        assert page.inner_text("[data-monitoring-todo-count]") == "3"
        assert rows.all_inner_texts()[-1] == older["title"]
        page.click('[data-monitoring-metric="problems"]')
        page.click("[data-monitoring-more]")
        page.locator("[data-monitoring-more]").wait_for(state="hidden")
        assert rows.all_inner_texts() == ["合成问题乙", "合成问题甲", older["title"]]
        page.click('[data-monitoring-source-switch] [data-source="ronghui"]')
        rows.nth(1).wait_for(state="detached")
        assert rows.all_inner_texts() == [older["title"]]


@pytest.mark.parametrize("readable", [False, True])
def test_enable_checks_live_version_and_never_replays_a_conflict(browser, readable):
    html = """<main class="main-content"><article data-automation-task-row data-task-id="sample">
      <button data-run-now data-run-mode="start">执行</button>
      <section data-extension-instance data-automation-id="sample" data-record-version="1">
      <button data-extension-action="enable">启用</button><p data-extension-feedback></p>
      </section></article></main>"""
    calls = []

    def serve(route):
        req = route.request
        if req.resource_type == "document":
            return route.fulfill(content_type="text/html", body=html)
        if req.method == "GET":
            assert req.headers.get("x-boyi-automation-list") == "1"
            calls.append("read")
            return route.fulfill(status=200 if readable else 502, content_type="text/html",
                                 body=html.replace('version="1"', 'version="2"'))
        assert req.method == "POST" and urlparse(req.url).path.endswith("/sample/enable")
        calls.append(req.post_data_json["expected_record_version"])
        return route.fulfill(status=409, json={"ok": False, "error": {"code": "PLUGIN_INSTANCE_VERSION_CONFLICT"}})

    with browser.new_context() as context:
        context.route("**/*", serve)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.goto(ORIGIN + "/automations")
        page.evaluate("window.ConsoleUI = {pageRequest: () => window.fetch.bind(window)}")
        script = Path(__file__).resolve().parents[1] / "static" / "extensions.js"
        page.add_script_tag(path=script)
        page.add_script_tag(path=script)
        page.locator("[data-extension-action]").click()
        page.locator('[data-extension-feedback][data-kind="error"]').wait_for()
        assert page.locator("[data-run-now]").is_disabled()
        assert calls == (["read", 2] if readable else ["read"])
