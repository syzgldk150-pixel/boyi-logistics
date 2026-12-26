"""从已核对的同一次查询生成新湘结账单，不重新访问韵达。"""

from decimal import Decimal
from io import BytesIO
import re

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from shared.xinxiang_reconciliation import COLUMNS, RATES, validate_statement

_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_WIDTHS = (23, 15, 19, 15, 19, 23, 14, 14, 10, 16, 16, 13, 15, 16, 13)
_DECIMAL = "#,##0.00########"
_COUNT = "#,##0"
_CENTER = Alignment(horizontal="center", vertical="center")
_RIGHT = Alignment(horizontal="right", vertical="center", indent=1)
_LEFT = Alignment(horizontal="left", vertical="center", indent=1)


def _fill(color: str) -> PatternFill:
    return PatternFill("solid", fgColor=color)


def _set_number(cell, value, number_format):
    # Excel 只保留 15 位有效数字，超出时以文本保全对账原值，不让金额尾数静默改变。
    number = Decimal(value)
    parts = number.as_tuple()
    if len(parts.digits) > 15 or parts.exponent < -10:
        cell.value = format(number, "f")
        cell.number_format = "@"
    else:
        cell.value = number
        cell.number_format = number_format


def _band(sheet, row, first, last, value, *, fill, color, size=11, number_format=None):
    sheet.merge_cells(start_row=row, end_row=row, start_column=first, end_column=last)
    cell = sheet.cell(row, first)
    cell.font = Font(name="微软雅黑", size=size, bold=True, color=color)
    cell.fill = fill
    cell.alignment = _CENTER
    if number_format:
        _set_number(cell, value, number_format)
    else:
        cell.value = value


def _header(sheet, statement):
    summary = statement["summary"]
    period = f'{statement["start"]} 至 {statement["end"]}'
    navy, pale, green = _fill("1B3652"), _fill("EBF2F8"), _fill("096956")
    _band(sheet, 1, 1, 8, "新湘对账  ·  韵达寄件结账单", fill=navy, color="FFFFFF", size=15)
    _band(sheet, 1, 9, 15, f"寄件日期  {period}", fill=navy, color="FFFFFF")
    fees = (
        ("录单成本（元）", "cost"),
        (f'件数费  ·  {summary["pieces"]} 件 × {RATES["piece"]} 元', "piece_fee"),
        (f'开单费  ·  {summary["orders"]} 单 × {RATES["order"]} 元', "order_fee"),
        (f'重量费  ·  {summary["weight"]} kg × {RATES["weight"]} 元', "weight_fee"),
        ("结账金额（元）", "total"),
    )
    for i, (label, key) in enumerate(fees):
        start = 1 + 3 * i
        color = "FFFFFF" if key == "total" else "1B3652"
        fill = green if key == "total" else pale
        _band(sheet, 2, start, start + 2, label, fill=fill, color=color)
        _band(sheet, 3, start, start + 2, summary[key], fill=fill, color=color,
              size=15, number_format=_DECIMAL)
    for index, (key, width) in enumerate(zip(COLUMNS, _WIDTHS), 1):
        sheet.column_dimensions[get_column_letter(index)].width = width
        cell = sheet.cell(4, index, key)
        cell.fill = navy
        cell.font = Font(name="微软雅黑", size=10, bold=True, color="FFFFFF")
        cell.alignment = _CENTER
    for i, height in enumerate((35, 24, 30, 25), 1):
        sheet.row_dimensions[i].height = height


def build_xinxiang_workbook(statement: dict) -> bytes:
    """只输出完整结果，拒绝空账、错误账及与预览不符的账单。"""
    validate_statement(statement)
    rows, summary = statement["rows"], statement["summary"]
    if len(rows) + 5 > 1_048_576:
        raise ValueError("明细超过 Excel 单表行数限制，请缩小查询日期范围。")

    book = Workbook()
    sheet = book.active
    sheet.title = "新湘对账"
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = "B5"
    sheet.auto_filter.ref = f"A4:O{len(rows) + 4}"
    sheet.print_title_rows = "1:4"
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A3
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    _header(sheet, statement)
    numeric = {"件数": _COUNT, "结算重量": _DECIMAL, "录单运费": _DECIMAL, "到付款": _DECIMAL}
    stripe = _fill("F3F7FB")
    for index, row in enumerate(rows, 5):
        sheet.row_dimensions[index].height = 21
        for column, key in enumerate(COLUMNS, 1):
            value = row[key]
            cell = sheet.cell(index, column)
            if index % 2 == 0:
                cell.fill = stripe
            if key in numeric and value:
                _set_number(cell, value, numeric[key])
                cell.alignment = _RIGHT
            else:
                # openpyxl 会直接截短过长内容。对账文件须保留显示原值或明确拒绝导出。
                if len(value) > 32_767 or _INVALID_XML.search(value):
                    raise ValueError(f"第 {index - 4} 条运单的{key}含 Excel 不支持的字符或超出长度限制。")
                # 指定纯文本，保留前导零，避免把货名等原始文本当作公式。
                cell.value = value
                cell.data_type = "s"
                cell.number_format = "@"
                cell.alignment = _LEFT

    last = len(rows) + 5
    sheet.row_dimensions[last].height = 26
    pale = _fill("DEF1EB")
    _band(sheet, last, 1, 8, f'合计  ·  {summary["orders"]} 单', fill=pale, color="095C4B")
    for column, key, fmt in ((9, "pieces", _COUNT), (10, "weight", _DECIMAL), (11, "cost", _DECIMAL)):
        cell = sheet.cell(last, column)
        _set_number(cell, summary[key], fmt)
        cell.fill = pale
        cell.font = Font(bold=True, color="095C4B")
        cell.alignment = _RIGHT
    _band(sheet, last, 12, 15, "到付款仅供核对，不另计入结账金额", fill=pale, color="095C4B")
    output = BytesIO()
    book.save(output)
    return output.getvalue()
