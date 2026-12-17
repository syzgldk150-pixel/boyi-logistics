"""费用分摊、表格导出与只读司机视图，使用虚构数据。"""

from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import load_workbook

from console.services.finance_pickups import pickup_export
from console.services.finance_workbench import report
from shared.finance import FinanceValidationError
from shared.finance.driver_pickups import _allocations, _money, driver_pickup_rows


@pytest.mark.parametrize("amount", [None, "", "-1", "1.001", "0", 1.01, "NaN", "1e16"])
def test_pickup_amount_requires_positive_cents(amount):
    with pytest.raises(FinanceValidationError):
        _money(amount)


def test_manual_split_requires_all_rows():
    a = {"id": 1, "revision": 3, "amount": "20.02"}
    b = {"id": 2, "revision": 4, "amount": "0.01"}
    total = Decimal("20.03")
    assert _allocations([a, b], total) == ({1: 3, 2: 4}, {1: Decimal("20.02"), 2: Decimal(".01")})
    for items in ([], [a], [a, dict(b, id=1)], [a, dict(b, amount="0.02")], [a, dict(b, amount=None)], [a] * 200):
        with pytest.raises(FinanceValidationError):
            _allocations(items, total)


def test_outbound_exports_preserve_cost_and_split_once():
    x = dict(
        id=1,
        driver_name="示例司机",
        business_date="2026-03-01",
        reference="示例趟次",
        fee_name="接货费",
        amount="20.03",
        status="paid",
        settlement_id=7,
        settlement_date="2026-03-10",
        payment_date="2026-03-10",
        account_code="1001",
        payment_reference="示例票据",
        attachment="",
        allocated_at="2026-03-11T11:20:01",
        note="",
        allocations=[dict(own_no="A", allocated_amount="20.02"), dict(own_no="B", allocated_amount="0.01")],
    )
    sheet = load_workbook(BytesIO(pickup_export([x]))).active
    assert sheet["F2"].value == 20.03 and sheet["F3"].value is None
    assert sheet["P2"].value == 20.02 and sheet["P3"].value == 0.01
    order = dict(
        open_date="2026-03-01",
        own_no="A",
        origin="paper",
        channel="line",
        customer="",
        downstream="",
        revenue="80",
        cost="10",
        margin="49.98",
        issue="",
        pickup_cost="20.02",
        total_cost="30.02",
    )
    rows = list(load_workbook(BytesIO(report([order], "daily")[1])).active.values)
    assert rows[1][6:] == (80, 10, 49.98, None, 20.02, 30.02)
    assert list(load_workbook(BytesIO(report([order], "channels")[1])).active.values)[1][2:] == (
        80,
        10,
        20.02,
        30.02,
        49.98,
    )


def test_fee_detail_does_not_mix_signed_platform_and_outbound_cost():
    charge = dict(
        provider="示例",
        account="示例",
        waybill="B",
        business_date="2026-02-10",
        line_key="X",
        label="中转费",
        amount="-14.00",
        selected_order=9,
    )
    pickup = dict(business_date="2026-02-09", reference="示例趟次", fee_name="接货费", amount="20.02")
    order = dict(id=9, own_no="A", charges=[charge], pickup_allocations=[pickup])
    rows = list(load_workbook(BytesIO(report([order], "fees")[1])).active.values)
    assert rows[1][6:] == (-14, "是", None)
    assert rows[2][6:] == (None, "是", 20.02)


def test_driver_projection_does_not_multiply_a_split():
    class Cursor:
        def execute(self, sql, args):
            assert "p.driver_id=%s" in sql and args[0] == 6

        def fetchall(self):
            return [dict(id=3, amount=Decimal("25.01"), own_no=n) for n in ("A", "B")]

    assert driver_pickup_rows(Cursor(), 6, "2026-03-01", "2026-03-31") == [
        {"id": 3, "amount": Decimal("25.01"), "waybill_nos": ["A", "B"]}
    ]
