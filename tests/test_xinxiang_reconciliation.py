"""用合成运单核对新湘结账、Excel 单元格与 PDF 各页内容。"""

from decimal import Decimal
from io import BytesIO
import re

import pytest
from openpyxl import load_workbook

from console.services.xinxiang_workbook import build_xinxiang_workbook
from shared.xinxiang_reconciliation import COLUMNS, PICKERS, build_statement, parse_day, settlement_adjustment

START = "2026-01-31"
END = "2026-02-01"


def _shipment(code="TEST-A", **changes):
    return {
        "运单编号": code, "寄件人": "测试寄件人", "寄件手机": "000001", "收货人": "测试收货人",
        "收货电话": "000002", "货物名称": "样品", "包装类型": "纸箱", "派送方式": "派送",
        "件数": "3", "结算重量": "10.50", "录单运费": "15.00", "支付类型": "到付",
        "到付款": "80.00", "发件日期": START, "取件员": PICKERS[0],
        "运费": "100.00", "收件地址": "不能出现在账单中的测试字段",
        **changes,
    }


def _statement(*rows, **kwargs):
    return build_statement(rows, start=START, end=END, **kwargs)


def test_combined_period_uses_cost_and_counts_each_number_once():
    first = _shipment()
    same = _shipment(结算重量="10.5", 件数="3.0")
    other = _shipment("TEST-B", 取件员=PICKERS[1], 发件日期=END, 录单运费="1,005.00")
    result = _statement(first, same, other, _shipment("TEST-OTHER", 取件员="测试其他人员"))
    assert result["status"] == "ready"
    assert not result["errors"]
    assert [row["运单编号"] for row in result["rows"]] == ["TEST-A", "TEST-B"]
    assert [tuple(row) for row in result["rows"]] == [COLUMNS, COLUMNS]
    assert all(isinstance(value, str) for row in result["rows"] for value in row.values())
    assert first["结算重量"] == "10.50"
    assert result["summary"] == {
        "orders": 2, "pieces": 6, "weight": "21", "cost": "1020.00",
        "piece_fee": "3.60", "order_fee": "2.40", "weight_fee": "0.63", "total": "1026.63",
    }


def test_final_rounding_only_and_genuine_zero_values():
    result = _statement(_shipment(录单运费=0, 到付款=0, 结算重量="10.50"))
    assert result["summary"]["total"] == "3.32"
    assert result["summary"]["weight_fee"] == "0.315"
    assert result["summary"]["cost"] == result["rows"][0]["到付款"] == "0.00"
    # Rounding each fee component separately would charge an extra cent.
    fine = _statement(_shipment(录单运费="0.005", 结算重量="0.2", 到付款=""))
    assert fine["summary"]["cost"] == "0.005"
    assert fine["summary"]["weight_fee"] == "0.006"
    assert fine["summary"]["total"] == "3.01"
    assert fine["rows"][0]["到付款"] == ""
    zero = _statement(_shipment(录单运费="0.00", 结算重量=0))
    assert zero["summary"]["weight"] == "0"
    assert zero["summary"]["total"] == "3.00"


@pytest.mark.parametrize("gross,billed,freight,delta", [
    ("13.006", "13.01", "0.005", "0.00"),
    ("13.021", "13.02", "-0.006", "0.00"),
    ("13.021", "13.02", "-0.011", "-0.01"),
    ("13.0049", "13.00", "0.0001", "0.01"),
    ("108.60", "108.60", "-2.00", "-2.00"),
])
def test_adjustment_rounds_original_receivable_before_subtracting_postings(gross, billed, freight, delta):
    result = settlement_adjustment(Decimal(freight), Decimal(gross), Decimal(billed))
    assert result["total"] == delta and Decimal(result["cost"]) == Decimal(freight)
    assert Decimal(result.get("carry", 0)) == Decimal(gross) - Decimal(billed)


@pytest.mark.parametrize("field, value", [
    ("取件员", None), ("取件员", "**"), ("取件员", []), ("运单编号", {}), ("运单编号", " "), ("件数", False),
    ("件数", "-1"), ("件数", "2.4"), ("结算重量", None), ("结算重量", "-10"),
    ("结算重量", "NaN"), ("录单运费", "*"), ("录单运费", "1,22"), ("录单运费", "Infinity"),
    ("到付款", "未获取"), ("发件日期", "2026-02-30"), ("发件日期", "2026-02-02"),
])
def test_invalid_record_blocks_partial_totals_but_preserves_other_rows(field, value):
    invalid = _shipment("TEST-B")
    invalid[field] = value
    result = _statement(_shipment(), invalid)
    assert result["status"] == "incomplete" and result["errors"]
    assert result["summary"] is None
    assert [row["运单编号"] for row in result["rows"]] == ["TEST-A"]
    with pytest.raises(ValueError):
        build_xinxiang_workbook(result)


def test_conflicting_duplicate_does_not_select_one_candidate():
    result = _statement(_shipment(), _shipment(取件员=PICKERS[1]), _shipment("TEST-B"))
    assert result["status"] == "incomplete"
    assert result["summary"] is None and result["errors"]
    assert [row["运单编号"] for row in result["rows"]] == ["TEST-B"]


def test_same_number_given_to_an_excluded_picker_requires_review_in_either_order():
    rows = [_shipment(), _shipment(取件员="测试其他人员")]
    for result in (_statement(*rows), _statement(*reversed(rows))):
        assert result["status"] == "incomplete"
        assert result["summary"] is None and not result["rows"]
        assert "取件员" in result["errors"][0]


def test_empty_and_source_failure_are_distinct_and_neither_exports():
    empty = _statement(_shipment(取件员="测试其他人员"))
    failed = _statement(errors=["普通寄件查询失败"])
    partial = _statement(_shipment(), errors=["填仓查询失败"])
    assert empty["status"] == "empty" and not empty["errors"]
    assert failed["status"] == partial["status"] == "incomplete"
    assert failed["errors"] == ["普通寄件查询失败"]
    assert partial["rows"] and partial["errors"] == ["填仓查询失败"]
    for result in (empty, failed, partial):
        assert result["summary"] is None
        with pytest.raises(ValueError):
            build_xinxiang_workbook(result)


def test_period_is_strict_and_inclusive():
    assert parse_day("2024-02-29").isoformat() == "2024-02-29"
    for invalid in ("2026-02-29", "20260201", "", None):
        with pytest.raises(ValueError):
            parse_day(invalid)
    with pytest.raises(ValueError):
        build_statement([], start=END, end=START)
    assert build_statement([_shipment()], start=START, end=START)["status"] == "ready"


def test_excel_round_trip_preserves_text_and_uses_whole_query_beyond_500_rows():
    rows = [_shipment(f"{i:018d}", 取件员=PICKERS[i % 2]) for i in range(501)]
    rows[0].update(货物名称="=1+1", 包装类型="#N/A", 到付款="", 寄件手机="+000000")
    statement = _statement(*rows)
    book = load_workbook(BytesIO(build_xinxiang_workbook(statement)))
    assert book.sheetnames == ["新湘对账"]
    sheet = book.active
    assert sheet.freeze_panes == "B5" and sheet.auto_filter.ref == "A4:O505"
    assert sheet.max_row == 506
    assert tuple(c.value for c in sheet[4]) == (
        "运单编号", "寄件人", "寄件手机", "收货人", "收货电话", "货物名称", "包装类型", "派送方式",
        "件数", "结算重量", "录单运费", "支付类型", "到付款", "发件日期", "取件员",
    )
    assert [sheet.cell(i, 1).value for i in range(5, 506)] == [row["运单编号"] for row in rows]
    assert START in sheet["I1"].value and END in sheet["I1"].value
    assert [sheet[k].value for k in ("A3", "D3", "G3", "J3", "M3")] == [7515, 901.8, 601.2, 157.815, 9175.82]
    assert [sheet[k].value for k in ("I506", "J506", "K506")] == [1503, 5260.5, 7515]
    assert [sheet[k].value for k in ("C5", "E5", "F5", "G5", "M5", "O5")] == [
        "+000000", "000002", "=1+1", "#N/A", None, PICKERS[0],
    ]
    assert all(sheet[k].data_type == "s" for k in ("A5", "C5", "E5", "F5", "G5"))
    assert all(sheet[k].data_type == "n" for k in ("I5", "J5", "K5", "M6", "M3"))
    assert sheet["M6"].value == 80
    assert not any(c.data_type == "f" for row in sheet for c in row)
    book.close()


def test_excel_refuses_a_changed_snapshot():
    result = _statement(_shipment())
    result["rows"][0]["件数"] = "10"
    with pytest.raises(ValueError, match="不一致"):
        build_xinxiang_workbook(result)


def test_excel_never_silently_changes_precise_amounts():
    amount = "123456789012345.26"
    statement = _statement(_shipment(录单运费=amount, 结算重量="0.000000000001"))
    book = load_workbook(BytesIO(build_xinxiang_workbook(statement)))
    sheet = book.active
    assert sheet["K5"].value == sheet["A3"].value == sheet["K6"].value == amount
    assert sheet["M3"].value == statement["summary"]["total"] == "123456789012348.26"
    assert sheet["J5"].value == "0.000000000001"
    book.close()


@pytest.mark.parametrize("value", ["样品\x00X", "样品\ud800X", "样品\uffffX", "样" * 32768],
                         ids=("control", "surrogate", "noncharacter", "too-long"))
def test_excel_does_not_silently_strip_or_truncate_platform_text(value):
    result = _statement(_shipment(货物名称=value))
    with pytest.raises(ValueError, match="货物名称.*Excel"):
        build_xinxiang_workbook(result)


def test_pdf_matches_excel_across_pages_and_preserves_contacts_and_long_codes():
    from pypdf import PdfReader

    from console.services.xinxiang_pdf import build_xinxiang_pdf

    rows = [
        _shipment(
            f"00997{i:018d}", 取件员=PICKERS[i % 2], 发件日期=START if i < 48 else END,
            寄件人=f"寄方样本{i:03d}号", 收货人=f"收方样本{i:03d}号",
            寄件手机=f"0010{i:04d}", 收货电话=f"0020{i:04d}",
        ) for i in range(97)
    ]
    rows[0]["寄件人"] = "测试物流设备有限公司收发室"
    rows[-1]["收货人"] = "测试包装材料有限公司验收部"
    statement = _statement(*rows)
    book = load_workbook(BytesIO(build_xinxiang_workbook(statement)))
    sheet = book.active
    headers = tuple(c.value for c in sheet[4])
    contacts = list(sheet.iter_rows(min_row=5, max_row=sheet.max_row - 1, max_col=5, values_only=True))
    summary = statement["summary"]
    fees = {"A3": "cost", "D3": "piece_fee", "G3": "order_fee", "J3": "weight_fee", "M3": "total"}
    for cell, key in fees.items():
        assert Decimal(str(sheet[cell].value)) == Decimal(summary[key])
    book.close()
    assert summary["weight_fee"] == "30.555" and summary["total"] == "1776.56"
    assert headers == COLUMNS and len(contacts) == len(rows)

    pdf = PdfReader(BytesIO(build_xinxiang_pdf(statement)))
    assert len(pdf.pages) > 1
    codes = []
    for page in pdf.pages:
        assert page.mediabox.width > page.mediabox.height
        # PDF 表格会在单元格内折行，且金额可以带千位分隔符。
        text = "".join(page.extract_text().split()).replace(",", "")
        heading = text.partition("运单编号")[0]
        assert START in heading and END in heading
        assert all(summary[key] in heading for key in fees.values())
        assert all(item in heading for item in ("291件×0.6", "97单×1.2", "1018.5kg×0.03"))
        assert all(header in text for header in headers)
        page_codes = re.findall(r"00997[0-9]{18}", text)
        assert page_codes
        for code in page_codes:
            expected = contacts[len(codes)]
            assert code == expected[0]
            assert all(value in text for value in expected[1:])
            codes.append(code)
    assert codes == [row["运单编号"] for row in rows]


def test_pdf_refuses_empty_partial_and_inconsistent_statements():
    from console.services.xinxiang_pdf import build_xinxiang_pdf

    changed_total = _statement(_shipment())
    changed_total["summary"]["total"] = "0.00"
    changed_rows = _statement(_shipment())
    changed_rows["rows"][0]["件数"] = "20"
    for invalid in (_statement(), _statement(_shipment(), errors=["填仓查询失败"]), changed_total, changed_rows):
        with pytest.raises(ValueError):
            build_xinxiang_pdf(invalid)


def test_workbook_round_trip_and_reject_edited_or_unusable_values():
    from console.services.xinxiang_workbook import read_xinxiang_workbook
    from shared.finance import FinanceValidationError

    bill = _statement(_shipment("000000000000000123"), _shipment("00999", 件数="0", 结算重量="0", 录单运费="0"))
    raw = build_xinxiang_workbook(bill)
    assert read_xinxiang_workbook(raw) == bill
    for key, value in (("A5", 123), ("A5", "00999"), ("K5", "=1+1"), ("J5", "1"), ("O5", "其他"),
                       ("I7", 5), ("A7", "合计  ·  6 单"), ("M3", 1), ("O4", "未知列"), ("I1", "无日期")):
        wb = load_workbook(BytesIO(raw))
        wb.active[key] = value
        updated = BytesIO()
        wb.save(updated)
        wb.close()
        with pytest.raises(FinanceValidationError):
            read_xinxiang_workbook(updated.getvalue())
    with pytest.raises(FinanceValidationError):
        read_xinxiang_workbook(b"not an excel workbook")
