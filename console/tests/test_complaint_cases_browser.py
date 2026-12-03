"""投诉/仲裁页（2026-12-02）在 Chromium 里对合成的 Agent 回复运行：查询条件、列表、处理按钮与新增入口。"""
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from console.tests import test_handbook_console as handbook_console

CONSOLE_DIR = Path(__file__).resolve().parents[1]
ORIGIN = "https://console.test"

ITEMS = [
    {"id": "Y-ARB-1", "system": "yunda", "category_id": "yunda:arbitrations", "category_label": "仲裁",
     "title": "虚构申报 · 虚构类别", "content": "申报网点：虚构网点\n金额：6000", "occurred_at": "2026-12-01 09:00:00",
     "status_label": "退单,可继续申报", "status_tone": "danger", "large_amount": True, "waybill_no": "SYN-YD-1",
     "source_label": "韵达仲裁查询",
     "actions": {"platform": "yunda", "account_id": "yunda_default", "item": {"external_id": "Y-ARB-1"},
                 "specs": [{"kind": "arbitration", "operation": "cancel", "label": "撤销", "confirm": "确定撤销？"}]}},
    {"id": "R-C-1", "system": "ronghui", "category_id": "ronghui:complaints_against", "category_label": "被投诉",
     "title": "虚构投诉类型", "content": "虚构投诉内容", "occurred_at": "2026-11-30 10:00:00", "status_label": "投诉待审核",
     "waybill_no": "SYN-RH-1", "source_label": "示例站 · 被投诉",
     "actions": {"platform": "ronghui", "account_id": "ronghui_default", "item": {"external_id": "R-C-1"}, "specs": []}},
]


@pytest.fixture(scope="module")
def browser():
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as runtime:
        if not Path(runtime.chromium.executable_path).is_file():
            pytest.skip("Chromium is required for page regressions")
        with runtime.chromium.launch() as instance:
            yield instance


def _render():
    from console import app_support
    app, _ = handbook_console._ConsoleCase()._app(lambda *a: None)
    token = app_support._CURRENT_ADMIN_USER.set({"id": 1, "role": "super_admin", "is_legacy_basic_auth": False})
    try:
        app._render_complaint_cases(handbook_console._handler({}))
    finally:
        app_support._CURRENT_ADMIN_USER.reset(token)
    return app.sent_html


def test_lists_cases_with_the_same_actions_and_rejects_long_ranges(browser):
    html = _render()
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.set_default_timeout(5000)
    errors, queries, processed = [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("dialog", lambda dialog: dialog.accept())

    def serve(route):
        parsed = urlparse(route.request.url)
        if parsed.netloc != "console.test":
            return route.abort()
        if parsed.path == "/modules/customer-service/complaints":
            return route.fulfill(content_type="text/html", body=html)
        if parsed.path.startswith("/static/"):
            file = CONSOLE_DIR / parsed.path.lstrip("/")
            return route.fulfill(path=str(file)) if file.is_file() else route.fulfill(status=404, body="")
        if parsed.path == "/customer-service/complaints/cases":
            queries.append({key: values[0] for key, values in parse_qs(parsed.query, keep_blank_values=True).items()})
            body = {"ok": True, "items": ITEMS, "total": 2, "failures": ["融辉：大祥站账号：登录失效"], "updated_at": "2026-12-02 10:00",
                    "create_actions": [{"platform": "ronghui", "account_id": "ronghui_default", "label": "融辉申诉登记",
                                        "item": {"external_id": "new"}, "specs": [{"kind": "appeal", "operation": "create", "label": "新增", "fields": [{"name": "x", "label": "说明"}]}]}]}
            return route.fulfill(content_type="application/json", body=json.dumps(body, ensure_ascii=False))
        if parsed.path == "/customer-service/process":
            processed.append(json.loads(route.request.post_data or "{}"))
            return route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": {}}))
        return route.fulfill(status=404, body="")

    with context:
        page.route("**/*", serve)
        page.goto(f"{ORIGIN}/modules/customer-service/complaints")
        # 2026-12-03：打开页面不自动查询，先提示选好条件后点“查询”。
        page.wait_for_function("document.querySelector('.cc-table') !== null")
        page.wait_for_timeout(300)
        assert queries == [] and "点“查询”" in page.inner_text(".cc-table")
        page.click("[data-cc-query]")
        page.wait_for_selector(".cc-table tbody tr .cc-open")
        # 查询默认过去7天、只看未完结、全部类别。
        assert queries[0]["status"] == "open" and queries[0]["categories"] == "" and queries[0]["date_from"] <= queries[0]["date_to"]
        assert page.inner_text("[data-cc-total]") == "2"
        assert "罚款金额>5000" in page.inner_text(".cc-table")
        assert page.get_attribute(".cc-badge", "data-tone") == "danger"
        assert "登录失效" in page.inner_text("[data-cc-failures]")
        assert page.inner_text("[data-cc-create]") == "新增申诉"
        # 处理: the same original-page actions as the message-center card.
        page.click(".cc-open >> nth=0")
        page.click(".cc-detail .action-button")
        # 2026-12-02：确认用后台样式的确认框（撤销属危险操作，默认停在“取消”上）。
        assert page.inner_text(".bf-confirm .bf-confirm__text") == "确定撤销？"
        assert page.evaluate("document.activeElement.matches('[data-bf-cancel]')")
        page.click(".bf-confirm [data-bf-ok]")
        page.wait_for_function("document.querySelector('.cc-badge').textContent.startsWith('已')")
        assert processed and processed[0]["operation"] == "cancel" and processed[0]["platform"] == "yunda"
        page.click(".cc-open >> nth=1")
        assert "没有可做的操作" in page.inner_text(".cc-detail >> nth=1")
        # All states + keyword are passed through; ranges over 31 days are stopped before any query.
        page.select_option("[data-cc-status]", "all")
        page.fill("[data-cc-keyword]", "SYN-YD-1")
        page.click("[data-cc-query]")
        page.wait_for_function("document.querySelector('[data-cc-query]').disabled === false")
        assert queries[-1]["status"] == "all" and queries[-1]["keyword"] == "SYN-YD-1"
        count = len(queries)
        page.fill("[data-cc-start]", "2026-10-01")
        page.fill("[data-cc-end]", "2026-11-30")
        page.click("[data-cc-query]")
        assert "最多查询 31 天" in page.inner_text("[data-cc-date-error]")
        assert len(queries) == count
        assert not errors


def test_complaints_page_opens_in_its_own_tab():
    # 2026-12-02 线上问题：投诉/仲裁与问题件处理共用一个标签，侧栏点哪个都显示先打开的那页。
    shell = (CONSOLE_DIR / "static" / "console_ui.js").read_text(encoding="utf-8")
    sub_pages = shell.split("Sub-pages that open beside their module", 1)[1].split("return pathname;", 1)[0]
    assert '"/modules/customer-service/complaints"' in sub_pages
