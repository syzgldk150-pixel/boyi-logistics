import io
import json
import sys
import types
import unittest
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace


CONSOLE_DIR = Path(__file__).resolve().parents[1]
if str(CONSOLE_DIR) not in sys.path:
    sys.path.insert(0, str(CONSOLE_DIR))

from app import LocalDocFlowApp  # noqa: E402


class _JsonHandler:
    pass


class _StreamHandler:
    def __init__(self):
        self.status = None
        self.headers = []
        self.wfile = io.BytesIO()

    def send_response(self, status):
        self.status = status

    def send_header(self, name, value):
        self.headers.append((name, value))

    def end_headers(self):
        self.headers.append(("__end__", ""))


class _PortalTemplateEnv:
    def __init__(self):
        self.context = None

    def get_template(self, name):
        if name != "portal.html":
            raise AssertionError(f"unexpected template: {name}")
        env = self

        class _Template:
            def render(self, **context):
                env.context = context
                return "portal"

        return _Template()


class MonitoringConsoleTests(unittest.TestCase):
    def _build_app(self, agent_payload=None):
        app = LocalDocFlowApp.__new__(LocalDocFlowApp)
        app.settings = SimpleNamespace(agent_base_url="http://agent.test", agent_timeout_seconds=30)
        app._agent_calls = []
        app._agent_payload = agent_payload or {
            "ok": True,
            "updated_at": "2026-05-28 13:30:00",
            "poll_interval_sec": 60,
            "totals": {"total_pending": 7, "yunda_pending": 7, "ronghui_pending": 0, "exception_pending": 7},
            "systems": [],
        }

        def agent_request(self, method, endpoint, *, payload=None, timeout=None):
            self._agent_calls.append({"method": method, "endpoint": endpoint, "payload": payload, "timeout": timeout})
            return {"ok": True, "status": 200, "data": self._agent_payload}

        def capture_json(self, handler, status, payload):
            self.sent_status = status
            self.sent_payload = payload

        app._agent_request = types.MethodType(agent_request, app)
        app._send_json = types.MethodType(capture_json, app)
        return app

    def test_summary_proxies_agent_snapshot(self):
        app = self._build_app()

        app._handle_monitoring_summary(_JsonHandler(), {"systems": ["yunda,ronghui"], "force": ["1"]})

        self.assertEqual(HTTPStatus.OK, app.sent_status)
        self.assertEqual(7, app.sent_payload["totals"]["total_pending"])
        self.assertEqual("/internal/v1/admin/monitoring/snapshot?systems=yunda%2Cronghui&force=1", app._agent_calls[0]["endpoint"])

    def test_only_fresh_forced_reads_can_request_pages(self):
        for force, cached, expected in (("0", "0", False), ("1", "1", False), ("1", "0", True)):
            app = self._build_app()
            app._handle_monitoring_summary(_JsonHandler(), {
                "force": [force], "prefer_cached": [cached], "first_pages": ["1"],
            })
            self.assertEqual(expected, "first_pages=1" in app._agent_calls[0]["endpoint"])

    def test_summary_passes_prefer_cached_to_agent(self):
        app = self._build_app(
            {
                "ok": True,
                "updated_at": "2026-05-28 13:30:00",
                "poll_interval_sec": 60,
                "cached": True,
                "stale": True,
                "refreshing": True,
                "cache_age_sec": 12,
                "totals": {"total_pending": 7, "yunda_pending": 7, "ronghui_pending": 0, "exception_pending": 7},
                "systems": [],
            }
        )

        app._handle_monitoring_summary(
            _JsonHandler(),
            {"systems": ["yunda,ronghui"], "force": ["1"], "prefer_cached": ["1"]},
        )

        self.assertEqual(HTTPStatus.OK, app.sent_status)
        self.assertTrue(app.sent_payload["refreshing"])
        self.assertEqual(
            "/internal/v1/admin/monitoring/snapshot?systems=yunda%2Cronghui&force=1&prefer_cached=1",
            app._agent_calls[0]["endpoint"],
        )

    def test_daily_sign_proxies_agent_snapshot(self):
        app = self._build_app(
            {
                "ok": True,
                "status": "ok",
                "target_date": "2026-05-31",
                "updated_at": "2026-05-31 16:30:00",
                "poll_interval_sec": 60,
                "counts": {"unsigned_today": 3},
                "message": "飞书应签明细",
            }
        )

        app._handle_monitoring_daily_sign(_JsonHandler(), {"force": ["1"], "target_date": ["2026-05-31"]})

        self.assertEqual(HTTPStatus.OK, app.sent_status)
        self.assertEqual(3, app.sent_payload["counts"]["unsigned_today"])
        self.assertEqual(
            "/internal/v1/admin/monitoring/daily-sign?force=1&target_date=2026-05-31",
            app._agent_calls[0]["endpoint"],
        )

    def test_daily_sign_passes_prefer_cached_to_agent(self):
        app = self._build_app(
            {
                "ok": True,
                "status": "ok",
                "target_date": "2026-05-31",
                "updated_at": "2026-05-31 16:30:00",
                "poll_interval_sec": 60,
                "cached": True,
                "refreshing": True,
                "cache_age_sec": 8,
                "counts": {"unsigned_today": 3},
                "message": "飞书应签明细",
            }
        )

        app._handle_monitoring_daily_sign(
            _JsonHandler(),
            {"force": ["1"], "target_date": ["2026-05-31"], "prefer_cached": ["1"]},
        )

        self.assertEqual(HTTPStatus.OK, app.sent_status)
        self.assertTrue(app.sent_payload["refreshing"])
        self.assertEqual(
            "/internal/v1/admin/monitoring/daily-sign?force=1&target_date=2026-05-31&prefer_cached=1",
            app._agent_calls[0]["endpoint"],
        )

    def test_detail_link_get_proxies_agent_post(self):
        app = self._build_app(
            {
                "ok": True,
                "system": "yunda",
                "category_id": "yunda:001",
                "mode": "external",
                "embed_url": "",
                "open_url": "https://ky-client.yunda56.com/#/ifarme/ifarme/4768/%E9%97%AE%E9%A2%98%E4%BB%B6",
            }
        )

        app._handle_monitoring_detail_link(
            _JsonHandler(),
            {"system": ["yunda"], "category_id": ["yunda:001"], "resource_id": ["4768"], "title": ["问题件消息"]},
        )

        self.assertEqual(HTTPStatus.OK, app.sent_status)
        self.assertEqual("external", app.sent_payload["mode"])
        self.assertEqual("", app.sent_payload["embed_url"])
        self.assertEqual("POST", app._agent_calls[0]["method"])
        self.assertEqual("/internal/v1/admin/monitoring/detail-link", app._agent_calls[0]["endpoint"])
        self.assertEqual("yunda:001", app._agent_calls[0]["payload"]["category_id"])

    def test_stream_can_send_one_snapshot_event(self):
        app = self._build_app()
        handler = _StreamHandler()

        app._handle_monitoring_stream(handler, {"once": ["1"]})

        body = handler.wfile.getvalue().decode("utf-8")
        self.assertEqual(HTTPStatus.OK, handler.status)
        self.assertIn(("Content-Type", "text/event-stream; charset=utf-8"), handler.headers)
        self.assertIn("event: snapshot", body)
        self.assertIn('"total_pending": 7', body)

    def test_portal_render_skips_legacy_home_aggregations(self):
        app = LocalDocFlowApp.__new__(LocalDocFlowApp)
        app.settings = SimpleNamespace(app_title="Console")
        app.template_env = _PortalTemplateEnv()

        class _Repository:
            def list_documents(self, *args, **kwargs):
                raise AssertionError("list_documents should not be called for monitoring portal")

            def count_by_status(self):
                raise AssertionError("count_by_status should not be called for monitoring portal")

        class _TaskQueue:
            def snapshot(self):
                raise AssertionError("task queue snapshot should not be called for monitoring portal")

        app.repository = _Repository()
        app.task_queue = _TaskQueue()
        app._build_module_view_models = types.MethodType(
            lambda self, counts: (_ for _ in ()).throw(AssertionError("_build_module_view_models should not run")),
            app,
        )
        app._build_relationship_cards = types.MethodType(
            lambda self: (_ for _ in ()).throw(AssertionError("_build_relationship_cards should not run")),
            app,
        )

        def capture_html(self, handler, body):
            self.sent_body = body

        app._send_html = types.MethodType(capture_html, app)
        app._render_portal(_JsonHandler(), {})

        self.assertEqual("portal", app.sent_body)
        self.assertEqual("Console", app.template_env.context["app_title"])

    def test_portal_template_has_monitoring_realtime_hooks(self):
        template = (CONSOLE_DIR / "templates" / "portal.html").read_text(encoding="utf-8")
        script = (CONSOLE_DIR / "static" / "monitoring.js").read_text(encoding="utf-8")

        self.assertIn("data-monitoring-dashboard", template)
        self.assertIn('/static/monitoring.js?v=', template)
        self.assertNotIn("new EventSource(", script)
        self.assertIn("/monitoring/items?", script)
        self.assertNotIn("data-monitoring-daily-sign", template)
        self.assertNotIn("/monitoring/daily-sign", script)
        self.assertNotIn("今日应签未签", template)
        self.assertNotIn("飞书应签明细", template)
        self.assertNotIn("dailySign", script)
        self.assertNotIn("R13 实时未签明细", template)
        self.assertIn("AbortController", script)
        self.assertIn("addEventListener('click', (event)", script)
        self.assertIn("force=1&prefer_cached=0", script)
        self.assertIn("data-monitoring-agent-status", template)
        self.assertIn("renderSummaryUnavailable", script)
        self.assertIn("智能服务不可用", template)
        stylesheet = (CONSOLE_DIR / "static" / "style.css").read_text(encoding="utf-8")
        self.assertIn(".notice[hidden] { display: none !important; }", stylesheet)
        helper = (CONSOLE_DIR / "static" / "live_read.js").read_text(encoding="utf-8")
        self.assertIn("timeout = 55000", helper)
        self.assertIn("8000", helper)
        self.assertIn("fetchItemsJson", script)
        self.assertIn("signal: child.signal", script)
        self.assertNotIn(">--<", template)
        self.assertNotIn("catch(() => undefined)", script)

    def test_portal_shows_safe_message_text_and_explicit_source_state(self):
        template = (CONSOLE_DIR / "templates" / "portal.html").read_text(encoding="utf-8")
        script = (CONSOLE_DIR / "static" / "monitoring.js").read_text(encoding="utf-8")

        self.assertIn("data-monitoring-items-status", template)
        self.assertIn("data-monitoring-pagination", template)
        self.assertIn("monitor-item-content", template)
        self.assertIn("展开查看完整正文", script)
        self.assertIn("item.content", script)
        self.assertIn("item.source_label", script)
        self.assertIn("item.status_label", script)
        self.assertIn("item.occurred_at", script)
        self.assertIn("el.textContent = String(text)", script)
        self.assertNotIn("innerHTML", script)
        self.assertNotIn("<iframe", template)
        self.assertNotIn("/monitoring/detail-link", script)
        self.assertIn("url.protocol === 'https:'", script)
        self.assertIn("noopener noreferrer", script)
        self.assertIn("typeof value === 'number'", script)
        self.assertIn(" : '—'", script)
        self.assertIn("缓存已过期", script)
        self.assertNotIn("以下为上次取得的内容，尚未更新", script)

    def test_portal_pauses_background_refresh_and_preserves_selected_category(self):
        script = (CONSOLE_DIR / "static" / "monitoring.js").read_text(encoding="utf-8")

        helper = (CONSOLE_DIR / "static" / "live_read.js").read_text(encoding="utf-8")
        self.assertIn("visibilitychange", helper)
        self.assertIn("Boolean(pageRoot?.hidden)", script)
        self.assertIn("onPageCleanup", script)
        self.assertIn("active?.controller.abort()", helper)
        self.assertIn("clearTimeout(timer)", helper)
        self.assertIn("item.items_supported && item.count !== 0", script)  # merged list skips empty categories
        self.assertIn("itemsRequest?.key === key && !force", script)
        self.assertIn("seq !== itemsRequestSeq", script)
        self.assertIn("params.set('force', '1')", script)
        self.assertNotIn("resource_id:", script)
        self.assertNotIn("target_title:", script)

    def test_portal_template_does_not_render_live_status_pill(self):
        template = (CONSOLE_DIR / "templates" / "portal.html").read_text(encoding="utf-8")

        self.assertNotIn("monitor-status-row", template)
        self.assertNotIn("monitor-live", template)
        self.assertNotIn("data-monitoring-live", template)
        self.assertNotIn("setLive(", template)

    def test_portal_only_requests_message_data_on_load_refresh_and_restore(self):
        from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright is required for the monitoring request regression")
        env = Environment(loader=ChoiceLoader([
            DictLoader({"base.html": "{% block page_actions %}{% endblock %}"
                        "{% block content %}{% endblock %}{% block scripts %}{% endblock %}"}),
            FileSystemLoader(CONSOLE_DIR / "templates"),
        ]), autoescape=True)
        template = env.get_template("portal.html").render()
        script = (CONSOLE_DIR / "static" / "monitoring.js").read_text(encoding="utf-8")
        requests = []
        summary_requests = []
        ronghui_metric = "document.querySelector('[data-monitoring-metric=\"work\"] [data-monitoring-metric-value]').textContent"

        def respond(route):
            url = route.request.url
            requests.append(url)
            if url == "https://console.test/":
                route.fulfill(body=template, content_type="text/html; charset=utf-8")
            elif "/static/live_read.js?" in url:
                route.fulfill(path=CONSOLE_DIR / "static" / "live_read.js", content_type="application/javascript")
            elif "/static/monitoring.js?" in url:
                route.fulfill(body=script, content_type="application/javascript; charset=utf-8")
            elif "/monitoring/summary?" in url:
                summary_requests.append(url)
                route.fulfill(json={
                    "ok": True, "updated_at": f"sync-{len(summary_requests)}", "systems": [{
                        "system": "ronghui", "label": "融辉 TMS", "status": "ok", "categories": [
                            {"category_id": "ronghui:work_response", "title": "收到工单 · 待响应", "count": len(summary_requests),
                             "items_supported": False, "is_exception": True},
                            {"category_id": "ronghui:work_processing", "title": "收到工单 · 待处理", "count": 2,
                             "items_supported": False, "is_exception": True},
                        ],
                    }, {
                        "system": "yunda", "label": "韵达", "status": "ok", "categories": [
                            {"category_id": "yunda:work_orders", "title": "收到的待处理工单", "count": 0,
                             "items_supported": False, "is_exception": True},
                            {"category_id": "yunda:work_order_replies", "title": "工单催单待回复", "count": 1,
                             "items_supported": False, "is_exception": True},
                        ],
                    }],
                })
            else:
                route.fulfill(status=404, json={"ok": False})

        with sync_playwright() as playwright:
            if not Path(playwright.chromium.executable_path).is_file():
                self.skipTest("Chromium is required for the monitoring request regression")
            with playwright.chromium.launch() as browser:
                page = browser.new_page()
                page.route("**/*", respond)
                page.add_init_script("window.EventSource = undefined;")
                page.goto("https://console.test/")
                page.wait_for_function(f"{ronghui_metric} === '3'")
                # 2026-11-27: one 工单 card for both platforms; 韵达催单 is listed but never summed.
                self.assertEqual("融辉 3 · 韵达 0 · 催单 1", page.locator('[data-monitoring-metric="work"] [data-monitoring-metric-note]').text_content())
                self.assertEqual("—", page.locator('[data-monitoring-metric="problems"] [data-monitoring-metric-value]').text_content())
                self.assertEqual(["工单", "问题件", "投诉·仲裁", "调拨件", "公告"],
                                 page.locator(".monitor-metric > span").all_inner_texts())
                self.assertEqual(0, page.locator("[data-overview-pending-metric]").count())
                self.assertEqual(0, page.locator("[data-monitoring-daily-sign]").count())

                page.locator("[data-monitoring-refresh]").click()
                page.wait_for_function(f"{ronghui_metric} === '4'")
                self.assertIn("force=1", summary_requests[1])
                self.assertEqual(2, len(summary_requests))
                self.assertIn("prefer_cached=0", summary_requests[1])

                page.evaluate("dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))")
                page.wait_for_function(f"{ronghui_metric} === '5'")
                self.assertFalse(any("/monitoring/daily-sign" in url for url in requests), requests)
                self.assertFalse(any("pending-summary" in url or "overview_pending.js" in url for url in requests), requests)


if __name__ == "__main__":
    unittest.main()
