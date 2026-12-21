"""A minimal, dependency-free .xlsx writer for finance exports (plain tables).

Text is written as inline strings, amounts (``Decimal``/int) as numbers with a
two-decimal format, the first row bold. Enough for the bookkeeper's exports;
no formulas, merged cells or images.
"""

from __future__ import annotations

import io
import re
import zipfile
from decimal import Decimal
from typing import Any, Iterable, Sequence
from xml.sax.saxutils import escape, quoteattr

_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_MAX_SHEET_ROWS = 1_048_576
_MAX_SHEET_COLS = 16_384


def _column(index: int) -> str:
    name = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        name = chr(65 + rest) + name
    return name


def _text(value: str) -> str:
    return escape(_ILLEGAL.sub("", value)[:32767])


def _cell(ref: str, value: Any, *, header: bool) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        value = "是" if value else "否"
    if isinstance(value, (int, Decimal)) and not header:
        return f'<c r="{ref}" s="2"><v>{format(Decimal(value), "f")}</v></c>'
    style = ' s="1"' if header else ""
    return f'<c r="{ref}" t="inlineStr"{style}><is><t xml:space="preserve">{_text(str(value))}</t></is></c>'


def _worksheet(rows: Iterable[Sequence[Any]], widths: Sequence[int]) -> str:
    if len(widths) > _MAX_SHEET_COLS:
        raise ValueError(f"Excel 工作表列数超过 {_MAX_SHEET_COLS}")
    body = []
    for row_index, row in enumerate(rows, start=1):
        if row_index > _MAX_SHEET_ROWS:
            raise ValueError(f"Excel 工作表行数超过 {_MAX_SHEET_ROWS}")
        if len(row) > _MAX_SHEET_COLS:
            raise ValueError(f"Excel 工作表列数超过 {_MAX_SHEET_COLS}")
        cells = "".join(_cell(f"{_column(col)}{row_index}", value, header=row_index == 1) for col, value in enumerate(row))
        body.append(f'<row r="{row_index}">{cells}</row>')
    cols = "".join(f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths))
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
             '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
             '</sheetView></sheetViews>'
             + (f"<cols>{cols}</cols>" if cols else "") + f"<sheetData>{''.join(body)}</sheetData></worksheet>")


def write_xlsx(
    sheet_name: str,
    rows: Iterable[Sequence[Any]],
    *,
    widths: Sequence[int] = (),
    extra_sheets: Iterable[tuple[str, Iterable[Sequence[Any]], Sequence[int]]] = (),
) -> bytes:
    """Build a workbook with a frozen header on each sheet, keeping the primary sheet first."""

    sheets = [(sheet_name, rows, widths), *extra_sheets]
    names = set()
    sheet_refs, overrides, relationships = [], [], []
    for i, (title, _, _) in enumerate(sheets, start=1):
        name = _ILLEGAL.sub("", title).translate({ord(c): "_" for c in "[]:*?/\\"})
        name = name.strip("'")[:31].rstrip("'") or f"Sheet{i}"
        if name.casefold() in names:
            raise ValueError("Excel 工作表名称重复")
        names.add(name.casefold())
        sheet_refs.append(f'<sheet name={quoteattr(name)} sheetId="{i}" r:id="rId{i}"/>')
        overrides.append(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )
        relationships.append(
            f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{i}.xml"/>'
        )
    files = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            f'{"".join(overrides)}'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            '</Types>'),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>'),
        "xl/workbook.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets>{"".join(sheet_refs)}</sheets></workbook>'),
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'{"".join(relationships)}'
            f'<Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            '</Relationships>'),
        "xl/styles.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<numFmts count="1"><numFmt numFmtId="164" formatCode="#,##0.00"/></numFmts>'
            '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
            '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
            '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
            '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs>'
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
            '</styleSheet>'),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(path, content)
        for i, (_, sheet_rows, sheet_widths) in enumerate(sheets, start=1):
            archive.writestr(f"xl/worksheets/sheet{i}.xml", _worksheet(sheet_rows, sheet_widths))
    return buffer.getvalue()


_MAIN_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_MAX_PART_BYTES = 20 * 1024 * 1024


def _column_index(ref: str) -> int:
    index = 0
    for ch in ref:
        if not ch.isalpha():
            break
        index = index * 26 + (ord(ch.upper()) - 64)
    return index - 1


def read_xlsx_rows(data: bytes, *, max_rows: int = 5000, max_cols: int = 16) -> list[list[str]]:
    """Cell texts of the first worksheet (numbers as stored, e.g. ``"5000.5"``); no formulas evaluated.

    Enough to read back a sheet this module wrote, or the same sheet after
    Excel/WPS saved it (shared strings). Raises ``ValueError`` for anything else.
    """

    from xml.etree import ElementTree

    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("不是有效的 xlsx 文件") from None

    def part(name: str) -> bytes | None:
        try:
            info = archive.getinfo(name)
        except KeyError:
            return None
        if info.file_size > _MAX_PART_BYTES:
            raise ValueError("文件内容过大")
        return archive.read(info)

    shared: list[str] = []
    strings = part("xl/sharedStrings.xml")
    if strings:
        for item in ElementTree.fromstring(strings).iter(f"{_MAIN_NS}si"):
            shared.append("".join(t.text or "" for t in item.iter(f"{_MAIN_NS}t")))
    sheet_path = "xl/worksheets/sheet1.xml"
    workbook, rels = part("xl/workbook.xml"), part("xl/_rels/workbook.xml.rels")
    if workbook and rels:
        first = ElementTree.fromstring(workbook).find(f"{_MAIN_NS}sheets/{_MAIN_NS}sheet")
        rel_id = first.get(f"{_REL_NS}id") if first is not None else None
        for rel in ElementTree.fromstring(rels):
            if rel.get("Id") == rel_id:
                target = str(rel.get("Target") or "").lstrip("/")
                sheet_path = target if target.startswith("xl/") else f"xl/{target}"
    sheet = part(sheet_path)
    if sheet is None:
        raise ValueError("找不到工作表")
    rows: list[list[str]] = []
    for row in ElementTree.fromstring(sheet).iter(f"{_MAIN_NS}row"):
        if len(rows) >= max_rows:
            raise ValueError(f"行数超过 {max_rows}")
        values: list[str] = []
        for cell in row.iter(f"{_MAIN_NS}c"):
            col = _column_index(str(cell.get("r") or "")) if cell.get("r") else len(values)
            if col < 0 or col >= max_cols:
                continue
            kind = cell.get("t")
            if kind == "inlineStr":
                text = "".join(t.text or "" for t in cell.iter(f"{_MAIN_NS}t"))
            else:
                node = cell.find(f"{_MAIN_NS}v")
                text = node.text or "" if node is not None else ""
                if kind == "s":
                    text = shared[int(text)] if text.isdigit() and int(text) < len(shared) else ""
            values.extend([""] * (col + 1 - len(values)))
            values[col] = text.strip()
        rows.append(values)
    return rows
