"""后台前端固定验收流程（用户 2026-12-03：把界面检查固定成验收标准，以后前端验收都按它走）。

一条命令跑完自动部分，并按 ``acceptance.json`` 判定通过与否：

    PYTHONPATH=.:agent:console/tests python -m console.tests.ui_audit.accept \\
        [--pages complaint_cases.html,finance.html] [--tests console/tests/test_x.py ...] [--out 结果目录]

步骤：
1. 带界面检查插件跑 Console 测试（默认全部 ``console/tests``；``--tests`` 只用于改动中途的快速自查，
   正式验收必须全量）。
2. ``report.py`` 汇总成 ``report.md``／``summary.json``。
3. 按 ``acceptance.json`` 逐项判定：
   - 必须为 0：DESIGN.md 禁止写法、颜色对比度、字号小于 12px、手机点按区小于 44px、页面被撑宽、代码里的禁止写法；
   - 不许新增：其余 axe 问题和“建议看看”类问题按“页面状态｜位置”和基线比，基线里没有的位置就是新增；
   - 测试：除基线登记的已知失败外，测试必须全部通过；
   - 规范一致：consistency.py 比对 DESIGN.md、.impeccable/design.json、规格包 tokens.json 与 style.css 令牌。
4. ``--pages`` 指定本次改到的整页模板，在电脑 1440、手机 390 与窄屏 320 下各截一张图，页面里每个对话框也打开（隐藏步骤展开）各截一张，放进 ``截图/``，供人工逐项核对。
5. 写出 ``验收结果.md``（自动判定＋人工核对清单），全部自动项通过时退出码为 0。

改好旧问题后用 ``--update-baseline`` 把修好的位置移出基线（只减不增）；新问题只能修，不能登记进基线。
标准全文见 ``DESIGN.md`` §13（验收）与 §14（规范同步）。
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from console.tests.ui_audit import consistency, report
from console.tests.ui_audit.static_checks import scan

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
STANDARD_PATH = HERE / "acceptance.json"
RESULTS_DIR = REPO / "design" / "验收结果"  # .gitignore 已排除，结果只留本机
FAILED_LINE = re.compile(r"^(?:FAILED|ERROR) (\S+)")


def load_standard() -> dict:
    return json.loads(STANDARD_PATH.read_text(encoding="utf-8"))


def run_tests(out_dir: Path, tests: list[str]) -> tuple[int, list[str], str]:
    """带插件跑测试；返回退出码、失败用例、最后一行统计。"""
    env = {**os.environ, "CONSOLE_UI_AUDIT_DIR": str(out_dir), "PYTHONPATH": os.pathsep.join([".", "agent", "console/tests"])}
    command = [sys.executable, "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider", "-rfE",
               "-p", "console.tests.ui_audit.plugin", *(tests or ["console/tests"])]
    completed = subprocess.run(command, cwd=REPO, env=env, capture_output=True, text=True, check=False)
    log = completed.stdout + completed.stderr
    (out_dir / "pytest.log").write_text(log, encoding="utf-8")
    failed = sorted({match.group(1) for line in log.splitlines() if (match := FAILED_LINE.match(line))})
    tail = next((line for line in reversed(log.splitlines()) if " in " in line and ("passed" in line or "failed" in line)), "")
    return completed.returncode, failed, tail.strip("= ")


def measure(summary: dict, static: list[dict]) -> dict:
    """把汇总结果换成“规则 → 位置清单”。位置写成“页面状态｜选择器”，同一处在多个测试里出现只算一次。"""
    axe = {rule: {"impact": entry["impact"],
                  "locations": sorted({f"{page}｜{target}" for target, (page, _summary) in entry["targets"].items()})}
           for rule, entry in summary["axe"].items()}
    patterns = {rule: sorted({f"{page}｜{selector}" for selector, (page, _detail, _text) in entry["examples"].items()})
                for rule, entry in summary["patterns"].items()}
    code: dict[str, list[str]] = {}
    for item in static:
        code.setdefault(item["rule"], []).append(f"{item['file']}:{item['line']}")
    return {"axe": axe, "patterns": patterns, "static": code}


def _name(rule: str) -> str:
    return report.RULES.get(rule, (rule,))[0]


def judge(standard: dict, measured: dict, failed_tests: list[str], tests_ran: bool, consistency: list[str]) -> list[dict]:
    """逐项判定；每项 {kind, name, ok, detail}。

    - 必须为 0：standard["always_zero"] 列出的规则，不管新旧，一处都不许有；
    - 不许新增：其余问题按位置和基线比，基线里没有的位置就是新增；
    - 测试：除基线登记的已知失败外全部通过；
    - 规范一致：consistency.py 没有不一致。
    """
    rows: list[dict] = []
    zero = standard["always_zero"]
    baseline = standard["baseline"]

    def add(kind, name, ok, detail):
        rows.append({"kind": kind, "name": name, "ok": ok, "detail": detail})

    for rule in zero["axe"]:
        found = measured["axe"].get(rule, {}).get("locations", [])
        add("必须为 0", f"axe {rule}", not found, f"{len(found)} 处" + (f"：{'；'.join(found[:3])}" if found else ""))
    for rule in zero["patterns"]:
        found = measured["patterns"].get(rule, [])
        add("必须为 0", _name(rule), not found, f"{len(found)} 处" + (f"：{'；'.join(found[:3])}" if found else ""))
    for rule in zero["static"]:
        found = measured["static"].get(rule, [])
        label = "小于 12px 的字号" if rule == "tiny-font" else _name(rule)
        add("必须为 0", f"代码里的{label}", not found, f"{len(found)} 处" + (f"：{'；'.join(found[:3])}" if found else ""))

    for rule, entry in sorted(measured["axe"].items()):
        if rule in zero["axe"]:
            continue
        known = set(baseline["axe"].get(rule, []))
        new = [location for location in entry["locations"] if location not in known]
        level = report.IMPACT.get(entry["impact"], entry["impact"])
        add("不许新增", f"axe {rule}（{level}）", not new,
            f"新增 {len(new)} 处" + (f"：{'；'.join(new[:3])}" if new else f"（基线里的旧问题 {len(entry['locations'])} 处）"))
    for rule, locations in sorted(measured["patterns"].items()):
        if rule in zero["patterns"]:
            continue
        known = set(baseline["patterns"].get(rule, []))
        new = [location for location in locations if location not in known]
        add("不许新增", _name(rule), not new,
            f"新增 {len(new)} 处" + (f"：{'；'.join(new[:3])}" if new else f"（基线里的旧问题 {len(locations)} 处）"))

    if tests_ran:
        known_tests = set(baseline["known_failing_tests"])
        unexpected = [test for test in failed_tests if test not in known_tests]
        add("测试", "Console 测试全部通过（基线登记的已知失败除外）", not unexpected,
            "；".join(unexpected[:10]) or f"失败 {len(failed_tests)} 个，都是基线登记的已知失败")
    add("规范一致", "DESIGN.md／design.json／规格包 tokens.json 与 style.css 令牌一致", not consistency,
        "；".join(consistency[:5]) or "一致")
    return rows


def screenshot_pages(out_dir: Path, wanted: list[str]) -> list[str]:
    """把本次改到的整页模板（测试里渲染过的最大一份）在电脑、手机和窄屏下各截一张。"""
    from playwright.sync_api import sync_playwright

    from console.tests.ui_audit import plugin

    pages_dir = out_dir / "pages"
    shots_dir = out_dir / "截图"
    shots_dir.mkdir(exist_ok=True)
    plugin._STATE = plugin._STATE or plugin._State(out_dir)  # _serve 需要知道页面目录
    made: list[str] = []
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        try:
            for name in wanted:
                stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", name)
                file = pages_dir / f"{stem}-0.html"
                if not file.is_file():
                    made.append(f"{name}：测试里没有渲染过这个整页模板，没法截图（请补一个渲染它的测试）")
                    continue
                for kind, viewport, mobile in plugin.VIEWPORTS:
                    context = browser.new_context(viewport=viewport, is_mobile=mobile, has_touch=mobile)
                    try:
                        page = context.new_page()
                        page.route("**/*", plugin._serve)
                        page.goto(f"{plugin.ORIGIN}/__ui_audit__/{file.name}")
                        page.wait_for_timeout(700)
                        target = shots_dir / f"{Path(name).stem}-{kind}.png"
                        page.screenshot(path=str(target), full_page=True)
                        made.append(str(target))
                        made.extend(_screenshot_dialogs(page, shots_dir, f"{Path(name).stem}-{kind}", viewport))
                    finally:
                        context.close()
        finally:
            browser.close()
    return made


def _screenshot_dialogs(page, shots_dir: Path, prefix: str, viewport: dict) -> list[str]:
    """页面里每个对话框打开（隐藏的步骤也展开）各截一张：对话框默认关着，只截整页看不到里面（2026-12-03 漏看了安装扩展的确认框）。
    底栏“更多”面板每页都一样，不截。截图时把视口临时拉高，长对话框能完整截进去。"""
    from console.tests.ui_audit import plugin

    made: list[str] = []
    page.set_viewport_size({"width": viewport["width"], "height": 2400})
    try:
        for index in range(40):
            opened = page.evaluate(plugin.DIALOG_OPEN, index)
            if opened is None:
                break
            if opened["skipped"]:
                continue
            try:
                if page.evaluate("() => Boolean(document.querySelector('[data-ui-audit-open]').matches('[data-mobile-more-sheet]'))"):
                    continue
                # 对话框限高、框内滚动时截不全：临时放开高度（关闭时 DIALOG_CLOSE 不管这些，截完页面就关）。
                page.evaluate("""() => {
                  const dialog = document.querySelector('[data-ui-audit-open]');
                  for (const node of [dialog, ...dialog.querySelectorAll('*')]) {
                    const style = getComputedStyle(node);
                    if (/auto|scroll/.test(style.overflowY) || style.maxHeight !== 'none') {
                      node.style.setProperty('max-height', 'none', 'important');
                      if (/auto|scroll/.test(style.overflowY)) node.style.setProperty('overflow-y', 'visible', 'important');
                    }
                  }
                }""")
                page.evaluate(plugin.SETTLE)
                name = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", opened["name"]).strip("_")[:24] or "对话框"
                target = shots_dir / f"{prefix}-对话框{index + 1:02d}-{name}.png"
                page.locator("[data-ui-audit-open]").screenshot(path=str(target))
                made.append(str(target))
            except Exception as error:  # noqa: BLE001 - 截不到图写明原因，不中断验收
                made.append(f"{prefix} 对话框 {index + 1}：截图失败 {type(error).__name__}: {str(error)[:120]}")
            finally:
                page.evaluate(plugin.DIALOG_CLOSE)
    finally:
        page.set_viewport_size(viewport)
    return made


def render_result(rows: list[dict], test_tail: str, shots: list[str], standard: dict) -> str:
    passed = all(row["ok"] for row in rows)
    out = ["# 后台前端验收结果", "", f"自动判定：**{'通过' if passed else '不通过'}**（标准见 DESIGN.md §13）", ""]
    if test_tail:
        out += [f"测试：{test_tail}", ""]
    out += ["## 一、自动判定", "", "| 类别 | 项目 | 结果 | 数量 |", "|---|---|---|---|"]
    for row in sorted(rows, key=lambda item: (item["ok"], item["kind"])):
        out.append(f"| {row['kind']} | {row['name']} | {'通过' if row['ok'] else '**不通过**'} | {row['detail']} |")
    out += ["", "问题明细见同目录 report.md。", "", "## 二、人工核对（逐项打勾，有一项不符就不算验收通过）", ""]
    out += [f"- [ ] {item}" for item in standard["manual_checklist"]]
    if shots:
        out += ["", "## 三、截图", ""] + [f"- {item}" for item in shots]
    return "\n".join(out) + "\n"


def update_baseline(standard: dict, measured: dict, failed_tests: list[str]) -> dict:
    """只往下调：基线里已经修好的位置和测试移出去；新出现的问题不会被写进基线。"""
    baseline = standard["baseline"]
    for group in ("axe", "patterns"):
        for rule, known in list(baseline[group].items()):
            current = measured[group].get(rule, {})
            current = set(current.get("locations", []) if group == "axe" else current)
            kept = [location for location in known if location in current]
            if kept:
                baseline[group][rule] = kept
            else:
                del baseline[group][rule]
    baseline["known_failing_tests"] = [test for test in baseline["known_failing_tests"] if test in failed_tests]
    return standard


def seed_baseline(standard: dict, measured: dict, failed_tests: list[str]) -> dict:
    """第一次建立基线用（2026-12-03）：把现有问题全部登记。以后只许用 update_baseline 往下调。"""
    zero = standard["always_zero"]
    standard["baseline"] = {
        "axe": {rule: entry["locations"] for rule, entry in sorted(measured["axe"].items()) if rule not in zero["axe"]},
        "patterns": {rule: locations for rule, locations in sorted(measured["patterns"].items()) if rule not in zero["patterns"]},
        "known_failing_tests": failed_tests,
    }
    return standard


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="后台前端固定验收")
    parser.add_argument("--out", default="", help="结果目录，默认 design/验收结果/<日期时间>（项目内、不提交）")
    parser.add_argument("--tests", nargs="*", default=[], help="只跑这些测试（中途自查用；正式验收不要加）")
    parser.add_argument("--pages", default="", help="本次改到的整页模板，逗号分隔，如 complaint_cases.html,finance.html")
    parser.add_argument("--skip-tests", action="store_true", help="不重跑测试，直接用结果目录里已有的 audit.jsonl")
    parser.add_argument("--update-baseline", action="store_true", help="把已经修好的旧问题移出基线（只减不增）")
    parser.add_argument("--seed-baseline", action="store_true", help=argparse.SUPPRESS)  # 只在 2026-12-03 建立基线时用过
    args = parser.parse_args(argv)

    out_dir = Path(args.out).resolve() if args.out else RESULTS_DIR / datetime.now().strftime("%Y%m%d-%H%M")
    if (REPO in out_dir.parents or out_dir == REPO) and RESULTS_DIR not in out_dir.parents:
        parser.error("结果目录要么放在 design/验收结果/ 下（不提交），要么放在仓库外")
    out_dir.mkdir(parents=True, exist_ok=True)
    standard = load_standard()
    failed_tests: list[str] = []
    test_tail = ""
    if not args.skip_tests:
        _code, failed_tests, test_tail = run_tests(out_dir, args.tests)
        if args.tests:
            test_tail += "（只跑了部分测试，不能作为正式验收）"
    report.main(["report", str(out_dir)])
    summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
    measured = measure(summary, scan())
    mismatches, notes = consistency.check()
    rows = judge(standard, measured, failed_tests, tests_ran=not args.skip_tests, consistency=mismatches)
    test_tail = "；".join(filter(None, [test_tail, *notes]))
    pages = [item.strip() for item in args.pages.split(",") if item.strip()]
    shots = screenshot_pages(out_dir, pages) if pages else []
    (out_dir / "验收结果.md").write_text(render_result(rows, test_tail, shots, standard), encoding="utf-8")
    (out_dir / "measured.json").write_text(json.dumps({"measured": measured, "failed_tests": failed_tests},
                                                      ensure_ascii=False, indent=1), encoding="utf-8")
    if args.update_baseline or args.seed_baseline:
        if args.tests or args.skip_tests:
            parser.error("改基线只能在全量验收时使用")
        updated = seed_baseline(standard, measured, failed_tests) if args.seed_baseline else update_baseline(standard, measured, failed_tests)
        STANDARD_PATH.write_text(json.dumps(updated, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    failing = [row for row in rows if not row["ok"]]
    print(out_dir / "验收结果.md")
    print("自动判定：" + ("通过" if not failing else "不通过：" + "；".join(f"{row['name']} {row['detail']}" for row in failing)))
    return 0 if not failing else 1


if __name__ == "__main__":
    raise SystemExit(main())
