"""按票隔离融辉明细异常，保护代收本金。"""

from decimal import Decimal

import pytest

from shared.finance.delivery_income import income_rows
from shared.finance.errors import FinanceError


SETTINGS = {"include_types": ["派到付款", "收代收货款"], "exclude_types": []}


def fact(code, ref, amount="50", kind="付派送费"):
    return dict(
        BILL_CODE=code, BALANCE_ORDER=ref, BALANCE_DATE="2026-10-15 12:00:00",
        BALANCE_CUR_MONEY=amount, BALANCE_TYPE=kind,
    )


def test_mixed_income_excludes_principal_and_separates_invalid_tickets():
    rows = [
        fact("R001", "f1"),
        fact("R001", "f2", "-230", "派到付款"),
        fact("R001", "f3", "-40", "收代收货款"),
        fact("R001", "f4", "80", "付代收货款"),
        fact("R001", "f5", "2.50", "付代收货款手续费"),
        fact("R002", "f6", "??"),
        fact("R003", "f7"),
        fact("R004", "F7"),
        fact("R005", ""),
    ]
    facts, issues = income_rows(["R001", "R002", "R003", "R004", "R005"], rows, SETTINGS)
    assert set(issues) == {"R002", "R003", "R004", "R005"}
    assert all("重复" in issues[code] for code in ("R003", "R004"))
    assert sum(amount for _, _, amount, included in facts["R001"].values() if included) == Decimal("52.50")
    with pytest.raises(FinanceError, match="其他运单"):
        income_rows(["R001"], rows, SETTINGS)
