"""后台全站界面检查（2026-12-02）：axe-core 无障碍检查 + 反模式检查，挂在现有测试上跑。

不设置 ``CONSOLE_UI_AUDIT_DIR`` 时本插件什么都不做。设置后：
1. 浏览器测试里每个页面在关闭前跑一遍 axe（WCAG 2.2 AA + best-practice）和 ``antipatterns.js``，
   同时记录页面报错和浏览器自带 confirm/alert/prompt 的调用；
2. 记下所有测试渲染过的整页模板（每个模板最多 2 份），测试结束后在电脑（1440）和手机（390）尺寸下
   逐一打开再查一遍（静态文件用本地文件，接口一律返回空数据，外部地址全部拦截）。
结果逐行写入 ``<目录>/audit.jsonl``，再用 ``python -m console.tests.ui_audit.report <目录>`` 汇总。

    CONSOLE_UI_AUDIT_DIR=/tmp/ui-audit PYTHONPATH=.:console/tests \\
        python -m pytest -q -p console.tests.ui_audit.plugin console/tests
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
CONSOLE_DIR = HERE.parents[1]
AXE_PATH = HERE / "vendor" / "axe-4.14.1.min.js"
AXE_LOCALE_PATH = HERE / "vendor" / "axe-4.14.1-zh_CN.json"  # axe-core 自带的中文说明
ANTIPATTERNS_PATH = HERE / "antipatterns.js"
AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"]
ORIGIN = "https://console.test"
# 2026-12-03 加 320 窄屏（DESIGN.md §10：320px 宽不得出现页面级横向滚动或操作不可达）。
VIEWPORTS = (("电脑", {"width": 1440, "height": 900}, False), ("手机", {"width": 390, "height": 844}, True),
             ("手机窄屏", {"width": 320, "height": 640}, True))

# 记录浏览器自带弹窗的调用，照常交给原函数（测试里的 dialog 处理不受影响）。
NATIVE_RECORDER = """(() => {
  if (window.__uiAuditNative) return;
  window.__uiAuditNative = [];
  for (const kind of ["confirm", "alert", "prompt"]) {
    const original = window[kind];
    window[kind] = function (message, ...rest) {
      window.__uiAuditNative.push({ kind, message: String(message ?? "").slice(0, 60) });
      return original.call(window, message, ...rest);
    };
  }
})();"""
# 对话框默认关着，整页检查看不到里面（2026-12-03 安装扩展的确认框因此漏检）：逐个打开，把里面隐藏的步骤也展开，
# 查完原样收回。返回打开了的对话框名称；打不开的跳过。
DIALOG_OPEN = """(index) => {
  const dialog = [...document.querySelectorAll("dialog")].filter((node) => !node.closest("template"))[index];
  if (!dialog) return null;
  if (dialog.open) return { skipped: true };
  try { dialog.showModal(); } catch (error) { try { dialog.show(); } catch (again) { return { skipped: true }; } }
  // A dialog in an inactive tab (e.g. address parsing in manual entry)
  // still has zero dimensions after showModal() until its parents are visible.
  for (let node = dialog; node; node = node.parentElement) {
    if (!node.hasAttribute("hidden")) continue;
    node.setAttribute("data-ui-audit-parent-hidden", node.getAttribute("hidden"));
    node.removeAttribute("hidden");
  }
  const hidden = [...dialog.querySelectorAll("[hidden]")];
  hidden.forEach((node) => { node.hidden = false; node.setAttribute("data-ui-audit-unhidden", ""); });
  dialog.setAttribute("data-ui-audit-open", "");
  const heading = dialog.querySelector("h1, h2, h3, [id$='title']");
  const name = (dialog.getAttribute("aria-label") || heading?.textContent || dialog.className || "对话框").trim().replace(/\\s+/g, " ").slice(0, 30);
  return { skipped: false, name };
}"""
DIALOG_CLOSE = """() => {
  const dialog = document.querySelector("[data-ui-audit-open]");
  if (!dialog) return;
  dialog.querySelectorAll("[data-ui-audit-unhidden]").forEach((node) => { node.hidden = true; node.removeAttribute("data-ui-audit-unhidden"); });
  dialog.removeAttribute("data-ui-audit-open");
  dialog.close();
  for (let node = dialog; node; node = node.parentElement) {
    if (!node.hasAttribute("data-ui-audit-parent-hidden")) continue;
    node.setAttribute("hidden", node.getAttribute("data-ui-audit-parent-hidden"));
    node.removeAttribute("data-ui-audit-parent-hidden");
  }
}"""
# 等有限时长的动画播完（最多 0.8 秒），免得把进出场途中的半透明当成问题。
SETTLE = """() => Promise.race([
  Promise.all(document.getAnimations()
    .filter((animation) => animation.effect?.getComputedTiming?.().iterations !== Infinity)
    .map((animation) => animation.finished.catch(() => null))),
  new Promise((resolve) => setTimeout(resolve, 800)),
])"""
AXE_RUN = """async (tags, scope) => {
  const result = await axe.run(scope ? document.querySelector(scope) : document, { runOnly: { type: "tag", values: tags }, resultTypes: ["violations"], iframes: false });
  return result.violations.map((violation) => ({
    id: violation.id, impact: violation.impact, help: violation.help, count: violation.nodes.length,
    nodes: violation.nodes.slice(0, 8).map((node) => ({
      target: node.target.join(" "), html: node.html.slice(0, 160), summary: (node.failureSummary || "").slice(0, 240),
    })),
  }));
}"""
AXE_RUN_SCOPED = "async ([tags, scope]) => (" + AXE_RUN + ")(tags, scope)"



class _State:
    def __init__(self, out_dir: Path) -> None:
        self.out_dir = out_dir
        self.out_file = out_dir / "audit.jsonl"
        self.errors: dict[int, list[str]] = {}
        self.audited: set[int] = set()
        self.captures: dict[str, list[dict]] = {}
        self.axe_source = AXE_PATH.read_text(encoding="utf-8")
        self.axe_locale = json.loads(AXE_LOCALE_PATH.read_text(encoding="utf-8"))
        self.antipatterns = ANTIPATTERNS_PATH.read_text(encoding="utf-8")

    def write(self, record: dict) -> None:
        with self.out_file.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def log(self, message: str) -> None:
        with (self.out_dir / "audit-errors.log").open("a", encoding="utf-8") as handle:
            handle.write(message + "\n")


_STATE: _State | None = None


def _key(page) -> int:
    return id(getattr(page, "_impl_obj", page))


def _test_id() -> str:
    return os.environ.get("PYTEST_CURRENT_TEST", "").split(" ")[0].replace("console/tests/", "")


def audit_page(page, *, source: str, label: str) -> None:
    """对一个打开着的页面跑 axe 与反模式检查；检查本身出错只记日志，不影响测试。"""
    state = _STATE
    if state is None or page.is_closed() or _key(page) in state.audited:
        return
    state.audited.add(_key(page))
    url = page.url
    if not url.startswith("http"):
        return
    try:
        page.evaluate(SETTLE)
        if not page.evaluate("() => Boolean(window.axe)"):
            page.evaluate(state.axe_source)
            page.evaluate("(locale) => axe.configure({ locale })", state.axe_locale)
        violations = page.evaluate(AXE_RUN, AXE_TAGS)
        patterns = page.evaluate(state.antipatterns)
        title = page.title()
        # 后台自己的页面都引用 style.css；测试里造的第三方/替身页面不算，汇总时排除。
        console_page = page.evaluate("() => Boolean(document.querySelector('link[href*=\"/static/style.css\"]'))")
    except Exception as error:  # noqa: BLE001 - 检查失败不能让被测用例失败
        state.log(f"{label} {url}: {type(error).__name__}: {str(error)[:300]}")
        return
    state.write({
        "source": source, "label": label, "url": url, "path": urlparse(url).path, "title": title, "console_page": console_page,
        "violations": violations, "errors": state.errors.get(_key(page), [])[:8], **patterns,
    })
    _audit_dialogs(page, source=source, label=label, url=url, title=title, console_page=console_page)


def _audit_dialogs(page, *, source: str, label: str, url: str, title: str, console_page: bool) -> None:
    """页面里关着的对话框逐个打开检查，每个对话框一条记录（来源后加“·对话框”）。"""
    state = _STATE
    for index in range(40):
        try:
            opened = page.evaluate(DIALOG_OPEN, index)
            if opened is None:
                return
            if opened["skipped"]:
                continue
            page.evaluate(SETTLE)
            violations = page.evaluate(AXE_RUN_SCOPED, [AXE_TAGS, "[data-ui-audit-open]"])
            patterns = page.evaluate(state.antipatterns, "[data-ui-audit-open]")
            page.evaluate(DIALOG_CLOSE)
        except Exception as error:  # noqa: BLE001 - 检查失败不能让被测用例失败
            state.log(f"{label} {url} 对话框 {index}: {type(error).__name__}: {str(error)[:300]}")
            return
        state.write({
            "source": f"{source}·对话框", "label": f"{label}·{opened['name']}", "url": url, "path": urlparse(url).path,
            "title": title, "console_page": console_page, "violations": violations, "errors": [], **patterns,
        })


def _watch(page) -> None:
    state = _STATE
    if state is not None:
        page.on("pageerror", lambda error: state.errors.setdefault(_key(page), []).append(str(error)[:300]))


def _prepare(context) -> None:
    context.add_init_script(NATIVE_RECORDER)
    context.on("page", _watch)


def _install_browser_hooks() -> None:
    from playwright.sync_api._generated import Browser, BrowserContext, Page

    new_context, new_page = Browser.new_context, Browser.new_page
    context_close, page_close = BrowserContext.close, Page.close

    def patched_new_context(self, *args, **kwargs):
        context = new_context(self, *args, **kwargs)
        _prepare(context)
        return context

    def patched_new_page(self, *args, **kwargs):
        page = new_page(self, *args, **kwargs)
        page.context.add_init_script(NATIVE_RECORDER)
        _watch(page)
        return page

    def patched_context_close(self, *args, **kwargs):
        for page in list(self.pages):
            audit_page(page, source="浏览器测试", label=_test_id())
        return context_close(self, *args, **kwargs)

    def patched_page_close(self, *args, **kwargs):
        audit_page(self, source="浏览器测试", label=_test_id())
        return page_close(self, *args, **kwargs)

    Browser.new_context, Browser.new_page = patched_new_context, patched_new_page
    BrowserContext.close, Page.close = patched_context_close, patched_page_close


def _install_template_capture() -> None:
    import jinja2

    render = jinja2.Template.render

    def patched_render(self, *args, **kwargs):
        html = render(self, *args, **kwargs)
        state = _STATE
        if state is not None and "<html" in html[:600].lower() and "</html>" in html[-400:].lower():
            name = self.name or "inline"
            digest = hashlib.sha1(html.encode("utf-8")).hexdigest()
            variants = state.captures.setdefault(name, [])
            if all(item["digest"] != digest for item in variants):
                variants.append({"digest": digest, "html": html, "test": _test_id()})
                variants.sort(key=lambda item: len(item["html"]), reverse=True)
                del variants[2:]
        return html

    jinja2.Template.render = patched_render


def _serve(route) -> None:
    parsed = urlparse(route.request.url)
    if parsed.netloc != "console.test":
        return route.abort()
    if parsed.path.startswith("/__ui_audit__/"):
        name = parsed.path.removeprefix("/__ui_audit__/")
        body = (_STATE.out_dir / "pages" / name).read_text(encoding="utf-8")
        return route.fulfill(content_type="text/html", body=body)
    if parsed.path.startswith("/static/"):
        file = (CONSOLE_DIR / parsed.path.lstrip("/")).resolve()
        if file.is_file() and CONSOLE_DIR in file.parents:
            return route.fulfill(path=str(file))
        return route.fulfill(status=404, body="")
    return route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": {}}))


def audit_rendered_pages() -> None:
    """把测试里渲染过的整页模板逐个打开检查：最大的一份查电脑、手机（390）和窄屏（320），第二份只查电脑。"""
    state = _STATE
    pages_dir = state.out_dir / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    jobs = []
    for name, variants in sorted(state.captures.items()):
        for index, variant in enumerate(variants):
            file_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", f"{name}-{index}.html")
            (pages_dir / file_name).write_text(variant["html"], encoding="utf-8")
            for kind, viewport, mobile in VIEWPORTS if index == 0 else VIEWPORTS[:1]:
                jobs.append((file_name, f"{name}（{variant['test']}）", kind, viewport, mobile))
    from playwright.sync_api import sync_playwright

    with sync_playwright() as runtime:
        if not Path(runtime.chromium.executable_path).is_file():
            state.log("Chromium 不可用，跳过模板页面检查")
            return
        browser = runtime.chromium.launch()
        try:
            for file_name, label, kind, viewport, mobile in jobs:
                context = browser.new_context(viewport=viewport, is_mobile=mobile, has_touch=mobile)
                try:
                    page = context.new_page()
                    page.set_default_timeout(8000)
                    page.route("**/*", _serve)
                    page.goto(f"{ORIGIN}/__ui_audit__/{file_name}")
                    page.wait_for_timeout(700)
                    audit_page(page, source=f"页面渲染·{kind}", label=label)
                except Exception as error:  # noqa: BLE001
                    state.log(f"{label} {kind}: {type(error).__name__}: {str(error)[:300]}")
                finally:
                    context.close()
        finally:
            browser.close()


def pytest_configure(config) -> None:
    global _STATE
    out = os.environ.get("CONSOLE_UI_AUDIT_DIR", "").strip()
    if not out or _STATE is not None:
        return
    out_dir = Path(out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "audit.jsonl").write_text("", encoding="utf-8")
    _STATE = _State(out_dir)
    _install_template_capture()
    try:
        _install_browser_hooks()
    except ImportError:
        _STATE.log("未安装 Playwright，只记录模板")


def pytest_sessionfinish(session, exitstatus) -> None:
    if _STATE is None:
        return
    try:
        audit_rendered_pages()
    except Exception as error:  # noqa: BLE001
        _STATE.log(f"模板页面检查中断：{type(error).__name__}: {str(error)[:300]}")
