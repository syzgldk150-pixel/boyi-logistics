"""把全站界面检查结果汇总成中文报告（2026-12-02）。

    python -m console.tests.ui_audit.report <CONSOLE_UI_AUDIT_DIR>

读取 ``audit.jsonl``（plugin.py 写入）并重新做一次静态扫描，输出 ``report.md`` 与 ``summary.json``。
同一页面同一处问题在多个测试里重复出现时只算一处。
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from console.tests.ui_audit.static_checks import scan

# 规则：中文名、依据、级别（违规 = DESIGN.md 明确禁止；建议 = 参照规范值得看）。
RULES = {
    "side-stripe": ("左/右侧彩色竖条", "DESIGN.md 禁止项；Impeccable「Side-tab accent border」", "违规"),
    "dimmed-content": ("内容变淡、变灰", "DESIGN.md 交互与动效（12-02：刷新中不把数据变灰）", "违规"),
    "gradient-text": ("渐变文字", "DESIGN.md 禁止项；Impeccable「Gradient text」", "违规"),
    "transition-all": ("transition: all", "DESIGN.md 交互与动效", "违规"),
    "native-dialog": ("浏览器自带弹窗", "Ant Design 反馈规范（确认用 Popconfirm/Modal，结果用 Message）；后台已有 boyiAsk/boyiNotify", "违规"),
    "invisible-control": ("看不见的勾选框/单选框", "DESIGN.md 表单控件：勾选框、单选框必须看得见（12-03 安装扩展确认框）", "违规"),
    "page-overflow": ("页面被撑出横向滚动", "DESIGN.md 响应式：320px 宽不得出现页面级横向滚动", "违规"),
    "tiny-text": ("字号小于 12px", "Ant Design 字阶最小 12px；Impeccable「Tiny interface text」", "建议"),
    "touch-target": ("手机点按区域小于 44px", "DESIGN.md：移动触控目标不小于 44px", "建议"),
    "clipped-text": ("文字被截掉、没有省略号", "Impeccable「Content overflowing its container」", "建议"),
    "nested-card": ("卡片套卡片", "Impeccable「Nested cards」", "建议"),
    "multi-primary": ("同一按钮区多个主按钮", "Ant Design 按钮规范：一个按钮区最多一个主按钮", "建议"),
    "decorative-gradient": ("装饰性渐变背景", "DESIGN.md 禁止项（渐变、光斑）", "建议"),
    "glass": ("毛玻璃", "DESIGN.md 禁止项；Impeccable「Glassmorphism」", "建议"),
    "bounce-easing": ("回弹缓动", "Impeccable「Bounce or elastic easing」", "建议"),
}
IMPACT = {"critical": "严重", "serious": "重要", "moderate": "一般", "minor": "轻微"}
IMPACT_ORDER = ["critical", "serious", "moderate", "minor"]
# 页面标题只剩站点名时，按模板或地址给中文名（测试里的站点名是虚构的）。
TEMPLATE_NAMES = {"portal.html": "概览（消息中心）", "document.html": "运单录入", "reviews.html": "复核请求"}
SITE_TITLES = {"", "ShipNow", "Test Console", "离线合成测试", "测试"}
CONTRAST = re.compile(r"对比度 ?([\d.]+).*?前景色[:：]\s*(#\w+).*?背景色[:：]\s*(#\w+).*?字体大小[:：][^(（]*[(（]([\d.]+px)")


def _page(record: dict) -> str:
    """页面状态的名字：页面中文标题＋电脑/手机。"""
    from console.navigation import CONSOLE_NAVIGATION

    template = record["label"].split("（")[0] if record["source"].startswith("页面渲染") else ""
    name = re.split(r"\s+[|·-]\s*", record.get("title") or "")[0].strip()
    if template in TEMPLATE_NAMES:
        name = TEMPLATE_NAMES[template]
    elif name in SITE_TITLES:
        routes = {item["route"]: item["label"] for item in CONSOLE_NAVIGATION}
        name = routes.get(record.get("path", ""), "概览（消息中心）" if record.get("path") == "/" else record.get("path", ""))
    width = (record.get("viewport") or {}).get("width", 0)
    kind = "电脑" if not width or width > 480 else ("手机窄屏" if width <= 360 else "手机")
    if record["source"].endswith("·对话框"):
        return f"{name}·{kind}·对话框「{record['label'].rsplit('·', 1)[-1]}」"
    return f"{name}·{kind}"


def load(out_dir: Path) -> list[dict]:
    """读取检查记录，只留后台自己的页面（测试里造的第三方/替身页面不算）。"""
    lines = (out_dir / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines if line.strip()]
    return [record for record in records if record.get("console_page", True)]


def summarize(records: list[dict]) -> dict:
    axe: dict[str, dict] = {}
    patterns: dict[str, dict] = {}
    errors: dict[str, set] = defaultdict(set)
    per_page: Counter = Counter()
    contrast: dict[tuple, dict] = {}
    tiny: dict[str, set] = defaultdict(set)
    for record in records:
        page = _page(record)
        for violation in record.get("violations", []):
            entry = axe.setdefault(violation["id"], {"impact": violation["impact"], "help": violation["help"],
                                                     "pages": set(), "targets": {}})
            entry["pages"].add(page)
            for node in violation["nodes"]:
                entry["targets"].setdefault(node["target"], (page, node["summary"]))
                match = CONTRAST.search(node["summary"]) if violation["id"] == "color-contrast" else None
                if match:
                    ratio, foreground, background, size = match.groups()
                    group = contrast.setdefault((foreground, background, ratio), {"pages": set(), "targets": set(), "sizes": set()})
                    group["pages"].add(page.split("·")[0])
                    group["targets"].add(node["target"])
                    group["sizes"].add(size)
            per_page[page] += violation["count"]
        for finding in record.get("findings", []):
            entry = patterns.setdefault(finding["rule"], {"pages": set(), "examples": {}})
            entry["pages"].add(page)
            entry["examples"].setdefault(finding["selector"], (page, finding["detail"], finding["text"]))
            if finding["rule"] == "tiny-text":
                tiny[finding["detail"].removeprefix("字号 ")].add(page.split("·")[0])
        for rule, count in (record.get("counts") or {}).items():
            per_page[page] += count
        for error in record.get("errors", []):
            errors[error.split("\n")[0][:160]].add(page)
    return {"axe": axe, "patterns": patterns, "errors": errors, "per_page": per_page, "contrast": contrast, "tiny": tiny,
            "pages": sorted({_page(record) for record in records})}


def _cell(text: str) -> str:
    return re.sub(r"\s+", " ", str(text)).replace("|", "／").strip()


def render(summary: dict, static: list[dict]) -> str:
    out = ["# 后台全站界面检查（自动生成）", ""]
    out.append(f"检查了 {len(summary['pages'])} 个页面状态（模板页面按电脑/手机分别计；浏览器测试按测试计）。")
    out += ["", "## 一、违规（DESIGN.md 明确禁止）", "", "| 问题 | 页面状态数 | 不同位置 | 例子 |", "|---|---|---|---|"]
    for rule, entry in sorted(summary["patterns"].items(), key=lambda item: -len(item[1]["pages"])):
        name, _basis, level = RULES.get(rule, (rule, "", "建议"))
        if level != "违规":
            continue
        examples = "；".join(f"{page}：{selector}（{detail}）" for selector, (page, detail, _text) in list(entry["examples"].items())[:3])
        out.append(f"| {name} | {len(entry['pages'])} | {len(entry['examples'])} | {_cell(examples)} |")
    out += ["", "## 二、无障碍（axe-core 4.14.1，WCAG 2.2 AA + best-practice）", ""]
    out += ["| 级别 | 规则 | 说明 | 页面状态数 | 不同位置 | 例子 |", "|---|---|---|---|---|---|"]
    for rule, entry in sorted(summary["axe"].items(), key=lambda item: (IMPACT_ORDER.index(item[1]["impact"] or "minor"), -len(item[1]["pages"]))):
        examples = "；".join(f"{page}：`{target}`" for target, (page, _summary) in list(entry["targets"].items())[:3])
        out.append(f"| {IMPACT.get(entry['impact'], entry['impact'])} | {rule} | {_cell(entry['help'])} | {len(entry['pages'])} | {len(entry['targets'])} | {_cell(examples)} |")
    if summary["contrast"]:
        out += ["", "### 颜色对比度不足，按颜色归类（WCAG AA 正文要求 4.5:1）", "",
                "| 文字色 | 底色 | 对比度 | 字号 | 不同位置 | 页面 |", "|---|---|---|---|---|---|"]
        for (foreground, background, ratio), group in sorted(summary["contrast"].items(), key=lambda item: -len(item[1]["targets"])):
            out.append(f"| {foreground} | {background} | {ratio} | {'、'.join(sorted(group['sizes']))} | {len(group['targets'])} | {_cell('、'.join(sorted(group['pages'])))} |")
    out += ["", "## 三、建议看看（参照 Ant Design / Impeccable）", "", "| 问题 | 依据 | 页面状态数 | 不同位置 | 例子 |", "|---|---|---|---|---|"]
    for rule, entry in sorted(summary["patterns"].items(), key=lambda item: -len(item[1]["pages"])):
        name, basis, level = RULES.get(rule, (rule, "", "建议"))
        if level == "违规":
            continue
        examples = "；".join(f"{page}：{selector}（{detail}）" for selector, (page, detail, _text) in list(entry["examples"].items())[:3])
        out.append(f"| {name} | {basis} | {len(entry['pages'])} | {len(entry['examples'])} | {_cell(examples)} |")
    if summary["tiny"]:
        out += ["", "### 小于 12px 的字号分布", ""]
        for size, pages in sorted(summary["tiny"].items(), key=lambda item: float(item[0].rstrip("px") or 0)):
            out.append(f"- {size}：{'、'.join(sorted(pages))}")
    out += ["", "## 四、代码里的写法（静态扫描）", "", "| 问题 | 文件:行 | 位置 |", "|---|---|---|"]
    for item in static:
        if item["rule"] in ("hex-color",):
            continue
        name = RULES.get(item["rule"], ("浏览器自带弹窗（组件缺失时的退路，不算违规）", "", ""))[0]
        out.append(f"| {name} | {item['file']}:{item['line']} | {_cell(item['text'][:90])} |")
    hexes = Counter(item["file"] for item in static if item["rule"] == "hex-color")
    out += ["", f"写死的十六进制颜色（DESIGN.md 要求用变量）共 {sum(hexes.values())} 处：" + "，".join(f"{file} {count}" for file, count in hexes.most_common(8))]
    out += ["", "## 五、页面脚本报错（多数是检查时接口只回空数据引起，仅供参考）", ""]
    for error, pages in sorted(summary["errors"].items(), key=lambda item: -len(item[1]))[:20]:
        out.append(f"- {_cell(error)}（{len(pages)} 个页面状态，如 {sorted(pages)[0]}）")
    out += ["", "## 附：问题最多的页面状态", ""]
    for page, count in summary["per_page"].most_common(25):
        out.append(f"- {page}：{count}")
    return "\n".join(out) + "\n"


def main(argv: list[str]) -> int:
    out_dir = Path(argv[1] if len(argv) > 1 else ".").resolve()
    summary = summarize(load(out_dir))
    static = scan()
    (out_dir / "report.md").write_text(render(summary, static), encoding="utf-8")
    serializable = {
        "pages": summary["pages"],
        "axe": {rule: {"impact": entry["impact"], "help": entry["help"], "pages": sorted(entry["pages"]),
                       "targets": {target: list(value) for target, value in entry["targets"].items()}}
                for rule, entry in summary["axe"].items()},
        "patterns": {rule: {"pages": sorted(entry["pages"]),
                            "examples": {selector: list(value) for selector, value in entry["examples"].items()}}
                     for rule, entry in summary["patterns"].items()},
        "errors": {error: sorted(pages) for error, pages in summary["errors"].items()},
        "contrast": [{"foreground": key[0], "background": key[1], "ratio": key[2], "pages": sorted(group["pages"]),
                      "sizes": sorted(group["sizes"]), "targets": sorted(group["targets"])}
                     for key, group in summary["contrast"].items()],
        "tiny": {size: sorted(pages) for size, pages in summary["tiny"].items()},
        "static": static,
    }
    (out_dir / "summary.json").write_text(json.dumps(serializable, ensure_ascii=False, indent=1), encoding="utf-8")
    print(out_dir / "report.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
