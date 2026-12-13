"""Bind internal ledger statements to one book, without connection/session variables.

The ledger uses single-target INSERT VALUES, UPDATE and DELETE, plus SELECTs
(including nested SELECTs). Scope each relation, not just the outer WHERE:
a left join must still return a row when the other book is the only match.
Writes hold the book row lock throughout the transaction. Never accept SQL
from a request. Unknown forms must fail before they reach MySQL.
"""

import re

from shared.finance.book_tables import BOOK_TABLES
from shared.finance.errors import FinanceValidationError

_REFERENCE = re.compile(r"\b(FROM|JOIN)\s+(finance_\w+)\b", re.I)
_ALIAS = re.compile(
    r"\s+(?:AS\s+)?(?!WHERE\b|ORDER\b|HAVING\b|GROUP\b|LIMIT\b|FOR\b|LEFT\b|RIGHT\b|INNER\b|"
    r"OUTER\b|JOIN\b|CROSS\b|ON\b|UNION\b|SET\b|LOCK\b)([a-z_]\w*)",
    re.I,
)
_INSERT = re.compile(r"INSERT\s+(?:IGNORE\s+)?INTO\s+(finance_\w+)\s*\(([^()]+)\)\s*(?:VALUES\s*\(|SELECT\s+)", re.I)
_MUTATE = re.compile(r"(?:UPDATE|DELETE\s+FROM)\s+(finance_\w+)\b", re.I)
_NAME = re.compile(r"\bfinance_\w+\b", re.I)


def book_sql(sql: str, book: int) -> str:
    if type(book) is not int or book <= 0:
        raise FinanceValidationError("请选择账套。", code="BOOK_REQUIRED")
    sql = sql.strip()
    used = set()
    changes = []
    mutation = _MUTATE.match(sql)
    insert = _INSERT.match(sql)
    if insert and insert[1].lower() in BOOK_TABLES:
        if "book_id" in insert[2].lower() or insert[0].endswith("(") and re.search(r"\)\s*,\s*\(", sql[insert.end() :]):
            raise ValueError("use single-row executemany for ledger inserts")
        used.add(insert.start(1))
        changes.extend([(insert.start(2), insert.start(2), "book_id,"), (insert.end(), insert.end(), f"{book},")])
    if mutation and mutation[1].lower() in BOOK_TABLES:
        used.add(mutation.start(1))
        where = re.search(r"\bWHERE\b", sql, re.I)
        if where:
            changes.extend([(where.end(), where.end(), f" book_id={book} AND ("), (len(sql), len(sql), ")")])
        else:
            changes.append((len(sql), len(sql), f" WHERE book_id={book}"))
    for match in _REFERENCE.finditer(sql):
        table = match[2].lower()
        if table not in BOOK_TABLES or match.start(2) in used:
            continue
        used.add(match.start(2))
        alias = "" if _ALIAS.match(sql, match.end()) else " AS " + table
        changes.append((match.start(2), match.end(), f"(SELECT * FROM {table} WHERE book_id={book}){alias}"))
    for m in _NAME.finditer(sql):
        if m[0].lower() in BOOK_TABLES and m.start() not in used and sql[m.end() : m.end() + 1] != ".":
            raise ValueError(f"unscoped ledger relation {m[0]}")
    for left, right, replacement in sorted(changes, reverse=True):
        sql = sql[:left] + replacement + sql[right:]
    return sql


class BookCursor:
    def __init__(self, cursor, book_id):
        self._cursor = cursor
        self.book_id = book_id

    def scoped(self, book_id):
        return BookCursor(self._cursor, book_id)

    def execute(self, sql, args=None):
        return self._cursor.execute(book_sql(sql, self.book_id), args)

    def executemany(self, sql, args):
        return self._cursor.executemany(book_sql(sql, self.book_id), args)

    def __getattr__(self, name):
        return getattr(self._cursor, name)


class DeliveryCursor(BookCursor):
    """Shared delivery records have no general-ledger access."""

    def __init__(self, cursor):
        super().__init__(cursor, None)

    @staticmethod
    def statement(sql):
        if any(m[0].lower() in BOOK_TABLES - {"finance_events"} for m in _NAME.finditer(sql)):
            raise FinanceValidationError("派件业务不能直接访问公司账簿。")
        return sql.replace("finance_events", "finance_delivery_events")

    def execute(self, sql, args=None):
        return self._cursor.execute(self.statement(sql), args)

    def executemany(self, sql, args):
        return self._cursor.executemany(self.statement(sql), args)
