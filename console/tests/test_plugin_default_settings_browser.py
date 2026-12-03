"""插件简单设置页（2026-12-03 用户截图）：多账号用勾选列表而不是原生多选框，参数显示中文名，
保存时提交勾选的账号；必填账号一个没勾时不保存并提示。真实模板＋真实样式＋真实脚本，接口用假数据。"""
import json
from pathlib import Path

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

CONSOLE = Path(__file__).resolve().parents[1]

CONTEXT = {
    "settings": {
        "account_roles": [
            {"role": "accept_source", "label": "接单账号", "allowed_systems": ["ronghui"], "required": True,
             "binding_cardinality": "many", "collection": True},
        ],
        "account_bindings": {"accept_source": ["ref-b"]},
        "resource_bindings": {},
        "config": {},
        "project_configuration_version": 3,
        "default_config_fields": [
            {"path": "max_not_started_passes", "label": "登录失效几轮后提醒", "kind": "number", "enum": [],
             "required": False, "present": False, "value": None, "step": 1, "minimum": 1, "maximum": 20,
             "min_length": None, "max_length": None, "hint": "留空为 5"},
        ],
    },
    "account_catalog_available": True,
    "accounts": [
        {"account_ref": "ref-a", "name": "网点甲", "system": "ronghui", "status_label": "已登录"},
        {"account_ref": "ref-b", "name": "网点乙", "system": "ronghui", "status_label": "已登录"},
        {"account_ref": "ref-y", "name": "韵达号", "system": "yunda", "status_label": "已登录"},
    ],
}


@pytest.fixture(scope="module")
def browser():
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as runtime:
        if not Path(runtime.chromium.executable_path).is_file():
            pytest.skip("Chromium is required")
        with runtime.chromium.launch() as instance:
            yield instance


def _page_html():
    env = Environment(loader=ChoiceLoader([
        DictLoader({"base.html": "{% block content %}{% endblock %}"}),
        FileSystemLoader(CONSOLE / "templates"),
    ]), autoescape=True)
    body = env.get_template("automation_plugin_settings.html").render(
        automation_id="auto-1", bridge_session="session-1", instance_name="融辉代取件自动接单",
        plugin_version="1.0.1", settings_mode="default", configured=False,
        return_url="/automations", return_label="自动化",
    )
    css = (CONSOLE / "static" / "style.css").read_text(encoding="utf-8")
    script = (CONSOLE / "static" / "plugin_default_settings.js").read_text(encoding="utf-8")
    stub = """
      window.saved = [];
      window.ConsoleUI = {pageRequest: () => async (url, options) => {
        const body = JSON.parse(options.body);
        if (body.operation === 'save') window.saved.push(body.payload);
        return {ok: true, json: async () => ({ok: true, data: %s})};
      }};
      window.crypto.randomUUID = () => 'uuid-1';
    """ % json.dumps(CONTEXT, ensure_ascii=False)
    return (f"<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'><style>{css}</style></head>"
            f"<body><main class='main-content'>{body}</main><script>{stub}</script><script>{script}</script></body></html>")


def test_many_accounts_are_a_checkbox_list_and_save_the_checked_ones(browser):
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    with context:
        page.set_content(_page_html())
        page.wait_for_selector(".plugin-account-choice")
        assert page.locator("select[multiple]").count() == 0
        names = page.locator(".plugin-account-choice__name").all_text_contents()
        assert names == ["网点甲", "网点乙"]  # 只列允许的平台
        assert page.locator(".plugin-account-choice input:checked").count() == 1
        assert page.locator("label[for='plugin-config-max_not_started_passes']").text_content() == "登录失效几轮后提醒"
        box = page.locator(".plugin-account-choice").first.bounding_box()
        assert box["height"] >= 40
        appearance = page.locator(".plugin-account-choice input").first.evaluate("n => getComputedStyle(n).appearance")
        assert appearance == "auto"

        page.locator(".plugin-account-choice input").first.check()
        page.locator("button[type=submit]").click()
        page.wait_for_function("window.saved.length === 1")
        saved = page.evaluate("window.saved[0]")
        assert saved["account_bindings"] == {"accept_source": ["ref-a", "ref-b"]}

        for item in page.locator(".plugin-account-choice input").all():
            item.uncheck()
        page.locator("button[type=submit]").click()
        assert "请至少勾选一个“接单账号”" in page.locator("[data-settings-feedback]").text_content()
        assert page.evaluate("window.saved.length") == 1
