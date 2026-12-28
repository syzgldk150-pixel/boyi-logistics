"""The reviewed Ronghui printQS drawing primitives, in 300 dpi GP-1334D dots.

No HTML engine, script, URL, printer commands or paths come from a waybill.
The output is one opaque monochrome TSPL graphic, including both codes.
"""

import base64
import io
import re
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont
import zxingcpp

DPI = 300
WIDTH, HEIGHT = (round(mm * DPI / 25.4) for mm in (75, 90))
PAGE = [0, "75mm", "90mm", "CreateCustomPage"]
# ISO 15417 Code 128 patterns in module widths. The original specifies subset A
# (no numeric compression) for regular bills and automatic selection for HR.
_PATTERNS = """
212222 222122 222221 121223 121322 131222 122213 122312 132212 221213
221312 231212 112232 122132 122231 113222 123122 123221 223211 221132
221231 213212 223112 312131 311222 321122 321221 312212 322112 322211
212123 212321 232121 111323 131123 131321 112313 132113 132311 211313
231113 231311 112133 112331 132131 113123 113321 133121 313121 211331
231131 213113 213311 213131 311123 311321 331121 312113 312311 332111
314111 221411 431111 111224 111422 121124 121421 141122 141221 112214
112412 122114 122411 142112 142211 241211 221114 413111 241112 134111
111242 121142 121241 114212 124112 124211 411212 421112 421211 212141
214121 412121 111143 111341 131141 114113 114311 411113 411311 113141
114131 311141 411131 211412 211214 211232 2331112
""".split()


def dots(value):
    return round(value * DPI / 96)


def _barcode(kind, code, width, height):
    if not re.fullmatch(r"[A-Z0-9-]{4,40}", code):
        raise ValueError("invalid barcode")
    if kind == "128A":
        values = [103, *(ord(c) - 32 for c in code)]
        check = (103 + sum(i * n for i, n in enumerate(values[1:], 1))) % 103
        modules = bytes(
            (i % 2) * 255 for n in (*values, check, 106)
            for i, count in enumerate(_PATTERNS[n]) for _ in range(int(count))
        )
        image = Image.frombytes("L", (len(modules), 1), modules)
    elif kind == "128Auto":
        image = Image.fromarray(zxingcpp.write_barcode(zxingcpp.BarcodeFormat.Code128, code, quiet_zone=0))
    else:
        raise ValueError("unknown symbology")
    scale = width // image.width
    if scale < 2:
        raise ValueError("barcode too wide")
    return image.resize((image.width * scale, height), Image.Resampling.NEAREST)


def _qr(uri, width, height):
    prefix = "data:image/jpeg;base64,"
    if not uri.startswith(prefix) or len(uri) > 300_000:
        raise ValueError("invalid QR artwork")
    with Image.open(io.BytesIO(base64.b64decode(uri[len(prefix):], validate=True)), formats=["JPEG"]) as source:
        if max(source.size) > 2048:
            raise ValueError("oversize artwork")
        return source.convert("L").resize((width, height), Image.Resampling.LANCZOS)


@lru_cache(maxsize=48)
def _font(path, size):
    return ImageFont.truetype(str(path), size, layout_engine=ImageFont.Layout.BASIC)


def _lines(value, font, width, spacing):
    line, used = "", 0
    for char in value.replace("\r\n", "\n").replace("\r", "\n"):
        advance = font.getlength(char) + spacing
        if char == "\n" or (line and used + advance - spacing > width):
            yield line
            line, used = "", 0
        if char != "\n":
            line += char
            used += advance
    if line:
        yield line


# Some original text boxes extend beyond the right edge or into another column.
# The boundaries below are the next field/rule in printQS, in 96 dpi units.
def _bounds(top, left, width, height):
    right, bottom = min(dots(left + width), WIDTH - 2), min(dots(top + height), HEIGHT)
    if top in (68, 115) and left < 115:
        right = dots(114)
    if top in (84, 131):
        bottom = dots(110 if top == 84 else 159)
    if top in (214, 225, 237, 249) and left < 100:
        right = dots(99)
    if top == 265:
        bottom = dots(287)
    if top == 290 and left < 80:
        bottom = dots(327)
    if top == 329 and left < 140:
        right = dots(139)
    return right - dots(left), bottom - dots(top)


def _text(draw, font_path, args, style):
    top, left, width, height, value = args
    if not isinstance(value, str) or len(value) > 2048 or style.get("FontName") != "黑体":
        raise ValueError("invalid text")
    if not value.strip():
        return
    size = round(style["FontSize"] * DPI / 72)
    spacing = dots(style.get("LetterSpacing", 0))
    bold = int(style.get("Bold", 0))
    center = style.get("Alignment") == 2
    w, h = _bounds(top, left, width, height)
    # Short one-line boxes in the source specify less than one em. Preserve
    # the original baseline. Fit long addresses/remarks to the available rows.
    h = max(h, size)
    wrap = top in (84, 131, 265) or (top == 290 and left < 80)
    for pixels in range(size, min(size, 19) - 1, -1):
        font = _font(font_path, pixels)
        advance = max(pixels + 1, round(pixels * 1.16 + dots(style.get("LineSpacing", 0))))
        lines = list(_lines(value, font, w, spacing))
        if (wrap or len(lines) == 1) and (len(lines) - 1) * advance + pixels <= h:
            break
    else:
        raise ValueError("text does not fit")
    for i, line in enumerate(lines):
        x, y = dots(left), dots(top) + i * advance
        if center:
            x += (dots(width) - font.getlength(line) - (len(line) - 1) * spacing) / 2
        if spacing:
            for char in line:
                draw.text((round(x), y), char, font=font, fill=0, stroke_width=bold)
                x += font.getlength(char) + spacing
        else:
            draw.text((x, y), line, font=font, fill=0, stroke_width=bold)


def _badge(draw, font_path, args):
    top, left, width, height, markup = args
    # HTML is never interpreted. Only the single literal span is printable.
    match = re.fullmatch(r'<div id="printContent" style="[^"<>]+"><span>([^<>]{1,30})</span></div>', markup)
    if not match or top not in (1, 26, 43):
        raise ValueError("invalid badge")
    value = match[1]
    size = 10 if top == 26 else 14
    x, y, w = dots(left), dots(top), dots(width)
    h = dots(min(height, {1: 22, 26: 13, 43: 20}[top]))
    font = _font(font_path, dots(size))
    if font.getlength(value) > w:
        raise ValueError("badge overflow")
    draw.rectangle((x, y, x + w - 1, y + h - 1), fill=0)
    draw.text((x + w // 2, y + h // 2), value, font=font, fill=255, anchor="mm")


def render(calls, font_path):
    if not isinstance(calls, list) or not 1 <= len(calls) <= 220 or calls[:3] != [
        ["PRINT_INITA", ["0mm", "0mm", "80mm", "100mm", "print"]],
        ["SET_PRINT_PAGESIZE", PAGE], ["NEWPAGE", []],
    ] or calls[-1] != ["SET_PREVIEW_WINDOW", [1, 2, 0, 550, 800, ""]]:
        raise ValueError("invalid page")
    image = Image.new("L", (WIDTH, HEIGHT), 255)
    draw = ImageDraw.Draw(image)
    code, titles, artwork = None, [], 0
    index = 3
    while index < len(calls) - 1:
        kind, args = calls[index]
        index += 1
        style = {}
        while index < len(calls) and calls[index][0] == "SET_PRINT_STYLEA":
            target, key, val = calls[index][1]
            if target != 0 or key in style or key not in {
                "FontName", "FontSize", "Bold", "Alignment", "LetterSpacing", "LineSpacing",
                "FontColor", "ShowBarText", "Stretch",
            }:
                raise ValueError("unexpected drawing style")
            style[key] = val
            index += 1
        if any(type(v) not in (int, float) or not 0 <= v <= 360 for v in args[:4]):
            raise ValueError("invalid coordinates")
        y, x, w, h = map(dots, args[:4])
        if kind == "ADD_PRINT_TEXT":
            if style.get("FontSize") not in (5, 7, 9, 10, 12) or style.get("Bold") not in (0, 1):
                raise ValueError("invalid font")
            if style.get("LetterSpacing", 0) not in (0, 3) or style.get("LineSpacing", 0) not in (0, -3):
                raise ValueError("invalid spacing")
            if args[0] in (3, 25, 193):
                titles.append(args[4])
            _text(draw, font_path, args, style)
        elif kind == "ADD_PRINT_LINE" and args[4:] == [0, 1]:
            draw.line((x, y, h, w), fill=0, width=dots(1))
        elif kind == "ADD_PRINT_HTM":
            _badge(draw, font_path, args)
        elif kind == "ADD_PRINT_BARCODE" and code is None and style == {"ShowBarText": 0}:
            code = args[5]
            image.paste(_barcode(args[4], code, w, h), (x, y))
        elif kind == "ADD_PRINT_IMAGE" and not artwork and style == {"Stretch": 1}:
            image.paste(_qr(args[4], w, h), (x, y))
            artwork += 1
        else:
            raise ValueError("unsupported drawing command")
    if not code or titles != ["签收联", code, code] or artwork != 1:
        raise ValueError("wrong copy")
    mono = image.point(lambda p: 255 if p >= 161 else 0, mode="1")
    symbols = zxingcpp.read_barcodes(mono.convert("L"))
    if [s.text for s in symbols if s.format == zxingcpp.BarcodeFormat.Code128] != [code] or not any(
        s.format == zxingcpp.BarcodeFormat.QRCode for s in symbols
    ):
        raise ValueError("unreadable label")
    return mono


def test_page(font_path):
    image = Image.new("1", (WIDTH, HEIGHT), 1)
    draw = ImageDraw.Draw(image)
    draw.rectangle((12, 12, WIDTH - 13, HEIGHT - 13), outline=0, width=3)
    for y, label, size in ((155, "博益派送 · 门店打印测试", 55), (305, "GP-1334D   300 dpi", 42),
                           (400, "TSPL   75 × 90 mm", 42), (780, "测试页，不用于签收", 46)):
        draw.text((WIDTH // 2, y), label, fill=0, font=_font(font_path, size), anchor="mm")
    return image


def tspl(image):
    if image.mode != "1" or image.size != (WIDTH, HEIGHT):
        raise ValueError("invalid monochrome label")
    # Preserve the station's calibrated media sensor, tear-off, speed and heat.
    # TSPL mode 0 overwrites; 1 = white. Keep the two unused bits white.
    padded = Image.new("1", ((WIDTH + 7) // 8 * 8, HEIGHT), 1)
    padded.paste(image)
    header = (f"SIZE 75 mm,90 mm\r\nDIRECTION 1,0\r\nREFERENCE 0,0\r\nCLS\r\n"
              f"BITMAP 0,0,{padded.width // 8},{HEIGHT},0,")
    return header.encode("ascii") + padded.tobytes() + b"\r\nPRINT 1,1\r\n"
