"""Daily checks retain book scope, explicit coverage and bounded parameters."""
from datetime import date
from decimal import Decimal
from unittest.mock import Mock

import pytest

from shared.finance.book_scope import BookCursor
from shared.finance.daily import _fund_facts, _imports

DAY = date(2026, 10, 7)


def _account(code, *, scope="business", kind="bank", binding=None):
    return {"account_code": code, "daily_scope": scope, "kind": kind, "platform_account_id": binding}


def test_no_queries_for_ineligible_funds():
    raw = Mock()
    skipped = [_account("1001", scope="excluded", kind="cash"), _account("1002", scope="unconfirmed"),
               _account("1012", kind="platform")]
    assert _fund_facts(BookCursor(raw, 17), skipped, DAY) == ({}, set())
    raw.execute.assert_not_called()


def test_coverage_chunks_funds_and_reads_declarations_only_for_missing_lines():
    raw = Mock()
    accounts = [_account("1001", kind="cash")] + [_account(str(12000 + i)) for i in range(501)]
    raw.fetchall.side_effect = [
        [{"account_code": "1001", "balance": Decimal("0.0000")}],
        [{"fund_account": "12000"}],
        [{"fund_account": "12001", "declares_json": '{"complete_period":true}'},
         {"fund_account": "12002", "declares_json": {"complete_period": False}}],
        [{"fund_account": "12500"}],
    ]
    assert _fund_facts(BookCursor(raw, 17), accounts, DAY) == (
        {"1001": Decimal("0.0000")}, {"12000", "12001", "12500"},
    )
    queries = [call.args for call in raw.execute.call_args_list]
    assert len(queries) == 4
    assert all(sql.count("book_id=17") == 2 and sql.count("%s") == len(args) for sql, args in queries)
    assert queries[1][1] == (DAY, *(a["account_code"] for a in accounts[1:501]))
    assert queries[2][1] == (*(a["account_code"] for a in accounts[2:501]), DAY, DAY)
    assert queries[3][1] == (DAY, "12500")


def test_missing_batch_result_is_not_fabricated_on_query_error():
    raw = Mock()
    raw.execute.side_effect = OSError("synthetic database error")
    with pytest.raises(OSError):
        list(_imports(BookCursor(raw, 17), DAY))
    sql, args = raw.execute.call_args.args
    assert sql.count("book_id=17") == 4 and args == (DAY, DAY)
