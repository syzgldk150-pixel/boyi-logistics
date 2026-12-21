"""Compatibility checks for plain single- and multi-sheet finance exports."""

from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import load_workbook

from shared.finance import xlsx


def test_single_sheet_keeps_default_name_and_text_at_xml_escape_boundary():
    text = "a" * 32766 + "&Z"
    data = xlsx.write_xlsx("", [["备注"], ["\x00" + text]])
    book = load_workbook(BytesIO(data))
    assert book.sheetnames == ["Sheet1"]
    assert book.active["A2"].value == text[:32767]
    assert xlsx.read_xlsx_rows(data) == [["备注"], [text[:32767]]]


def test_extra_sheet_keeps_primary_first_and_formats_each_sheet():
    details = iter([["项目", "金额"], ["=1+2", Decimal("-12.30")], ["<备注>&", None]])
    data = xlsx.write_xlsx(
        "汇总",
        [["编号", "金额"], ["0001", Decimal("0.00")]],
        widths=(20, 15),
        extra_sheets=[('项目/"A"&B', details, (26, 19))],
    )
    assert xlsx.read_xlsx_rows(data) == [["编号", "金额"], ["0001", "0.00"]]
    book = load_workbook(BytesIO(data))
    assert book.sheetnames == ["汇总", '项目_"A"&B']
    first, second = book.worksheets
    for sheet in book:
        assert sheet.freeze_panes == "A2"
        assert sheet["A1"].font.bold
        assert sheet["B2"].number_format == "#,##0.00"
        assert sheet["B2"].data_type == "n"
    assert first.column_dimensions["A"].width == 20
    assert second.column_dimensions["A"].width == 26
    assert first["B2"].value == 0
    assert second["B2"].value == -12.3
    assert second["A2"].value == "=1+2" and second["A2"].data_type == "s"
    assert second["A3"].value == "<备注>&" and second["B3"].value is None


@pytest.mark.parametrize(("first", "second"), [("a", "A"), ("A:B", "A/B"), ("a" * 31, "a" * 32)])
def test_reject_duplicate_names_after_normalization(first, second):
    with pytest.raises(ValueError, match="名称重复"):
        xlsx.write_xlsx(first, [], extra_sheets=[(second, [], ())])


def test_reject_excess_columns_in_sheet_data_or_widths():
    with pytest.raises(ValueError, match="列数超过 16384"):
        xlsx.write_xlsx("主表", [[None] * 16385])
    with pytest.raises(ValueError, match="列数超过 16384"):
        xlsx.write_xlsx("主表", [], extra_sheets=[("附表", [], [10] * 16385)])


def test_reject_excess_rows_including_header(monkeypatch):
    assert xlsx._MAX_SHEET_ROWS == 1_048_576
    monkeypatch.setattr(xlsx, "_MAX_SHEET_ROWS", 2)
    with pytest.raises(ValueError, match="行数超过 2"):
        xlsx.write_xlsx("主表", [], extra_sheets=[("附表", iter([["表头"], [1], [2]]), ())])
