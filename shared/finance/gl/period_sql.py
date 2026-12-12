"""Reusable cut-offs for effective GL entries (g, voucher v).

An opening voucher carries the balance immediately before its posting day.
The date limit of the report still uses the real posting date.
"""

MOVEMENT = "v.voucher_type <> 'opening'"
CARRY = "(IF(v.voucher_type='opening', DATE_SUB(g.posting_date, INTERVAL 1 DAY), g.posting_date) < %s)"
ACTIVITY = f"({MOVEMENT} AND g.posting_date >= %s)"


def totals_sql(*, dimensions=False, legacy=False):
    keys = "g.account_code"
    if dimensions:
        keys += ",g.site_code,g.business_line,g.project_id,g.party_id"
    carry = "g.posting_date < %s" if legacy else CARRY
    activity = "g.posting_date >= %s" if legacy else ACTIVITY
    return (
        f"SELECT {keys},"
        f" COALESCE(SUM(CASE WHEN {carry} THEN g.debit - g.credit END), 0) AS opening,"
        f" COALESCE(SUM(CASE WHEN {activity} THEN g.debit END), 0) AS period_debit,"
        f" COALESCE(SUM(CASE WHEN {activity} THEN g.credit END), 0) AS period_credit"
        " FROM finance_gl_entries g JOIN finance_vouchers v ON v.id=g.voucher_id"
        f" WHERE g.is_cancelled=0 AND g.posting_date <= %s GROUP BY {keys} ORDER BY {keys}"
    )


TOTALS = totals_sql()
