"""横向打印的整期新湘账单。中文字体只嵌入当前文档使用的字形。"""

from functools import lru_cache
from io import BytesIO
from pathlib import Path
from threading import Lock, Thread

from reportlab.lib.pagesizes import A3, landscape
from reportlab.pdfgen.canvas import Canvas

from shared.xinxiang_reconciliation import COLUMNS, RATES, validate_statement

_PAGE = landscape(A3)
_W, _H = _PAGE
_MARGIN = 28
_INNER = _W - 2 * _MARGIN
_WIDTHS = (138, 73, 96, 73, 96, 104, 62, 63, 42, 67, 67, 60, 64, 75, 58)
_NUMERIC = {"件数", "结算重量", "录单运费", "到付款"}
_NAVY, _GREEN = "#173652", "#096956"
_BODY, _LEADING = 9.4, 13
_TOP, _BOTTOM = _H - 145, 46
# ReportLab 的 TTFont 使用全局注册表，不能同时用同一实例生成多份文档。
_RENDER = Lock()


class PdfLayoutError(ValueError):
    """此预览仍可用于 Excel，只是无法无损输出到 PDF。"""


@lru_cache(maxsize=1)
def _font():
    from fontTools.ttLib import TTFont
    from reportlab.pdfbase import pdfmetrics, ttfonts

    # 沿用控制台已随包发布的思源黑体，无需远程加载或依赖收件方的本地字体。
    path = Path(__file__).resolve().parents[1] / "static/assets/fonts/SourceHanSansCN-VF.ttf.woff2"
    binary = BytesIO()
    with TTFont(path, lazy=True, recalcBBoxes=False) as font:
        for table in ("gvar", "fvar", "avar", "HVAR", "VVAR", "STAT", "GSUB", "GPOS", "GDEF", "BASE"):
            del font[table]
        font.flavor = None
        font.save(binary)
    binary.seek(0)
    embedded = ttfonts.TTFont("XinxiangSourceHan", binary)
    pdfmetrics.registerFont(embedded)
    return embedded


@lru_cache(maxsize=1)
def prepare_pdf_font():
    """首次查单时并行解压字体，查询与 Excel 不等候 PDF，也不传入任何运单数据。"""
    def load():
        with _RENDER:
            _font()

    Thread(target=load, daemon=True, name="xinxiang-font").start()


def _columns():
    x = _MARGIN
    for name, units in zip(COLUMNS, _WIDTHS, strict=True):
        width = _INNER * units / sum(_WIDTHS)
        yield name, x, width
        x += width


def _lines(value, width, name):
    """按实际字宽断行。拒绝缺字和过高的记录，防止静默截断。"""
    widths = _font().face.charWidths
    lines, line, used = [], "", 0
    for char in value.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " "):
        if char != "\n" and (ord(char) not in widths or ord(char) > 0xFFFF):
            raise PdfLayoutError(f"{name}含 PDF 字体无法显示的字符，请导出 Excel。")
        advance = widths.get(ord(char), 0) * _BODY / 1000
        if char == "\n" or used + advance > width - 12:
            lines.append(line)
            line, used = "", 0
            if char == "\n":
                continue
        line += char
        used += advance
    return lines + [line]


def _text(canvas, x, y, text, *, size=_BODY, color=_NAVY, bold=False, right=False, limit=None):
    font = _font()
    width = font.stringWidth(text, size)
    if limit and width > limit:
        size *= limit / width
        width = limit
        if size < 8:
            raise PdfLayoutError("汇总数据过长，无法在 PDF 中完整显示，请导出 Excel。")
    canvas.setFont(font.fontName, size)
    canvas.setFillColor(color)
    canvas.setStrokeColor(color)
    # 源字体默认字重为 250，少量同色描边使小字在纸上也能看清。
    canvas.setLineWidth(size * (0.034 if bold else 0.015))
    canvas.drawString(x - width if right else x, y, text, mode=2)


def _header(canvas, statement):
    s = statement["summary"]
    _text(canvas, _MARGIN, _H - 41, "新湘对账", size=21, bold=True)
    _text(canvas, _MARGIN + 101, _H - 40, "韵达寄件结账单", size=12)
    period = f'寄件日期    {statement["start"]}   至   {statement["end"]}'
    _text(canvas, _W - _MARGIN, _H - 40, period, size=11, right=True)
    metrics = (
        ("录单运费合计（元）", "cost"),
        (f'件数费    {s["pieces"]} 件 × {RATES["piece"]} 元', "piece_fee"),
        (f'开单费    {s["orders"]} 单 × {RATES["order"]} 元', "order_fee"),
        (f'重量费    {s["weight"]} kg × {RATES["weight"]} 元', "weight_fee"),
        ("整期结账金额（元）", "total"),
    )
    width = _INNER / len(metrics)
    for i, (label, key) in enumerate(metrics):
        x = _MARGIN + i * width
        total = key == "total"
        canvas.setFillColor(_GREEN if total else "#ECF2F7")
        canvas.rect(x, _H - 107, width, 52, fill=1, stroke=0)
        color = "#FFFFFF" if total else _NAVY
        _text(canvas, x + 12, _H - 73, label, size=10, color=color, limit=width - 22)
        _text(canvas, x + 12, _H - 97, s[key], size=16, color=color, bold=True, limit=width - 22)
    canvas.setFillColor(_NAVY)
    canvas.rect(_MARGIN, _TOP, _INNER, 25, fill=1, stroke=0)
    for key, x, width in _columns():
        right = key in _NUMERIC
        _text(canvas, x + width - 6 if right else x + 6, _TOP + 9, key, color="#FFFFFF", bold=True, right=right)
    _text(canvas, _MARGIN, 25, "录单运费取自韵达每单总金额。到付款仅供核对。各项汇总后，结账金额四舍五入到分。", size=9)
    _text(canvas, _W - _MARGIN, 25, f"第 {canvas.getPageNumber()} 页", right=True, size=9)


def build_xinxiang_pdf(statement: dict) -> bytes:
    validate_statement(statement)
    output = BytesIO()
    with _RENDER:
        canvas = Canvas(output, pagesize=_PAGE, pageCompression=1)
        canvas.setTitle(f'新湘对账 {statement["start"]} 至 {statement["end"]}')
        _header(canvas, statement)
        top = _TOP
        for index, row in enumerate(statement["rows"]):
            cells = [(key, x, width, _lines(row[key], width, key)) for key, x, width in _columns()]
            height = max(len(cell[-1]) for cell in cells) * _LEADING + 10
            if height > _TOP - _BOTTOM:
                raise PdfLayoutError(f"第 {index + 1} 条明细超过一页，请导出 Excel。")
            if top - height < _BOTTOM:
                canvas.showPage()
                _header(canvas, statement)
                top = _TOP
            if index % 2:
                canvas.setFillColor("#F1F5F9")
                canvas.rect(_MARGIN, top - height, _INNER, height, fill=1, stroke=0)
            for key, x, width, lines in cells:
                right = key in _NUMERIC
                y = top - (height - len(lines) * _LEADING) / 2 - 10
                for line in lines:
                    _text(canvas, x + width - 6 if right else x + 6, y, line, right=right)
                    y -= _LEADING
            top -= height
        canvas.save()
    return output.getvalue()
