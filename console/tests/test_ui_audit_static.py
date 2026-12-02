"""后台反模式静态检查（2026-12-02，用户：不要左侧彩色竖条、刷新时数据不要变灰）。

DESIGN.md 禁止的写法不得新增：彩色侧边竖条、加载中让内容变淡、``transition: all``、渐变文字、
浏览器自带 confirm/alert/prompt、小于 12px 的字号（12-02 用户定最小 12px）。KNOWN 是 2026-12-02 全站检查时已有、等用户定了再改的旧写法：
新增一处会失败；改掉一处也会失败，提醒把这里的数字同步减掉。
"""
from collections import Counter

from console.tests.ui_audit.static_checks import scan

REPORTED = {"side-stripe", "dimmed-content", "transition-all", "gradient-text", "native-dialog", "tiny-font"}
KNOWN = Counter({
    # 查询按钮进行中整体变淡（.82）且鼠标是“等待”，与全站 buttonBusy 不一致。
    ("dimmed-content", "console/templates/receipts.html", '.receipt-query-btn[aria-busy="true"]'): 1,
    # 需要填写原因/名字的弹窗：后台弹窗组件还没有“带输入框”的版本。
    ("native-dialog", "console/static/customer_service.js", "window.prompt"): 2,
    ("native-dialog", "console/static/finance.js", "window.prompt"): 4,
    ("native-dialog", "console/static/finance_delivery_bills.js", "window.prompt"): 1,
    ("native-dialog", "console/static/reviews.js", "window.prompt"): 1,
    # 模板里的内联脚本还用浏览器自带提示/确认。
    ("native-dialog", "console/templates/dispatch.html", "window.alert"): 4,
    ("native-dialog", "console/templates/document.html", "window.confirm"): 1,
    ("native-dialog", "console/templates/receipts.html", "window.alert"): 2,
    ("native-dialog", "console/templates/waybills.html", "window.confirm"): 2,
})


def test_no_new_ui_antipatterns():
    found = Counter((item["rule"], item["file"], item["key"]) for item in scan() if item["rule"] in REPORTED)
    new = {key: count for key, count in found.items() if count > KNOWN.get(key, 0)}
    fixed = {key: count for key, count in KNOWN.items() if found.get(key, 0) < count}
    details = [f"{item['file']}:{item['line']} {item['rule']} {item['text']}" for item in scan()
               if (item["rule"], item["file"], item["key"]) in new]
    assert not new, "新增了 DESIGN.md 禁止的写法：\n" + "\n".join(details)
    assert not fixed, f"这些旧写法已经改掉，请把 KNOWN 里的数字同步减掉：{fixed}"


def test_scan_catches_each_forbidden_pattern(tmp_path, monkeypatch):
    """扫描器本身：每种禁止写法各放一个样例，必须都能认出来；中性灰的结构线不算。"""
    from console.tests.ui_audit import static_checks

    static = tmp_path / "static"
    templates = tmp_path / "templates"
    static.mkdir()
    templates.mkdir()
    (static / "style.css").write_text(""":root { --brand-red: #be1b22; --line-default: #e7e9ed; }
.a { border-left: 3px solid var(--brand-red); }
.b[aria-current="true"]::before { content: ""; position: absolute; left: 0; top: 8px; width: 3px; height: 38px; background: var(--brand-red); }
.c { box-shadow: inset 3px 0 0 #be1b22; }
.d[aria-busy="true"] { opacity: .5; }
.e { transition: all .2s ease; }
.f { background: linear-gradient(90deg, #be1b22, #2c5aa8); background-clip: text; }
.nav::before { content: ""; position: absolute; left: 0; top: 4px; bottom: 4px; width: 1px; background: var(--line-default); }
.g { border-left: 2px solid var(--line-default); }
.h { font-size: 10.5px; }
.i { font: 500 11px/1 var(--font-num); }
.j { font-size: 12px; font: 600 13px/1.4 sans-serif; }
""", encoding="utf-8")
    (static / "page.js").write_text("""function confirm(text) { return text; }
confirm("后台自己的确认框");
// alert("注释里的不算")
window.prompt("原因");
const ask = window.BoyiFeedback ? window.BoyiFeedback.confirm : (text) => Promise.resolve(window.confirm(text));
""", encoding="utf-8")
    (templates / "page.html").write_text("<script>alert('内联脚本');</script><p style=\"font-size: 9px\">小字</p>", encoding="utf-8")
    monkeypatch.setattr(static_checks, "CONSOLE_DIR", tmp_path)

    found = Counter((item["rule"], item["key"]) for item in static_checks.scan() if item["rule"] != "hex-color")
    assert found == Counter({
        ("side-stripe", ".a"): 1,
        ("side-stripe", '.b[aria-current="true"]::before'): 1,
        ("side-stripe", ".c"): 1,
        ("dimmed-content", '.d[aria-busy="true"]'): 1,
        ("transition-all", ".e"): 1,
        ("gradient-text", ".f"): 1,
        ("native-dialog", "window.prompt"): 1,
        ("native-dialog", "window.alert"): 1,
        ("native-dialog-fallback", "window.confirm"): 1,
        ("tiny-font", ".h"): 1,
        ("tiny-font", ".i"): 1,
        ("tiny-font", 'style="font-size: 9px"'): 1,
    })
