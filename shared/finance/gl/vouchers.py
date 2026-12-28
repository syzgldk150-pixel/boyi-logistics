"""Voucher drafts: parsing, saving, reading. Submission lives in ``posting.py``.

Drafts may be unbalanced while being edited; ``submit_voucher`` enforces every
posting rule. A draft never touches the GL and can be edited or deleted.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

from shared.finance.db import fetchall, fetchone
from shared.finance.errors import FinanceError, FinanceNotFoundError, FinanceValidationError
from shared.finance.models import (
    DIMENSIONS,
    FEE_LEVELS,
    MANUAL_VOUCHER_TYPES,
    FinanceActor,
    expected_revision,
    month_of,
    optional_text,
    parse_account_code,
    parse_amount,
    parse_date,
    parse_month,
    parse_request_id,
)

MAX_LINES = 200
VOUCHER_COLUMNS = (
    "id, voucher_no, voucher_type, status, posting_date, period_month, summary, attachment_count, ref_type, ref_id,"
    " reversal_of, total_debit, total_credit, revision, created_by, created_by_id, created_at, submitted_by, submitted_at,"
    " cancelled_by, cancelled_at, cancel_reason, reviewed_by, reviewed_by_id, reviewed_at, deleted_by, deleted_at,"
    " error_note, error_flagged_by, error_flagged_at"
)
LINE_COLUMNS = (
    "id, voucher_id, line_no, account_code, debit, credit, summary, site_code, source_id, business_line,"
    " fee_level, waybill_no, party_id, project_id, source_line_id"
)
_LINE_FIELDS = {"account_code", "debit", "credit", "summary", "party_id", "project_id", *DIMENSIONS}
_VOUCHER_FIELDS = {"voucher_type", "posting_date", "summary", "attachment_count", "lines", "post", "expected_revision", "scan_items"}
MAX_ATTACHMENTS = 999
LIST_STATUSES = ("draft", "submitted", "unreviewed", "reviewed", "cancelled", "deleted", "flagged")
_DIMENSION_LIMITS = {"site_code": 64, "source_id": 64, "business_line": 64, "waybill_no": 128}


def amount_text(value: Any) -> str | None:
    return None if value is None else f"{Decimal(value):.4f}"


def _time_text(value: Any) -> str | None:
    if isinstance(value, dt.datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    return None


def voucher_view(row: dict[str, Any], lines: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    view = {
        "id": int(row["id"]),
        "voucher_no": row["voucher_no"],
        "voucher_type": row["voucher_type"],
        "status": row["status"],
        "posting_date": row["posting_date"].isoformat(),
        "period_month": row["period_month"],
        "summary": row["summary"],
        "attachment_count": int(row.get("attachment_count") or 0),
        "ref_type": row["ref_type"],
        "ref_id": row["ref_id"],
        "reversal_of": row["reversal_of"],
        "total_debit": amount_text(row["total_debit"]),
        "total_credit": amount_text(row["total_credit"]),
        "revision": int(row["revision"]),
        "created_by": row["created_by"],
        "created_at": _time_text(row["created_at"]),
        "submitted_by": row["submitted_by"],
        "submitted_at": _time_text(row["submitted_at"]),
        "cancelled_by": row["cancelled_by"],
        "cancelled_at": _time_text(row["cancelled_at"]),
        "cancel_reason": row["cancel_reason"],
        "created_by_id": row.get("created_by_id"),
        "reviewed_by": row.get("reviewed_by"),
        "reviewed_at": _time_text(row.get("reviewed_at")),
        "deleted_by": row.get("deleted_by"),
        "deleted_at": _time_text(row.get("deleted_at")),
        "error_note": row.get("error_note"),
        "error_flagged_by": row.get("error_flagged_by"),
        "error_flagged_at": _time_text(row.get("error_flagged_at")),
        "editable": is_hand_editable(row),
        "deletable": is_deletable(row),
    }
    if lines is not None:
        view["lines"] = [line_view(line) for line in lines]
    return view


def is_hand_editable(row: dict[str, Any]) -> bool:
    """A draft, or a submitted unreviewed hand-entered voucher (rule-made vouchers change at their source)."""

    if row["status"] == "draft":
        return True
    return (row["status"] == "submitted" and not row.get("reviewed_at") and row["voucher_type"] in MANUAL_VOUCHER_TYPES
            and not row["ref_type"])


def is_deletable(row: dict[str, Any]) -> bool:
    """Hand-editable vouchers, plus unreviewed 期末结转 vouchers (财务第②期: delete and generate again, never edit)
    and unreviewed 日记账 vouchers (财务第③期: edited in 日记账, deletable from either page)."""

    return is_hand_editable(row) or (row["status"] == "submitted" and not row.get("reviewed_at")
                                     and (row["ref_type"] == "transfer_template" or (row["voucher_type"] == "journal" and row["ref_type"] != "import")))


def line_view(row: dict[str, Any]) -> dict[str, Any]:
    view = {key: row[key] for key in ("line_no", "account_code", "summary", *DIMENSIONS, "party_id", "source_line_id")}
    view["project_id"] = row.get("project_id")
    view["debit"] = amount_text(row["debit"])
    view["credit"] = amount_text(row["credit"])
    for key in ("account_name", "party_name", "project_name"):
        if key in row:
            view[key] = row[key]
    return view


def parse_voucher(payload: Any) -> dict[str, Any]:
    """Validate a hand-entered voucher; amounts become Decimals, never floats."""

    if not isinstance(payload, dict):
        raise FinanceValidationError("凭证内容无效。")
    if "scan_items" in payload and not isinstance(payload["scan_items"], list):
        raise FinanceValidationError("暂存附件选择无效。")
    unknown = set(payload) - _VOUCHER_FIELDS
    if unknown:
        raise FinanceValidationError("凭证内容包含不支持的字段。")
    voucher_type = payload.get("voucher_type", "manual")
    if voucher_type not in MANUAL_VOUCHER_TYPES:
        raise FinanceValidationError("手工只能录入记账凭证或期初凭证。", code="VOUCHER_TYPE_INVALID")
    posting_date = parse_date(payload.get("posting_date"), "记账日期")
    summary = optional_text(payload.get("summary"), "凭证摘要", 255) or ""
    attachments = payload.get("attachment_count", 0)
    if isinstance(attachments, bool) or not isinstance(attachments, int) or not 0 <= attachments <= MAX_ATTACHMENTS:
        raise FinanceValidationError(f"附单据张数应为 0–{MAX_ATTACHMENTS} 的整数。")
    post = payload.get("post", False)
    if not isinstance(post, bool):
        raise FinanceValidationError("保存方式无效。")
    raw_lines = payload.get("lines")
    if not isinstance(raw_lines, list) or not raw_lines:
        raise FinanceValidationError("凭证至少需要一行分录。", code="VOUCHER_LINES_REQUIRED")
    if len(raw_lines) > MAX_LINES:
        raise FinanceValidationError(f"一张凭证最多 {MAX_LINES} 行分录。")
    lines = []
    for index, raw in enumerate(raw_lines, start=1):
        if not isinstance(raw, dict) or set(raw) - _LINE_FIELDS:
            raise FinanceValidationError(f"第 {index} 行分录内容无效。")
        debit = parse_amount(raw.get("debit"), f"第 {index} 行借方金额")
        credit = parse_amount(raw.get("credit"), f"第 {index} 行贷方金额")
        if (debit > 0) == (credit > 0):
            raise FinanceValidationError(f"第 {index} 行必须且只能在借方或贷方填写一个大于 0 的金额。", code="VOUCHER_LINE_SIDE")
        line = {
            "line_no": index,
            "account_code": parse_account_code(raw.get("account_code")),
            "debit": debit,
            "credit": credit,
            "summary": optional_text(raw.get("summary"), f"第 {index} 行摘要", 255) or summary,
        }
        for field, limit in _DIMENSION_LIMITS.items():
            line[field] = optional_text(raw.get(field), f"第 {index} 行{field}", limit)
        fee_level = raw.get("fee_level") or None
        if fee_level is not None and fee_level not in FEE_LEVELS:
            raise FinanceValidationError(f"第 {index} 行费用层级无效。")
        line["fee_level"] = fee_level
        for field, label in (("party_id", "往来单位"), ("project_id", "项目")):
            value = raw.get(field)
            if value in (None, ""):
                line[field] = None
            elif isinstance(value, int) and not isinstance(value, bool) and value > 0:
                line[field] = value
            else:
                raise FinanceValidationError(f"第 {index} 行{label}无效。")
        lines.append(line)
    return {
        "voucher_type": voucher_type,
        "posting_date": posting_date,
        "period_month": month_of(posting_date),
        "summary": summary,
        "attachment_count": attachments,
        **({"scan_items":payload["scan_items"]} if payload.get("scan_items") else {}),
        "post": post,
        "lines": lines,
    }


def _comparable(voucher: dict[str, Any]) -> dict[str, Any]:
    """The request payload as stored for idempotency (Decimals as text)."""

    return {
        **{key: voucher[key] for key in ("voucher_type", "period_month", "summary", "attachment_count", "post")},
        "posting_date": voucher["posting_date"].isoformat(),
        **({"scan_items":voucher["scan_items"]} if voucher.get("scan_items") else {}),
        "lines": [{**line, "debit": format(line["debit"], "f"), "credit": format(line["credit"], "f")} for line in voucher["lines"]],
    }


LIST_FILTERS = (
    "end_month",
    "date_from",
    "date_to",
    "amount_min",
    "amount_max",
    "number_min",
    "number_max",
    "account",
    "site_code",
    "business_line",
    "project_id",
    "party_id",
    "waybill_no",
    "maker",
    "reviewer",
    "source",
)


def _list_filter(month, filters):
    if set(filters) - set(LIST_FILTERS):
        raise FinanceValidationError("未知凭证筛选条件。")
    end = parse_month(filters.get("end_month") or month)
    if end < month or (int(end[:4]) - int(month[:4])) * 12 + int(end[-2:]) - int(month[-2:]) > 11:
        raise FinanceValidationError("凭证查询范围应为一至十二个月。")
    where = ["v.period_month BETWEEN %s AND %s"]
    values = [month, end]

    def number(text, label):
        if len(str(text)) > 18 or not str(text).isascii() or not str(text).isdigit() or not 0 < int(text) < 10**18:
            raise FinanceValidationError(f"{label}无效。")
        return int(text)

    for expr, lo, hi, parse, label in (
        ("v.posting_date", "date_from", "date_to", parse_date, "凭证日期"),
        ("v.total_debit", "amount_min", "amount_max", parse_amount, "凭证金额"),
        ("CAST(SUBSTRING_INDEX(v.voucher_no,'-',-1) AS UNSIGNED)", "number_min", "number_max", number, "凭证序号"),
    ):
        ends = []
        for key, op in ((lo, ">="), (hi, "<=")):
            if filters.get(key):
                value = parse(filters[key], label)
                where.append(f"{expr}{op}%s")
                values.append(value)
                ends.append(value)
        if len(ends) == 2 and ends[0] > ends[1]:
            raise FinanceValidationError(f"{label}范围颠倒。")
    for field, column in (("maker", "created_by"), ("reviewer", "reviewed_by")):
        if filters.get(field):
            where.append(f"v.{column}=%s")
            values.append(optional_text(filters[field], "人员", 128))
    source = filters.get("source")
    if source:
        if source in ("manual", "journal"):
            where.append("v.voucher_type=%s AND v.ref_type IS NULL")
        elif source in (
            "boyi_waybill",
            "fixed_asset",
            "payroll",
            "statement_line",
            "transfer_template",
            "opening_balance",
        ):
            where.append("v.ref_type=%s")
        else:
            raise FinanceValidationError("凭证来源无效。")
        values.append(source)
    conditions = []
    for field in ("account", "site_code", "business_line", "project_id", "party_id", "waybill_no"):
        if not filters.get(field):
            continue
        if field == "account":
            conditions.append("s.account_code LIKE %s")
            values.append(parse_account_code(filters[field]) + "%")
        else:
            conditions.append(f"s.{field}=%s")
            values.append(
                number(filters[field], "档案")
                if field.endswith("_id")
                else optional_text(filters[field], "辅助条件", 64)
            )
    if conditions:
        where.append(
            "EXISTS (SELECT 1 FROM finance_voucher_lines s WHERE s.voucher_id=v.id AND "
            + " AND ".join(conditions)
            + ")"
        )
    return " AND ".join(where), values


class VouchersMixin:
    @staticmethod
    def _voucher_row(cursor: Any, voucher_id: int, *, lock: str = "") -> dict[str, Any]:
        cursor.execute(f"SELECT {VOUCHER_COLUMNS} FROM finance_vouchers WHERE id=%s {lock}", (voucher_id,))
        row = fetchone(cursor)
        if row is None:
            raise FinanceNotFoundError("凭证不存在。", code="VOUCHER_NOT_FOUND")
        return row

    @staticmethod
    def _voucher_lines(cursor: Any, voucher_id: int) -> list[dict[str, Any]]:
        cursor.execute(
            "SELECT l.line_no, l.account_code, a.name AS account_name, l.debit, l.credit, l.summary, l.site_code,"
            " l.source_id, l.business_line, l.fee_level, l.waybill_no, l.party_id, p.name AS party_name, l.project_id,"
            " pr.name AS project_name, l.source_line_id, l.id"
            " FROM finance_voucher_lines l JOIN finance_accounts a ON a.code=l.account_code"
            " LEFT JOIN finance_parties p ON p.id=l.party_id LEFT JOIN finance_projects pr ON pr.id=l.project_id"
            " WHERE l.voucher_id=%s ORDER BY l.line_no",
            (voucher_id,),
        )
        return fetchall(cursor)

    def _require_known_accounts(self, cursor: Any, voucher: dict[str, Any]) -> None:
        codes = sorted({line["account_code"] for line in voucher["lines"]})
        cursor.execute(
            f"SELECT code FROM finance_accounts WHERE code IN ({', '.join(['%s'] * len(codes))})", tuple(codes)
        )
        missing = set(codes) - {row["code"] for row in fetchall(cursor)}
        if missing:
            raise FinanceValidationError(f"科目不存在：{', '.join(sorted(missing))}。", code="ACCOUNT_NOT_FOUND")
        party_ids = sorted({line["party_id"] for line in voucher["lines"] if line["party_id"]})
        if party_ids:
            cursor.execute(
                f"SELECT id FROM finance_parties WHERE id IN ({', '.join(['%s'] * len(party_ids))})", tuple(party_ids)
            )
            if len(fetchall(cursor)) != len(party_ids):
                raise FinanceValidationError("所选往来单位不存在。", code="PARTY_NOT_FOUND")
        project_ids = sorted({line["project_id"] for line in voucher["lines"] if line.get("project_id")})
        if project_ids:
            cursor.execute(
                f"SELECT id FROM finance_projects WHERE id IN ({', '.join(['%s'] * len(project_ids))})", tuple(project_ids)
            )
            if len(fetchall(cursor)) != len(project_ids):
                raise FinanceValidationError("所选项目不存在。", code="PROJECT_NOT_FOUND")

    def _require_not_before_start(self, cursor: Any, voucher: dict[str, Any]) -> None:
        start_month = self._load_settings(cursor, lock="FOR SHARE")["start_month"]
        if not start_month and voucher.get("voucher_type") in ("business_doc","journal"):
            raise FinanceError("BOOK_NOT_ENABLED","请先启用当前账套。")
        if start_month and voucher["period_month"] < start_month:
            raise FinanceError("BEFORE_START_MONTH", f"记账日期早于总账启用月 {start_month}。")

    @staticmethod
    def _insert_lines(cursor: Any, voucher_id: int, voucher: dict[str, Any]) -> None:
        cursor.executemany(
            "INSERT INTO finance_voucher_lines (voucher_id, line_no, account_code, debit, credit, summary, site_code,"
            " source_id, business_line, fee_level, waybill_no, party_id, project_id, source_line_id, cash_category_id, counterparty_name)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [
                (voucher_id, line["line_no"], line["account_code"], format(line["debit"], "f"), format(line["credit"], "f"),
                 line["summary"], line["site_code"], line["source_id"], line["business_line"], line["fee_level"], line["waybill_no"],
                 line["party_id"], line.get("project_id"), line.get("source_line_id"), line.get("cash_category_id"),
                 line.get("counterparty_name"))
                for line in voucher["lines"]
            ],
        )

    def _insert_draft(
        self, cursor: Any, voucher: dict[str, Any], request_id: str, actor: FinanceActor,
        *, ref_type: str | None = None, ref_id: str | None = None, reversal_of: int | None = None,
    ) -> int:
        """Insert a draft voucher with its lines; returns the new voucher id."""

        total_debit, total_credit = self._totals(voucher)
        cursor.execute(
            "INSERT INTO finance_vouchers (voucher_type, status, posting_date, period_month, summary, attachment_count,"
            " total_debit, total_credit, ref_type, ref_id, reversal_of, request_id, created_by, created_by_id)"
            " VALUES (%s, 'draft', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (voucher["voucher_type"], voucher["posting_date"], voucher["period_month"], voucher["summary"],
             voucher.get("attachment_count", 0), total_debit, total_credit, ref_type, ref_id, reversal_of, request_id,
             actor.label, actor.actor_id[:64]),
        )
        voucher_id = int(cursor.lastrowid)
        self._insert_lines(cursor, voucher_id, voucher)
        return voucher_id

    @staticmethod
    def _totals(voucher: dict[str, Any]) -> tuple[str, str]:
        debit = sum((line["debit"] for line in voucher["lines"]), Decimal("0"))
        credit = sum((line["credit"] for line in voucher["lines"]), Decimal("0"))
        return format(debit, "f"), format(credit, "f")

    def _full_voucher(self, cursor: Any, voucher_id: int) -> dict[str, Any]:
        return voucher_view(self._voucher_row(cursor, voucher_id), self._voucher_lines(cursor, voucher_id))

    def get_voucher(self, voucher_id: int) -> dict[str, Any]:
        return self._read(lambda cursor: self._full_voucher(cursor, int(voucher_id)))

    def list_vouchers(self, *, month: Any, status: Any = None, query: Any = None, with_lines: bool = False, filters=None) -> list[dict[str, Any]]:
        """One month's vouchers; deleted ones only when asked for. ``query`` matches 凭证号、摘要、科目或金额."""

        month = parse_month(month)
        if status not in (None, "", *LIST_STATUSES):
            raise FinanceValidationError("凭证状态筛选无效。")
        text = optional_text(query, "搜索内容", 64)

        def work(cursor: Any) -> list[dict[str, Any]]:
            condition, params = _list_filter(month, filters or {})
            if status in ("unreviewed", "reviewed"):
                condition += " AND v.status='submitted' AND v.reviewed_at IS " + ("NULL" if status == "unreviewed" else "NOT NULL")
            elif status == "flagged":
                condition += " AND v.status='submitted' AND v.error_flagged_at IS NOT NULL"
            elif status:
                condition += " AND v.status=%s"
                params.append(status)
            else:
                condition += " AND v.status<>'deleted'"
            if text:
                like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                amount = text.replace(",", "")
                try:
                    amount_value: Decimal | None = Decimal(amount) if amount else None
                    if amount_value is not None and (not amount_value.is_finite() or abs(amount_value) >= Decimal("1e16")):
                        amount_value = None
                except ArithmeticError:
                    amount_value = None
                condition += (
                    " AND (v.voucher_no LIKE %s OR v.summary LIKE %s OR EXISTS (SELECT 1 FROM finance_voucher_lines l"
                    " JOIN finance_accounts a ON a.code=l.account_code WHERE l.voucher_id=v.id AND (l.summary LIKE %s"
                    " OR CONVERT(l.account_code USING utf8mb4) LIKE %s OR a.name LIKE %s OR l.waybill_no LIKE %s"
                    + (" OR l.debit=%s OR l.credit=%s" if amount_value is not None else "") + ")))"
                )
                params += [like] * 6 + ([amount_value, amount_value] if amount_value is not None else [])
            cursor.execute(
                f"SELECT {', '.join('v.' + c.strip() for c in VOUCHER_COLUMNS.split(','))} FROM finance_vouchers v WHERE {condition}"
                " ORDER BY v.voucher_no IS NULL, v.voucher_no, v.posting_date, v.id",
                tuple(params),
            )
            rows = fetchall(cursor)
            if not with_lines:
                return [voucher_view(row) for row in rows]
            lines_by_voucher: dict[int, list[dict[str, Any]]] = {int(row["id"]): [] for row in rows}
            ids = list(lines_by_voucher)
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                cursor.execute(
                    "SELECT l.voucher_id, l.line_no, l.account_code, a.name AS account_name, l.debit, l.credit, l.summary,"
                    " l.site_code, l.source_id, l.business_line, l.fee_level, l.waybill_no, l.party_id, p.name AS party_name,"
                    " l.project_id, pr.name AS project_name,"
                    " l.source_line_id, l.id FROM finance_voucher_lines l JOIN finance_accounts a ON a.code=l.account_code"
                    " LEFT JOIN finance_projects pr ON pr.id=l.project_id"
                    f" LEFT JOIN finance_parties p ON p.id=l.party_id WHERE l.voucher_id IN ({', '.join(['%s'] * len(chunk))})"
                    " ORDER BY l.voucher_id, l.line_no",
                    tuple(chunk),
                )
                for line in fetchall(cursor):
                    lines_by_voucher[int(line["voucher_id"])].append(line)
            counts = self._scan_counts(cursor, rows)
            result = [voucher_view(row, lines_by_voucher[int(row["id"])]) for row in rows]
            for item in result:
                if item["id"] in counts:
                    item["scan_count"] = counts[item["id"]]
            return result

        return self._read(work)

    def _file_draft_scans(self,cursor,actor,vid,voucher):
        if voucher.get("scan_items"):
            from shared.finance.scans import file_pages
            revision=self._voucher_row(cursor,vid)["revision"]
            file_pages(cursor,self,actor,"voucher",vid,revision,voucher["scan_items"])

    def create_draft(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        """Create a voucher: a draft, or with ``post`` saved straight to the GL as 未审核 (one transaction)."""

        voucher = parse_voucher(payload)
        if "expected_revision" in payload:
            raise FinanceValidationError("新建凭证不应携带版本号。")

        def work(cursor: Any) -> dict[str, Any]:
            self._require_not_before_start(cursor, voucher)
            self._require_known_accounts(cursor, voucher)
            voucher_id = self._insert_draft(cursor, voucher, request_id_value, actor)
            self._file_draft_scans(cursor,actor,voucher_id,voucher)
            if voucher["post"]:
                return self._submit_in_tx(cursor, voucher_id, actor)
            return self._full_voucher(cursor, voucher_id)

        request_id_value = parse_request_id(request_id)
        return self._write(request_id=request_id_value, action="voucher.create", target_type="voucher", target_id="new",
                           payload=_comparable(voucher), actor=actor, work=work)

    def update_draft(self, voucher_id: int, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        """Change a draft (optionally posting it), or an unreviewed hand-entered voucher already in the GL.

        A submitted voucher keeps its number while it stays in the same month;
        its GL rows are mirrored out and the new lines posted in one transaction.
        """

        voucher_id = int(voucher_id)
        revision = expected_revision(payload.get("expected_revision") if isinstance(payload, dict) else None)
        voucher = parse_voucher(payload)

        def work(cursor: Any) -> dict[str, Any]:
            self._load_settings(cursor, lock="FOR SHARE")
            current = self._voucher_row(cursor, voucher_id, lock="FOR UPDATE")
            self._require_editable(current, revision)
            self._require_not_before_start(cursor, voucher)
            self._require_known_accounts(cursor, voucher)
            self._replace_lines(cursor, current, voucher, actor)
            self._file_draft_scans(cursor,actor,voucher_id,voucher)
            if current["status"] != "submitted" and voucher["post"]:
                return self._submit_in_tx(cursor, voucher_id, actor)
            return self._full_voucher(cursor, voucher_id)

        return self._write(request_id=request_id, action="voucher.update", target_type="voucher", target_id=voucher_id,
                           payload={**_comparable(voucher), "expected_revision": revision}, actor=actor, work=work)

    def _replace_lines(self, cursor: Any, current: dict[str, Any], voucher: dict[str, Any], actor: FinanceActor) -> None:
        """Rewrite a locked voucher's header and lines; a submitted one is mirrored out and posted again.

        The voucher keeps its number while it stays in the same month (shared by 凭证 and 日记账 edits).
        """

        voucher_id = int(current["id"])
        submitted = current["status"] == "submitted"
        if submitted:
            self._reverse_gl(cursor, current, actor, "修改前")
        total_debit, total_credit = self._totals(voucher)
        cursor.execute("DELETE FROM finance_voucher_lines WHERE voucher_id=%s", (voucher_id,))
        cursor.execute(
            "UPDATE finance_vouchers SET voucher_type=%s, posting_date=%s, period_month=%s, summary=%s, attachment_count=%s,"
            " total_debit=%s, total_credit=%s, revision=revision+1 WHERE id=%s",
            (voucher["voucher_type"], voucher["posting_date"], voucher["period_month"], voucher["summary"],
             voucher.get("attachment_count", 0), total_debit, total_credit, voucher_id),
        )
        self._insert_lines(cursor, voucher_id, voucher)
        if submitted:
            updated = self._voucher_row(cursor, voucher_id, lock="FOR UPDATE")
            debit, credit = self._post_gl(cursor, updated, actor)
            number = current["voucher_no"]
            if updated["period_month"] != current["period_month"]:
                number = self._next_voucher_no(cursor, updated["period_month"])
            cursor.execute(
                "UPDATE finance_vouchers SET voucher_no=%s, total_debit=%s, total_credit=%s WHERE id=%s",
                (number, debit, credit, voucher_id),
            )

    def delete_draft(self, voucher_id: int, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        """Delete a draft, or an unreviewed hand-entered voucher (its GL rows mirrored out, its number freed)."""

        voucher_id = int(voucher_id)
        revision = expected_revision((payload or {}).get("expected_revision"))

        def work(cursor: Any) -> dict[str, Any]:
            self._load_settings(cursor, lock="FOR SHARE")
            current = self._voucher_row(cursor, voucher_id, lock="FOR UPDATE")
            self._require_editable(current, revision, deleting=True)
            if current["ref_type"] == "transfer_template" and current["status"] == "submitted":
                self._refuse_if_payroll_paid(cursor, current)
            if current["status"] == "draft":
                cursor.execute("DELETE FROM finance_vouchers WHERE id=%s", (voucher_id,))
                return {"id": voucher_id, "deleted": True}
            self._reverse_gl(cursor, current, actor, "删除")
            cursor.execute(
                "UPDATE finance_vouchers SET status='deleted', voucher_no=NULL, deleted_by=%s, deleted_at=CURRENT_TIMESTAMP(6),"
                " revision=revision+1 WHERE id=%s",
                (actor.label, voucher_id),
            )
            return {"id": voucher_id, "deleted": True, "voucher_no": current["voucher_no"]}

        return self._write(request_id=request_id, action="voucher.delete", target_type="voucher", target_id=voucher_id,
                           payload={"expected_revision": revision}, actor=actor, work=work)

    @staticmethod
    def _require_editable(current: dict[str, Any], revision: int, *, deleting: bool = False) -> None:
        if int(current["revision"]) != revision:
            raise FinanceError("FINANCE_REVISION_CONFLICT", "凭证已被他人修改，请刷新后重试。")
        if current["status"] == "submitted" and current.get("reviewed_at"):
            raise FinanceError("VOUCHER_REVIEWED", "凭证已审核，请先取消审核再修改或删除。")
        if not (is_deletable(current) if deleting else is_hand_editable(current)):
            if current["status"] == "submitted" and current["ref_type"] == "transfer_template":
                raise FinanceError("VOUCHER_NOT_EDITABLE", "结转凭证不能直接修改，请删除后在“期末结转”页重新生成。")
            if current["status"] == "submitted" and current["ref_type"] == "fixed_asset":
                raise FinanceError("VOUCHER_NOT_EDITABLE", "固定资产生成的凭证请在“固定资产”页撤销变动或删除凭证。")
            if current["status"] == "submitted" and current["ref_type"] == "payroll":
                raise FinanceError("VOUCHER_NOT_EDITABLE", "工资发放凭证请在“工资”页删除后重新发放。")
            if current["status"] == "submitted" and current["voucher_type"] == "journal":
                raise FinanceError("VOUCHER_NOT_EDITABLE", "日记账生成的凭证请在“日记账”里修改。")
            if current["status"] == "submitted":
                raise FinanceError("VOUCHER_NOT_EDITABLE", "系统生成的凭证不能直接修改或删除，请在原业务处理或冲销。")
            raise FinanceError("VOUCHER_NOT_DRAFT", "已作废或已删除的凭证不能修改。")
