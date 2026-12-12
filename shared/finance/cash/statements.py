"""银行对账单导入（财务第③期，2026-12-05 用户定“导入银行下载的 Excel”）.

每个资金账户第一次导入时把表格列对应到“日期、摘要、对方户名、收入、支出（或一列带正负的金额）、余额、
流水号”，对应关系存在资金账户上，下次同一银行的文件直接套用。支持 xlsx 和 CSV（UTF-8 或 GBK）；
老式 .xls 请先另存为 xlsx。

导入的行存为该资金账户“页面导入”来源下的一个批次（finance_source_batches / finance_source_lines），
与连接器交来的流水同一存储、同一核对。去重按行内容：日期、金额、摘要、对方户名、流水号、余额相同算同一行，
同一文件里完全相同的行按出现次序区分；已导入过的行跳过。对账单只用来核对，不记账。
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from shared.finance.db import fetchall, json_text
from shared.finance.errors import FinanceError, FinanceValidationError
from shared.finance.gl.vouchers import amount_text
from shared.finance.models import FinanceActor, optional_text, parse_date, parse_request_id
from shared.finance.xlsx import read_xlsx_rows

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_ROWS = 5000
MAX_COLS = 40
PREVIEW_ROWS = 12
MAPPING_FIELDS = ("date", "summary", "counterparty", "income", "expense", "amount", "balance", "reference")
FIELD_LABELS = {"date": "日期", "summary": "摘要", "counterparty": "对方户名", "income": "收入（贷方）", "expense": "支出（借方）",
                "amount": "金额（收正支负）", "balance": "余额", "reference": "流水号"}
# Header words used to suggest a first mapping; the person confirms it before importing.
_HEADER_HINTS = {
    "date": ("交易日期", "记账日期", "日期", "交易时间", "入账时间", "时间"),
    "summary": ("摘要", "用途", "交易摘要", "附言", "备注", "交易类型"),
    "counterparty": ("对方户名", "对方账户名称", "对方名称", "对方单位", "交易对方", "收付款人", "对方"),
    "income": ("贷方发生额", "收入金额", "贷方金额", "收入", "贷方", "存入"),
    "expense": ("借方发生额", "支出金额", "借方金额", "支出", "借方", "支取"),
    "amount": ("交易金额", "发生额", "金额"),
    "balance": ("余额", "账户余额", "交易后余额"),
    "reference": ("流水号", "交易流水号", "凭证号", "交易参考号", "业务编号", "订单号"),
}
_KEY_CHUNK = 500
_EXCEL_EPOCH = dt.date(1899, 12, 30)


def read_table(file_name: str, data: bytes) -> list[list[str]]:
    """All rows of the first sheet (xlsx) or of a CSV file, as trimmed text cells."""

    if not data:
        raise FinanceValidationError("文件是空的。", code="STATEMENT_FILE_EMPTY")
    if len(data) > MAX_FILE_BYTES:
        raise FinanceValidationError("文件不能超过 10MB。", code="STATEMENT_FILE_TOO_LARGE")
    name = (file_name or "").lower()
    if name.endswith(".xls"):
        raise FinanceValidationError("暂不支持老式 .xls，请在 Excel/WPS 里另存为 .xlsx 后再导入。", code="STATEMENT_FILE_XLS")
    if data[:2] == b"PK":
        try:
            return read_xlsx_rows(data, max_rows=MAX_ROWS + 50, max_cols=MAX_COLS)
        except ValueError as exc:
            raise FinanceValidationError(f"读取 xlsx 失败：{exc}。", code="STATEMENT_FILE_INVALID") from None
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise FinanceValidationError("文件编码无法识别，请另存为 xlsx 或 UTF-8 的 CSV。", code="STATEMENT_FILE_INVALID")
    rows = [[cell.strip() for cell in row[:MAX_COLS]] for row in csv.reader(io.StringIO(text))]
    if len(rows) > MAX_ROWS + 50:
        raise FinanceValidationError(f"行数超过 {MAX_ROWS}。", code="STATEMENT_FILE_TOO_LARGE")
    return rows


def suggest_mapping(rows: list[list[str]]) -> dict[str, Any] | None:
    """Guess the header row (first of the top 20 rows naming a date and an amount column) and its columns."""

    for index, row in enumerate(rows[:20]):
        mapping: dict[str, Any] = {}
        for field, words in _HEADER_HINTS.items():
            for word in words:
                hit = next((col for col, cell in enumerate(row) if cell and word in cell.replace(" ", "")
                            and col not in mapping.values()), None)
                if hit is not None:
                    mapping[field] = hit
                    break
        has_amount = "amount" in mapping or ("income" in mapping and "expense" in mapping)
        if "date" in mapping and has_amount:
            if "income" in mapping and "expense" in mapping:
                mapping.pop("amount", None)
            return {"header_row": index + 1, **mapping}
    return None


def parse_mapping(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) - {"header_row", *MAPPING_FIELDS}:
        raise FinanceValidationError("列对应无效。", code="STATEMENT_MAPPING_INVALID")
    header = payload.get("header_row")
    if isinstance(header, bool) or not isinstance(header, int) or not 0 <= header <= 50:
        raise FinanceValidationError("表头行应为 0–50（0 表示没有表头）。", code="STATEMENT_MAPPING_INVALID")
    mapping: dict[str, Any] = {"header_row": header}
    for field in MAPPING_FIELDS:
        value = payload.get(field)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < MAX_COLS:
            raise FinanceValidationError(f"“{FIELD_LABELS[field]}”的列无效。", code="STATEMENT_MAPPING_INVALID")
        mapping[field] = value
    columns = [mapping[field] for field in MAPPING_FIELDS if field in mapping]
    if len(set(columns)) != len(columns):
        raise FinanceValidationError("两个项目不能对应同一列。", code="STATEMENT_MAPPING_INVALID")
    if "date" not in mapping:
        raise FinanceValidationError("请指定“日期”列。", code="STATEMENT_MAPPING_INVALID")
    split = "income" in mapping or "expense" in mapping
    if split == ("amount" in mapping) or (split and not ("income" in mapping and "expense" in mapping)):
        raise FinanceValidationError("金额请二选一：同时指定“收入”和“支出”两列，或只指定一列带正负的“金额”。",
                                     code="STATEMENT_MAPPING_INVALID")
    return mapping


def _cell(row: list[str], column: int | None) -> str:
    return row[column].strip() if column is not None and column < len(row) else ""


def _date(text: str) -> dt.date:
    value = text.strip()
    if re.fullmatch(r"\d{5}(\.\d+)?", value):
        number = int(float(value))
        if 20000 <= number <= 80000:
            return _EXCEL_EPOCH + dt.timedelta(days=number)
    match = re.match(r"^(\d{4})[-/.年]?(\d{1,2})[-/.月]?(\d{1,2})", value)
    if not match:
        raise ValueError(value)
    return dt.date(int(match.group(1)), int(match.group(2)), int(match.group(3)))


def _money(text: str) -> Decimal | None:
    value = text.replace(",", "").replace("，", "").replace("¥", "").replace("￥", "").replace(" ", "").replace("元", "")
    if value in ("", "-", "--"):
        return None
    negative = value.startswith("(") and value.endswith(")")
    if negative:
        value = value[1:-1]
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise ValueError(text) from None
    if not amount.is_finite() or abs(amount) >= Decimal("1e15"):
        raise ValueError(text)
    amount = amount.quantize(Decimal("0.0001"))
    return -amount if negative else amount


def parse_rows(rows: list[list[str]], mapping: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """Statement lines from the rows below the header; blank and total rows are skipped, bad rows reported."""

    lines: list[dict[str, Any]] = []
    errors: list[str] = []
    for number, row in enumerate(rows[mapping["header_row"]:], start=mapping["header_row"] + 1):
        if not any(cell.strip() for cell in row):
            continue
        date_text = _cell(row, mapping["date"])
        if not date_text or any(word in date_text for word in ("合计", "总计", "小计", "本页", "累计")):
            continue
        try:
            day = _date(date_text)
            if "amount" in mapping:
                amount = _money(_cell(row, mapping["amount"])) or Decimal("0")
            else:
                income = _money(_cell(row, mapping["income"])) or Decimal("0")
                expense = _money(_cell(row, mapping["expense"])) or Decimal("0")
                if income and expense:
                    raise ValueError("收入和支出同时有金额")
                amount = abs(income) if income else -abs(expense)
            balance = _money(_cell(row, mapping.get("balance"))) if "balance" in mapping else None
        except (ValueError, OverflowError) as exc:
            errors.append(f"第 {number} 行：无法识别（{str(exc)[:40]}）")
            continue
        if amount == 0:
            continue
        lines.append({"row": number, "business_date": day, "amount": amount,
                      "summary": _cell(row, mapping.get("summary"))[:128],
                      "counterparty": _cell(row, mapping.get("counterparty"))[:255],
                      "reference": _cell(row, mapping.get("reference"))[:255], "balance_after": balance})
        if len(lines) > MAX_ROWS:
            raise FinanceValidationError(f"一次最多导入 {MAX_ROWS} 行。", code="STATEMENT_FILE_TOO_LARGE")
    return lines, errors


def line_identity(line: dict[str, Any]) -> str:
    text = "\x1f".join([line["business_date"].isoformat(), format(line["amount"], "f"), line["summary"], line["counterparty"],
                        line["reference"], "" if line["balance_after"] is None else format(line["balance_after"], "f")])
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def statement_line_view(row: dict[str, Any]) -> dict[str, Any]:
    amount = Decimal(row["amount"])
    return {"id": int(row["id"]), "business_date": row["business_date"].isoformat(), "summary": row["item_l1"],
            "counterparty": row["counterparty"], "reference": row["reference"],
            "income": amount_text(amount) if amount > 0 else None, "expense": amount_text(-amount) if amount < 0 else None,
            "amount": amount_text(amount), "balance_after": amount_text(row["balance_after"]),
            "origin": "import" if row["source_kind"] == "import" else "connector", "source_name": row["source_name"],
            "reconciliation_id": row.get("reconciliation_id"), "reconciled": row.get("reconciliation_id") is not None}


class StatementsImportMixin:
    def preview_statement_file(self, account_code: Any, *, file_name: Any, data: bytes, mapping: Any = None) -> dict[str, Any]:
        """The first rows of the file plus the column mapping (given, remembered or suggested); nothing is saved."""

        return self.preview_statement_table(account_code, read_table(str(file_name or ""), data), mapping=mapping)

    def preview_statement_table(self, account_code: Any, rows: list[list[str]], *, mapping: Any = None) -> dict[str, Any]:
        """Same as a file, for a table read live from a platform (融辉预付款明细：表头是原页列名)."""

        chosen = parse_mapping(mapping) if mapping is not None else None

        def work(cursor: Any) -> dict[str, Any]:
            fund = self._fund_by_code(cursor, account_code)
            saved = fund["import_mapping_json"]
            saved = self._json_value(saved)
            mapping = chosen or saved or suggest_mapping(rows)
            sample: dict[str, Any] = {"lines": [], "errors": []}
            if mapping:
                try:
                    lines, errors = parse_rows(rows, parse_mapping(mapping))
                    sample = {"lines": [_sample(line) for line in lines[:PREVIEW_ROWS]], "errors": errors[:20],
                              "line_count": len(lines)}
                except FinanceValidationError as exc:
                    sample["errors"] = [str(exc)]
            width = max((len(row) for row in rows[:40]), default=0)
            return {"account_code": fund["account_code"], "rows": [row + [""] * (width - len(row)) for row in rows[:40]],
                    "row_count": len(rows), "mapping": mapping, "mapping_saved": bool(saved), "fields": FIELD_LABELS,
                    "sample": sample}

        return self._read(work)

    @staticmethod
    def _json_value(value: Any) -> Any:
        return json.loads(value) if isinstance(value, (str, bytes)) else value

    def import_statement_file(self, account_code: Any, *, file_name: Any, data: bytes, mapping: Any, request_id: Any,
                              actor: FinanceActor) -> dict[str, Any]:
        name = optional_text(str(file_name or "")[:255], "文件名", 255) or "对账单"
        return self.import_statement_table(account_code, read_table(name, data), mapping=mapping,
                                           origin={"kind": "file", "file_name": name, "sha256": hashlib.sha256(data).hexdigest()},
                                           request_id=request_id, actor=actor)

    def import_statement_table(self, account_code: Any, rows: list[list[str]], *, mapping: Any, origin: dict[str, Any],
                               request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        parsed_mapping = parse_mapping(mapping)
        lines, errors = parse_rows(rows, parsed_mapping)
        if errors:
            raise FinanceValidationError("有行无法识别，请检查列对应：" + "；".join(errors[:5]) + (f" 等 {len(errors)} 行" if len(errors) > 5 else ""),
                                         code="STATEMENT_ROWS_INVALID", details={"errors": errors[:50]})
        return self._import_lines(account_code, lines, origin=origin, mapping=parsed_mapping, request_id=request_id, actor=actor)

    def _import_lines(self, account_code: Any, lines: list[dict[str, Any]], *, origin: dict[str, Any], mapping: dict[str, Any] | None,
                      request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        request = parse_request_id(request_id)
        occurrences: dict[str, int] = {}
        for line in lines:
            identity = line_identity(line)
            occurrences[identity] = occurrences.get(identity, 0) + 1
            line["source_key"] = f"{identity[:48]}-{occurrences[identity]}"
            line["row_sha256"] = identity
        content = hashlib.sha256("\n".join(line["source_key"] for line in lines).encode()).hexdigest()

        def work(cursor: Any) -> dict[str, Any]:
            fund = self._fund_by_code(cursor, account_code, lock="FOR UPDATE")
            if not fund["is_enabled"]:
                raise FinanceError("FUND_ACCOUNT_DISABLED", "资金账户已停用。")
            opening = fund["statement_opening_date"]
            if opening and any(line["business_date"] < opening for line in lines):
                raise FinanceValidationError(f"有行早于对账单期初日期 {opening.isoformat()}，请调整期初或去掉这些行。",
                                             code="STATEMENT_BEFORE_OPENING")
            source_id = int(fund["import_source_id"])
            existing: set[str] = set()
            keys = [line["source_key"] for line in lines]
            for start in range(0, len(keys), _KEY_CHUNK):
                chunk = keys[start:start + _KEY_CHUNK]
                cursor.execute(f"SELECT source_key FROM finance_source_lines WHERE source_id=%s AND is_active=1"
                               f" AND source_key IN ({', '.join(['%s'] * len(chunk))})", (source_id, *chunk))
                existing.update(row["source_key"] for row in fetchall(cursor))
            fresh = [line for line in lines if line["source_key"] not in existing]
            if mapping is not None:
                cursor.execute("UPDATE finance_fund_accounts SET import_mapping_json=%s, updated_by=%s WHERE id=%s",
                               (json_text(mapping), actor.label, fund["id"]))
            if not fresh:
                return {"imported": 0, "skipped": len(lines), "batch_id": None}
            inflow = sum((line["amount"] for line in fresh if line["amount"] > 0), Decimal("0"))
            outflow = sum((-line["amount"] for line in fresh if line["amount"] < 0), Decimal("0"))
            cursor.execute(
                "INSERT INTO finance_source_batches (source_id, period_start, period_end, status, declares_json, checks_json, row_count,"
                " inflow, outflow, content_sha256, evidence_kind, evidence_json, automation_id, plugin_version)"
                " VALUES (%s, %s, %s, 'accepted', %s, %s, %s, %s, %s, %s, 'import', %s, %s, %s)",
                (source_id, min(line["business_date"] for line in fresh), max(line["business_date"] for line in fresh),
                 json_text({"kind": origin.get("kind"), "imported_by": actor.label}),
                 json_text({"valid": len(lines), "duplicates": len(lines)-len(fresh), "rejected": 0}), len(fresh),
                 format(inflow, "f"), format(outflow, "f"), content, json_text(origin), "console_import", ""),
            )
            batch_id = int(cursor.lastrowid)
            for start in range(0, len(fresh), 1000):
                cursor.executemany(
                    "INSERT INTO finance_source_lines (batch_id, source_id, source_key, business_date, amount, item_l1, item_l2,"
                    " counterparty, reference, balance_after, raw_json, row_sha256)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    [(batch_id, source_id, line["source_key"], line["business_date"], format(line["amount"], "f"), line["summary"],
                      "", line["counterparty"], line["reference"],
                      None if line["balance_after"] is None else format(line["balance_after"], "f"),
                      json_text({"row": line["row"]}), line["row_sha256"]) for line in fresh[start:start + 1000]],
                )
            return {"imported": len(fresh), "skipped": len(lines) - len(fresh), "batch_id": batch_id}

        return self._write(request_id=request, action="statement.import", target_type="fund_account",
                           target_id=str(account_code), payload={"origin": origin, "content": content, "mapping": mapping},
                           actor=actor, work=work)

    def delete_statement_lines(self, account_code: Any, payload: dict[str, Any], *, request_id: Any,
                               actor: FinanceActor) -> dict[str, Any]:
        """Remove imported statement lines that are not reconciled (connector lines change only by a new batch)."""

        ids = (payload or {}).get("line_ids")
        if not isinstance(ids, list) or not ids or len(ids) > 2000 or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
            raise FinanceValidationError("请选择要删除的对账单行。")
        ids = sorted(set(ids))

        def work(cursor: Any) -> dict[str, Any]:
            fund = self._fund_by_code(cursor, account_code, lock="FOR UPDATE")
            cursor.execute(
                f"SELECT l.id, l.source_id, l.is_active,"
                f" (SELECT COUNT(*) FROM finance_reconciliation_items i WHERE i.statement_line_id=l.id AND i.is_active=1) AS matched"
                f" FROM finance_source_lines l WHERE l.id IN ({', '.join(['%s'] * len(ids))}) FOR UPDATE", tuple(ids),
            )
            rows = fetchall(cursor)
            if len(rows) != len(ids) or any(int(r["source_id"]) != int(fund["import_source_id"]) or not r["is_active"] for r in rows):
                raise FinanceError("STATEMENT_LINE_NOT_DELETABLE", "只能删除本账户页面导入、仍有效的对账单行；连接器流水请重新提交批次。")
            if any(int(r["matched"]) for r in rows):
                raise FinanceError("STATEMENT_LINE_RECONCILED", "有行已核对，请先取消核对。")
            cursor.execute(f"UPDATE finance_source_lines SET is_active=0 WHERE id IN ({', '.join(['%s'] * len(ids))})", tuple(ids))
            return {"deleted": len(ids)}

        return self._write(request_id=request_id, action="statement.delete", target_type="fund_account", target_id=str(account_code),
                           payload={"line_ids": ids}, actor=actor, work=work)

    @staticmethod
    def _statement_rows(cursor: Any, account_code: str, start: dt.date, end: dt.date, *, status: str = "all",
                        lock: str = "") -> list[dict[str, Any]]:
        condition = {"all": "", "unreconciled": " HAVING reconciliation_id IS NULL",
                     "reconciled": " HAVING reconciliation_id IS NOT NULL"}[status]
        cursor.execute(
            "SELECT l.id, l.business_date, l.amount, l.item_l1, l.counterparty, l.reference, l.balance_after, s.kind AS source_kind,"
            " s.display_name AS source_name,"
            " (SELECT i.reconciliation_id FROM finance_reconciliation_items i WHERE i.statement_line_id=l.id AND i.is_active=1)"
            " AS reconciliation_id"
            " FROM finance_source_lines l JOIN finance_sources s ON s.id=l.source_id"
            " WHERE s.fund_account=%s AND l.is_active=1 AND l.business_date BETWEEN %s AND %s"
            f"{condition} ORDER BY l.business_date, l.id {lock}",
            (account_code, start, end),
        )
        return fetchall(cursor)

    def list_statement_lines(self, *, account_code: Any, date_from: Any, date_to: Any, status: Any = "all") -> dict[str, Any]:
        start, end = parse_date(date_from, "开始日期"), parse_date(date_to, "结束日期")
        if end < start or (end - start).days > 366:
            raise FinanceValidationError("日期范围最多一年。")
        if status not in ("all", "unreconciled", "reconciled"):
            raise FinanceValidationError("核对状态无效。")

        def work(cursor: Any) -> dict[str, Any]:
            fund = self._fund_by_code(cursor, account_code)
            rows = [statement_line_view(row) for row in self._statement_rows(cursor, fund["account_code"], start, end, status=status)]
            return {"account_code": fund["account_code"], "rows": rows,
                    "statement_opening_date": fund["statement_opening_date"].isoformat() if fund["statement_opening_date"] else None,
                    "statement_opening_balance": amount_text(fund["statement_opening_balance"])}

        return self._read(work)


def _sample(line: dict[str, Any]) -> dict[str, Any]:
    return {"row": line["row"], "business_date": line["business_date"].isoformat(), "amount": format(line["amount"], "f"),
            "summary": line["summary"], "counterparty": line["counterparty"], "reference": line["reference"],
            "balance_after": None if line["balance_after"] is None else format(line["balance_after"], "f")}
