"""Voucher review, 整理断号 and voucher templates (财务第①期, 2026-12-05).

Review rules (用户定): a submitted voucher is 未审核 until someone with finance
write permission reviews it; the preparer may not review (or un-review) their
own voucher unless they are a super administrator; rule-made vouchers need
review too; nothing changes in a closed month. Reviewing never touches the GL.
"""

from __future__ import annotations

import json
from typing import Any

from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.errors import FinanceError, FinanceNotFoundError, FinanceValidationError
from shared.finance.gl.vouchers import _DIMENSION_LIMITS, _LINE_FIELDS, MAX_LINES
from shared.finance.models import (
    FEE_LEVELS,
    expected_revision,
    VOUCHER_WORD,
    FinanceActor,
    optional_text,
    parse_account_code,
    parse_amount,
    parse_month,
)

MAX_BATCH = 500
MAX_TEMPLATES = 200
_REVIEW_ACTIONS = {"review": "审核", "unreview": "取消审核"}
_RENUMBER_ORDERS = ("number", "date")


def is_own_voucher(row: dict[str, Any], actor: FinanceActor) -> bool:
    if row.get("created_by_id"):
        return str(row["created_by_id"]) == actor.actor_id
    return str(row.get("created_by") or "") == actor.label


def parse_template(payload: Any) -> dict[str, Any]:
    """A template keeps 摘要/科目/往来/维度 and optional amounts; it is never posted as is."""

    if not isinstance(payload, dict) or set(payload) - {"name", "summary", "attachment_count", "lines"}:
        raise FinanceValidationError("模板内容无效。")
    name = optional_text(payload.get("name"), "模板名称", 64)
    if not name:
        raise FinanceValidationError("请填写模板名称。", code="TEMPLATE_NAME_REQUIRED")
    raw_lines = payload.get("lines")
    if not isinstance(raw_lines, list) or not raw_lines:
        raise FinanceValidationError("模板至少需要一行分录。")
    if len(raw_lines) > MAX_LINES:
        raise FinanceValidationError(f"模板最多 {MAX_LINES} 行分录。")
    lines = []
    for index, raw in enumerate(raw_lines, start=1):
        if not isinstance(raw, dict) or set(raw) - _LINE_FIELDS:
            raise FinanceValidationError(f"模板第 {index} 行内容无效。")
        line: dict[str, Any] = {"summary": optional_text(raw.get("summary"), f"第 {index} 行摘要", 255) or ""}
        line["account_code"] = parse_account_code(raw["account_code"]) if raw.get("account_code") else ""
        for side in ("debit", "credit"):
            amount = parse_amount(raw.get(side), f"第 {index} 行金额")
            line[side] = format(amount, "f") if amount else ""
        for field, limit in _DIMENSION_LIMITS.items():
            line[field] = optional_text(raw.get(field), f"第 {index} 行{field}", limit) or ""
        fee_level = raw.get("fee_level") or ""
        if fee_level and fee_level not in FEE_LEVELS:
            raise FinanceValidationError(f"模板第 {index} 行费用层级无效。")
        line["fee_level"] = fee_level
        for field, label in (("party_id", "往来单位"), ("project_id", "项目")):
            value = raw.get(field)
            if value not in (None, "") and (isinstance(value, bool) or not isinstance(value, int) or value <= 0):
                raise FinanceValidationError(f"模板第 {index} 行{label}无效。")
            line[field] = value or None
        lines.append(line)
    attachments = payload.get("attachment_count", 0)
    if isinstance(attachments, bool) or not isinstance(attachments, int) or not 0 <= attachments <= 999:
        raise FinanceValidationError("附单据张数无效。")
    return {"name": name, "summary": optional_text(payload.get("summary"), "摘要", 255) or "",
            "attachment_count": attachments, "lines": lines}


class VoucherReviewMixin:
    # ---------- review ----------
    def review_vouchers(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        """Review or un-review several vouchers; ineligible ones are skipped with the reason."""

        if not isinstance(payload, dict) or set(payload) - {"ids", "action"}:
            raise FinanceValidationError("审核请求无效。")
        action = payload.get("action")
        if action not in _REVIEW_ACTIONS:
            raise FinanceValidationError("审核操作无效。")
        raw_ids = payload.get("ids")
        if (not isinstance(raw_ids, list) or not raw_ids or len(raw_ids) > MAX_BATCH
                or any(isinstance(i, bool) or not isinstance(i, int) or i <= 0 for i in raw_ids)):
            raise FinanceValidationError(f"请选择 1–{MAX_BATCH} 张凭证。")
        ids = sorted(set(raw_ids))
        verb = _REVIEW_ACTIONS[action]

        def work(cursor: Any) -> dict[str, Any]:
            done, skipped = [], []
            for voucher_id in ids:
                cursor.execute(
                    "SELECT id, voucher_no, status, period_month, created_by, created_by_id, reviewed_at"
                    " FROM finance_vouchers WHERE id=%s FOR UPDATE", (voucher_id,),
                )
                row = fetchone(cursor)
                label = (row or {}).get("voucher_no") or f"#{voucher_id}"
                reason = None
                if row is None:
                    reason = "凭证不存在"
                elif row["status"] != "submitted":
                    reason = "草稿、已作废或已删除的凭证不用审核"
                elif action == "review" and row["reviewed_at"]:
                    reason = "已审核"
                elif action == "unreview" and not row["reviewed_at"]:
                    reason = "未审核"
                elif is_own_voucher(row, actor) and not actor.is_super_admin:
                    reason = f"制单人不能{verb}自己的凭证"
                else:
                    cursor.execute("SELECT status FROM finance_periods WHERE period_month=%s FOR SHARE", (row["period_month"],))
                    period = fetchone(cursor)
                    if period and period["status"] != "open":
                        reason = f"{row['period_month']} 已封账"
                if reason:
                    skipped.append({"id": voucher_id, "voucher_no": label, "reason": reason})
                    continue
                if action == "review":
                    cursor.execute(
                        "UPDATE finance_vouchers SET reviewed_by=%s, reviewed_by_id=%s, reviewed_at=CURRENT_TIMESTAMP(6),"
                        " revision=revision+1 WHERE id=%s", (actor.label, actor.actor_id[:64], voucher_id),
                    )
                else:
                    cursor.execute(
                        "UPDATE finance_vouchers SET reviewed_by=NULL, reviewed_by_id=NULL, reviewed_at=NULL,"
                        " revision=revision+1 WHERE id=%s", (voucher_id,),
                    )
                done.append({"id": voucher_id, "voucher_no": label})
            return {"action": action, "done": done, "skipped": skipped}

        return self._write(request_id=request_id, action=f"voucher.{action}", target_type="voucher", target_id="batch",
                           payload={"ids": ids, "action": action}, actor=actor, work=work)

    # ---------- 标错（财务第②期，2026-12-05 用户定：标错未处理不能结账） ----------
    def flag_voucher_error(self, voucher_id: int, payload: dict[str, Any], *, request_id: Any,
                           actor: FinanceActor) -> dict[str, Any]:
        """Mark a submitted voucher as wrong (with the reason) or clear the mark once it is fixed."""

        voucher_id = int(voucher_id)
        if not isinstance(payload, dict) or set(payload) - {"action", "reason", "expected_revision"}:
            raise FinanceValidationError("标错请求无效。")
        action = payload.get("action")
        if action not in ("flag", "clear"):
            raise FinanceValidationError("标错操作无效。")
        revision = expected_revision(payload.get("expected_revision"))
        reason = optional_text(payload.get("reason"), "标错原因", 255)
        if action == "flag" and not reason:
            raise FinanceValidationError("请填写标错原因。", code="ERROR_REASON_REQUIRED")

        def work(cursor: Any) -> dict[str, Any]:
            row = self._voucher_row(cursor, voucher_id, lock="FOR UPDATE")
            if row["status"] != "submitted":
                raise FinanceError("VOUCHER_NOT_SUBMITTED", "只有已保存的凭证可以标错。")
            if int(row["revision"]) != revision:
                raise FinanceError("FINANCE_REVISION_CONFLICT", "凭证已被他人修改，请刷新后重试。")
            cursor.execute("SELECT status FROM finance_periods WHERE period_month=%s FOR SHARE", (row["period_month"],))
            period = fetchone(cursor)
            if period and period["status"] != "open":
                raise FinanceError("PERIOD_CLOSED", f"{row['period_month']} 已封账。")
            if action == "flag":
                cursor.execute("UPDATE finance_vouchers SET error_note=%s, error_flagged_by=%s, error_flagged_at=CURRENT_TIMESTAMP(6),"
                               " revision=revision+1 WHERE id=%s", (reason, actor.label, voucher_id))
            else:
                if not row["error_flagged_at"]:
                    raise FinanceError("VOUCHER_NOT_FLAGGED", "这张凭证没有标错。")
                cursor.execute("UPDATE finance_vouchers SET error_note=NULL, error_flagged_by=NULL, error_flagged_at=NULL,"
                               " revision=revision+1 WHERE id=%s", (voucher_id,))
            return self._full_voucher(cursor, voucher_id)

        return self._write(request_id=request_id, action=f"voucher.error_{action}", target_type="voucher", target_id=voucher_id,
                           payload={"action": action, "reason": reason, "expected_revision": revision}, actor=actor, work=work)

    @staticmethod
    def _mark_reviewed(cursor: Any, voucher_id: int, actor: FinanceActor) -> None:
        """Rule-made closing vouchers are reviewed by the super administrator who closes the month."""

        cursor.execute(
            "UPDATE finance_vouchers SET reviewed_by=%s, reviewed_by_id=%s, reviewed_at=CURRENT_TIMESTAMP(6) WHERE id=%s",
            (actor.label, actor.actor_id[:64], voucher_id),
        )

    # ---------- 断号 ----------
    @staticmethod
    def _voucher_gaps(cursor: Any, month: str) -> list[str]:
        """Numbers handed out in the month that no live voucher holds (freed by deletion)."""

        cursor.execute("SELECT last_no FROM finance_voucher_sequences WHERE word=%s AND period_month=%s", (VOUCHER_WORD, month))
        row = fetchone(cursor)
        last = int(row["last_no"]) if row else 0
        cursor.execute("SELECT voucher_no FROM finance_vouchers WHERE period_month=%s AND voucher_no IS NOT NULL", (month,))
        used = {str(r["voucher_no"]) for r in fetchall(cursor)}
        return [no for no in (f"{VOUCHER_WORD}-{month}-{n:04d}" for n in range(1, last + 1)) if no not in used]

    def voucher_gaps(self, month: Any) -> dict[str, Any]:
        month = parse_month(month)
        return self._read(lambda cursor: {"month": month, "gaps": self._voucher_gaps(cursor, month)})

    def renumber_vouchers(self, month: Any, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        """整理断号: renumber the month's numbered vouchers 1..n (by current number or by date)."""

        month = parse_month(month)
        if not isinstance(payload, dict) or set(payload) - {"order"}:
            raise FinanceValidationError("整理断号请求无效。")
        order = payload.get("order") or "number"
        if order not in _RENUMBER_ORDERS:
            raise FinanceValidationError("排序方式无效。")

        def work(cursor: Any) -> dict[str, Any]:
            self._lock_open_period(cursor, month)
            cursor.execute(
                "INSERT IGNORE INTO finance_voucher_sequences (word, period_month, last_no) VALUES (%s, %s, 0)", (VOUCHER_WORD, month),
            )
            cursor.execute("SELECT last_no FROM finance_voucher_sequences WHERE word=%s AND period_month=%s FOR UPDATE",
                           (VOUCHER_WORD, month))
            sort = "voucher_no" if order == "number" else "posting_date, voucher_no"
            cursor.execute(
                f"SELECT id, voucher_no FROM finance_vouchers WHERE period_month=%s AND voucher_no IS NOT NULL ORDER BY {sort}, id FOR UPDATE",
                (month,),
            )
            rows = fetchall(cursor)
            targets = [(int(r["id"]), r["voucher_no"], f"{VOUCHER_WORD}-{month}-{n:04d}") for n, r in enumerate(rows, start=1)]
            changed = [t for t in targets if t[1] != t[2]]
            if changed:
                cursor.executemany("UPDATE finance_vouchers SET voucher_no=%s WHERE id=%s", [(f"~{t[0]}", t[0]) for t in changed])
                cursor.executemany("UPDATE finance_vouchers SET voucher_no=%s, revision=revision+1 WHERE id=%s",
                                   [(t[2], t[0]) for t in changed])
            cursor.execute("UPDATE finance_voucher_sequences SET last_no=%s WHERE word=%s AND period_month=%s",
                           (len(rows), VOUCHER_WORD, month))
            if self._voucher_gaps(cursor, month):
                raise FinanceError("RENUMBER_READBACK_MISMATCH", "整理后仍有断号，本次整理已撤销。", http_status=500)
            return {"month": month, "count": len(rows), "changed": [{"id": t[0], "from": t[1], "to": t[2]} for t in changed]}

        return self._write(request_id=request_id, action="voucher.renumber", target_type="period", target_id=month,
                           payload={"order": order}, actor=actor, work=work)

    # ---------- templates ----------
    def list_voucher_templates(self) -> list[dict[str, Any]]:
        def work(cursor: Any) -> list[dict[str, Any]]:
            cursor.execute("SELECT id, name, content_json, created_by, updated_at FROM finance_voucher_templates ORDER BY name")
            result = []
            for row in fetchall(cursor):
                content = row["content_json"]
                content = json.loads(content) if isinstance(content, (str, bytes)) else content
                result.append({"id": int(row["id"]), "name": row["name"], "created_by": row["created_by"],
                               "updated_at": row["updated_at"].isoformat(sep=" ", timespec="seconds"), **content})
            return result

        return self._read(work)

    def save_voucher_template(self, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        """Create a template, or replace the one with the same name."""

        template = parse_template(payload)
        content = {key: template[key] for key in ("summary", "attachment_count", "lines")}

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT id FROM finance_voucher_templates WHERE name=%s FOR UPDATE", (template["name"],))
            row = fetchone(cursor)
            if row:
                cursor.execute("UPDATE finance_voucher_templates SET content_json=%s, created_by=%s WHERE id=%s",
                               (json_text(content), actor.label, row["id"]))
                return {"id": int(row["id"]), "name": template["name"], "replaced": True}
            cursor.execute("SELECT COUNT(*) AS n FROM finance_voucher_templates")
            if int(fetchone(cursor)["n"]) >= MAX_TEMPLATES:
                raise FinanceError("TEMPLATE_LIMIT", f"模板最多 {MAX_TEMPLATES} 个，请先删除不用的模板。")
            cursor.execute("INSERT INTO finance_voucher_templates (name, content_json, created_by) VALUES (%s, %s, %s)",
                           (template["name"], json_text(content), actor.label))
            return {"id": int(cursor.lastrowid), "name": template["name"], "replaced": False}

        return self._write(request_id=request_id, action="voucher_template.save", target_type="voucher_template",
                           target_id=template["name"], payload=template, actor=actor, work=work)

    def delete_voucher_template(self, template_id: int, *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        template_id = int(template_id)

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("DELETE FROM finance_voucher_templates WHERE id=%s", (template_id,))
            if not cursor.rowcount:
                raise FinanceNotFoundError("模板不存在。", code="TEMPLATE_NOT_FOUND")
            return {"id": template_id, "deleted": True}

        return self._write(request_id=request_id, action="voucher_template.delete", target_type="voucher_template",
                           target_id=template_id, payload={}, actor=actor, work=work)
