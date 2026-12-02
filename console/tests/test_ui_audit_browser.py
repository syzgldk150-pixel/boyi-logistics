"""全站界面检查工具本身的回归（2026-12-02）：在 Chromium 里对一张故意写坏的页面跑 axe 与反模式检查，
每种问题都要被认出来，正常写法（中性灰分隔线、整行底色选中、按钮进行中保持原色）不能误报。"""
from pathlib import Path

import pytest

from console.tests.ui_audit import plugin

PAGE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>检查样例</title>
<style>
  body { font: 13px sans-serif; margin: 0; }
  .stripe { border-left: 3px solid #be1b22; padding: 12px; }
  .row { position: relative; padding: 12px; height: 40px; }
  .row::before { content: ""; position: absolute; left: 0; top: 8px; width: 3px; height: 30px; background: #be1b22; }
  .ok-row { background: #f1f2f4; padding: 12px; border-left: 1px solid #e7e9ed; }
  .busy { opacity: .5; }
  .grad { background: linear-gradient(90deg, #be1b22, #2c5aa8); -webkit-background-clip: text; background-clip: text; color: transparent; }
  .tiny { font-size: 10px; }
  .move { transition: all .2s ease; }
  .wide { width: 2000px; }
</style></head><body><main>
  <h1>样例</h1>
  <div class="stripe">左侧彩色竖条的提示</div>
  <div class="row">选中行带红色竖条</div>
  <div class="ok-row">整行底色的选中行</div>
  <section class="busy" aria-busy="true"><p>刷新中被变灰的数据 12345</p></section>
  <p class="grad">渐变文字标题</p>
  <p class="tiny">很小的说明文字</p>
  <button class="move" type="button">动一动</button>
  <img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=">
  <div class="wide">撑出屏幕</div>
</main></body></html>"""


@pytest.fixture(scope="module")
def browser():
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as runtime:
        if not Path(runtime.chromium.executable_path).is_file():
            pytest.skip("Chromium is required for UI audit regressions")
        with runtime.chromium.launch() as instance:
            yield instance


def test_audit_scripts_find_each_problem(browser):
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    with context:
        page.set_content(PAGE)
        page.evaluate(plugin.NATIVE_RECORDER)
        page.evaluate("() => window.confirm('确定删除？')")  # 没有 dialog 监听时 Playwright 自动关掉
        page.evaluate(plugin.AXE_PATH.read_text(encoding="utf-8"))
        violations = {item["id"] for item in page.evaluate(plugin.AXE_RUN, plugin.AXE_TAGS)}
        result = page.evaluate(plugin.ANTIPATTERNS_PATH.read_text(encoding="utf-8"))

    assert "image-alt" in violations
    rules = {}
    for item in result["findings"]:
        rules.setdefault(item["rule"], []).append(item)
    stripes = {item["selector"].split(" > ")[-1] for item in rules["side-stripe"]}
    assert stripes == {"div.stripe", "div.row"}, rules["side-stripe"]
    assert any("变淡" in item["detail"] for item in rules["dimmed-content"])
    assert {"gradient-text", "tiny-text", "transition-all", "page-overflow", "native-dialog"} <= set(rules)
    assert not any("ok-row" in item["selector"] for items in rules.values() for item in items)
