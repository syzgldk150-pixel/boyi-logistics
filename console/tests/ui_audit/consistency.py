"""设计规范各文件的一致性检查（用户 2026-12-03：“有更新所有文件也同步更新”“文件需要保持一致性”）。

令牌的唯一代码来源是 ``console/static/style.css`` 顶部 ``:root``。下面这些文件里写到的令牌都必须和它一致：

- ``DESIGN.md`` 开头的 colors / rounded / spacing；
- ``.impeccable/design.json`` 里出现的所有颜色（色板与组件示例，示例里的颜色也必须是令牌里的值）；
- 规格包 ``design/frontend-spec/design-system/tokens.json`` 的颜色与字号（规格包只在本机、不进仓库：
  目录不存在时跳过这一项并在结果里说明）。

由 ``test_design_consistency.py`` 常驻检查，``accept.py`` 也把它当作一项必须通过的验收。

    PYTHONPATH=.:console/tests python -m console.tests.ui_audit.consistency
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
STYLE = REPO / "console" / "static" / "style.css"
DESIGN = REPO / "DESIGN.md"
IMPECCABLE = REPO / ".impeccable" / "design.json"
SPEC_DIR = REPO / "design" / "frontend-spec"
SPEC_TOKENS = SPEC_DIR / "design-system" / "tokens.json"
HEX = re.compile(r"#[0-9a-fA-F]{6}\b")
# DESIGN.md / tokens.json 里的名字 → style.css 变量名（名字不完全相同的才写在这里）。
DESIGN_ALIASES = {"success": "status-success", "success-soft": "status-success-soft", "warn": "status-warn",
                  "warn-soft": "status-warn-soft", "danger": "status-danger", "danger-soft": "status-danger-soft",
                  "card-padding": "card-pad"}
SPEC_FONT_ALIASES = {"section-title": "fs-section"}


def root_tokens(css: str | None = None) -> dict[str, str]:
    text = css if css is not None else STYLE.read_text(encoding="utf-8")
    match = re.search(r":root\s*\{([^}]*)\}", text)
    if not match:
        return {}
    tokens = {}
    for name, value in re.findall(r"--([a-z0-9-]+)\s*:\s*([^;]+);", match.group(1)):
        tokens[name] = re.sub(r"/\*.*?\*/", "", value).strip().lower()
    return tokens


def _same(left: str, right: str) -> bool:
    return str(left).strip().lower().strip('"') == str(right).strip().lower().strip('"')


def _frontmatter_sections(text: str) -> dict[str, dict[str, str]]:
    if not text.startswith("---\n"):
        return {}
    block = text[4:text.find("\n---\n", 4)]
    sections: dict[str, dict[str, str]] = {}
    current = None
    for line in block.splitlines():
        top = re.match(r"^([a-z]+):\s*$", line)
        if top:
            current = sections.setdefault(top.group(1), {})
            continue
        item = re.match(r"^\s+([a-z0-9-]+):\s*\"?([^\"]*)\"?\s*$", line)
        if item and current is not None:
            current[item.group(1)] = item.group(2)
        elif not line.startswith(" "):
            current = None
    return sections


def check_design_md(tokens: dict[str, str]) -> list[str]:
    problems = []
    sections = _frontmatter_sections(DESIGN.read_text(encoding="utf-8"))
    prefixes = {"colors": "", "rounded": "r-", "spacing": ""}
    for section, prefix in prefixes.items():
        for name, value in sections.get(section, {}).items():
            var = DESIGN_ALIASES.get(name, prefix + name)
            if var not in tokens:
                problems.append(f"DESIGN.md {section}.{name}={value}：style.css 里没有 --{var}")
            elif not _same(value, tokens[var]):
                problems.append(f"DESIGN.md {section}.{name}={value}，style.css --{var}={tokens[var]}")
    return problems


def check_impeccable(tokens: dict[str, str]) -> list[str]:
    values = {value for value in tokens.values() if HEX.fullmatch(value)}
    problems = []

    def walk(node, path):
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, f"{path}/{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{path}[{index}]")
        elif isinstance(node, str):
            for color in HEX.findall(node):
                if color.lower() not in values:
                    problems.append(f".impeccable/design.json {path}：{color} 不是 style.css 令牌里的颜色")

    walk(json.loads(IMPECCABLE.read_text(encoding="utf-8")), "")
    return problems


def check_spec_tokens(tokens: dict[str, str]) -> list[str]:
    data = json.loads(SPEC_TOKENS.read_text(encoding="utf-8"))
    problems = []
    for group, entries in (data.get("color") or {}).items():
        for name, value in entries.items():
            var = f"{group}-{name}"
            if group == "status":
                var = f"status-{name}"
            if var in tokens and not _same(value, tokens[var]):
                problems.append(f"规格包 tokens.json color.{group}.{name}={value}，style.css --{var}={tokens[var]}")
    for name, spec in ((data.get("typography") or {}).get("scale") or {}).items():
        var = SPEC_FONT_ALIASES.get(name, f"fs-{name}")
        size = spec.get("size") if isinstance(spec, dict) else None
        if size is not None and var in tokens and not _same(f"{size}px", tokens[var]):
            problems.append(f"规格包 tokens.json typography.scale.{name}={size}px，style.css --{var}={tokens[var]}")
    return problems


def check() -> tuple[list[str], list[str]]:
    """返回 (不一致的地方, 跳过的说明)。"""
    tokens = root_tokens()
    problems = check_design_md(tokens) + check_impeccable(tokens)
    notes = []
    if SPEC_TOKENS.is_file():
        problems += check_spec_tokens(tokens)
    else:
        notes.append("本机没有 design/frontend-spec 规格包，跳过 tokens.json 比对")
    return problems, notes


def main() -> int:
    problems, notes = check()
    for line in notes:
        print(f"说明：{line}")
    for line in problems:
        print(f"不一致：{line}")
    print("规范文件一致" if not problems else f"共 {len(problems)} 处不一致")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
