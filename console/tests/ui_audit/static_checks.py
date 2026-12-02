"""后台样式与脚本的静态反模式扫描（2026-12-02）。

扫描 ``console/static`` 的 CSS/JS 与 ``console/templates`` 的模板，找出 DESIGN.md 明确禁止的写法：
彩色侧边竖条、加载中让内容变淡、``transition: all``、渐变文字、浏览器自带 confirm/alert/prompt、小于 12px 的字号。
``hex-color``（写死的十六进制颜色，DESIGN.md 要求用变量）与 ``native-dialog-fallback``（后台弹窗组件缺失时的退路）
只做统计，不算违规。
由 ``test_ui_audit_static.py`` 常驻检查，也被 ``report.py`` 汇总进全站检查报告。
"""
from __future__ import annotations

import re
from pathlib import Path

CONSOLE_DIR = Path(__file__).resolve().parents[2]
BLOCK = re.compile(r"([^{}]+)\{([^{}]*)\}")
TOKEN = re.compile(r"--([a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{3,8})\b")
SIDE_BORDER = re.compile(r"border-(?:left|right|inline-start|inline-end)\s*:\s*([\d.]+)px\s+(?:solid|dashed|double)\s+([^;]+)")
INSET_SHADOW = re.compile(r"box-shadow\s*:\s*inset\s+(-?[\d.]+)px\s+0(?:px)?\s+0(?:px)?\s+(?:0(?:px)?\s+)?([^;,]+)")
WIDTH = re.compile(r"(?<![-\w])width\s*:\s*([\d.]+)px")
HEIGHT = re.compile(r"(?<![-\w])height\s*:\s*([\d.]+)px")
BACKGROUND = re.compile(r"background(?:-color)?\s*:\s*([^;]+)")
OPACITY = re.compile(r"(?<![-\w])opacity\s*:\s*(0?\.\d+|0)\b")
GRAYSCALE = re.compile(r"filter\s*:\s*[^;]*(grayscale|blur)")
TRANSITION_ALL = re.compile(r"transition(?:-property)?\s*:\s*all\b")
CLIP_TEXT = re.compile(r"background-clip\s*:\s*text")
NATIVE_CALL = re.compile(r"(?<![\w.$])(window\.)?(confirm|alert|prompt)\s*\(")
HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b")
BUSY_SELECTOR = re.compile(r"aria-busy|bf-busy|is-busy|is-refreshing")
# 小于 12px 的字号（2026-12-02 用户定：全站最小 12px，Ant Design 字阶最小值）：font-size 与 font 简写都算。
TINY_FONT = re.compile(r"font-size\s*:\s*([0-9.]+)px|(?<![-\w])font\s*:\s*(?:[a-z0-9-]+\s+)*?([0-9.]+)px(?=\s*[/ ])")


def _colorful_hex(value: str) -> bool:
    digits = value.lstrip("#")
    if len(digits) in (3, 4):
        digits = "".join(char * 2 for char in digits[:3])
    try:
        red, green, blue = (int(digits[index:index + 2], 16) for index in (0, 2, 4))
    except ValueError:
        return False
    return max(red, green, blue) - min(red, green, blue) > 28


def _tokens() -> dict[str, str]:
    text = (CONSOLE_DIR / "static" / "style.css").read_text(encoding="utf-8")
    return {name: value for name, value in TOKEN.findall(text)}


def _colorful(value: str, tokens: dict[str, str]) -> bool:
    """颜色表达式里有没有“有颜色”的值：变量按 style.css 的取值判断，直接写的十六进制按色差判断。"""
    for name in re.findall(r"var\(--([a-z0-9-]+)", value):
        resolved = tokens.get(name)
        if resolved and _colorful_hex(resolved):
            return True
        if not resolved and re.search(r"brand|status|danger|warn|success|accent|red|green|blue|orange|amber", name):
            return True
    return any(_colorful_hex(match) for match in HEX.findall(value))


def _strip_js_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", lambda match: "\n" * match.group(0).count("\n"), text, flags=re.S)
    text = re.sub(r"<!--.*?-->|\{#.*?#\}", lambda match: "\n" * match.group(0).count("\n"), text, flags=re.S)
    return re.sub(r"(?<![:\"'])//[^\n]*", "", text)


def _css_sources() -> list[tuple[str, str]]:
    blank = lambda match: "\n" * match.group(0).count("\n")  # noqa: E731 - 去掉注释但保留行号
    sources = [(path, path.read_text(encoding="utf-8")) for path in sorted((CONSOLE_DIR / "static").glob("*.css"))]
    for path in sorted((CONSOLE_DIR / "templates").glob("*.html")):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"<style[^>]*>(.*?)</style>", text, flags=re.S):
            # 保留行号：样式块前面的内容换成同样多的空行。
            sources.append((path, "\n" * text[:match.start(1)].count("\n") + match.group(1)))
    return [(path.relative_to(CONSOLE_DIR.parent).as_posix(), re.sub(r"/\*.*?\*/", blank, text, flags=re.S))
            for path, text in sources]


def scan() -> list[dict]:
    """返回 [{rule, file, line, key, text}]；key 不含行号，供白名单比对。"""
    tokens = _tokens()
    findings: list[dict] = []

    def add(rule: str, file: str, text: str, offset: int, key: str) -> None:
        findings.append({"rule": rule, "file": file, "line": text.count("\n", 0, offset) + 1,
                         "key": key, "text": " ".join(text[offset:offset + 160].split())[:160]})

    for file, text in _css_sources():
        for block in BLOCK.finditer(text):
            selector = " ".join(block.group(1).split()).split("}")[-1].strip()
            body = block.group(2)
            start = block.start(1) + len(block.group(1)) - len(block.group(1).lstrip())
            for match in SIDE_BORDER.finditer(body):
                if float(match.group(1)) >= 2 and _colorful(match.group(2), tokens):
                    add("side-stripe", file, text, start, selector)
            for match in INSET_SHADOW.finditer(body):
                if 2 <= abs(float(match.group(1))) <= 8 and _colorful(match.group(2), tokens):
                    add("side-stripe", file, text, start, selector)
            if "::before" in selector or "::after" in selector:
                width = WIDTH.search(body)
                height = HEIGHT.search(body)
                background = BACKGROUND.search(body)
                stretched = re.search(r"(?<![-\w])top\s*:", body) and re.search(r"(?<![-\w])bottom\s*:", body)
                if ("position: absolute" in body or "position:absolute" in body) and width and background \
                        and 1.5 <= float(width.group(1)) <= 6 and (stretched or (height and float(height.group(1)) >= 12)) \
                        and re.search(r"(?<![-\w])(left|right)\s*:\s*0", body) and _colorful(background.group(1), tokens):
                    add("side-stripe", file, text, start, selector)
            if BUSY_SELECTOR.search(selector) and (
                    any(float(value) < 0.95 for value in OPACITY.findall(body)) or GRAYSCALE.search(body)):
                add("dimmed-content", file, text, start, selector)
            if any(float(match.group(1) or match.group(2)) < 12 for match in TINY_FONT.finditer(body)):
                add("tiny-font", file, text, start, selector)
            if TRANSITION_ALL.search(body):
                add("transition-all", file, text, start, selector)
            if CLIP_TEXT.search(body):
                add("gradient-text", file, text, start, selector)
            hexes = HEX.findall(body)
            if hexes and not selector.startswith(":root"):
                for value in hexes:
                    add("hex-color", file, text, start, f"{selector} {value.lower()}")

    for path in sorted((CONSOLE_DIR / "templates").glob("*.html")):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r'style="([^"]*)"', text):
            if any(float(size.group(1) or size.group(2)) < 12 for size in TINY_FONT.finditer(match.group(1))):
                add("tiny-font", path.relative_to(CONSOLE_DIR.parent).as_posix(), text, match.start(), match.group(0)[:60])

    scripts = sorted((CONSOLE_DIR / "static").glob("*.js")) + sorted((CONSOLE_DIR / "templates").glob("*.html"))
    for path in scripts:
        if ".min." in path.name:
            continue
        raw = path.read_text(encoding="utf-8")
        text = _strip_js_comments(raw)
        file = path.relative_to(CONSOLE_DIR.parent).as_posix()
        for match in NATIVE_CALL.finditer(text):
            name = match.group(2)
            before = text[max(0, match.start() - 12):match.start()]
            if re.search(r"function\s*$", before):
                continue
            # 文件里自己定义了同名函数（如 boyi_feedback.js 的 confirm）时，只有 window.xxx 才是浏览器自带的。
            local = re.search(rf"function\s+{name}\s*\(|(?:const|let|var)\s+{name}\s*=", text)
            if local and not match.group(1):
                continue
            # 只在后台弹窗组件或 <dialog> 不可用时才走到的退路，单独统计，不算违规。
            line_start = match.start()
            for _ in range(3):  # 本行和前两行
                line_start = text.rfind("\n", 0, max(line_start - 1, 0)) + 1
            context = text[line_start:text.find("\n", match.end())]
            rule = "native-dialog-fallback" if re.search(r"BoyiFeedback|showModal", context) else "native-dialog"
            add(rule, file, text, match.start(), f"window.{name}")
    return findings
