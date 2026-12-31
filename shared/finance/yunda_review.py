"""Book-scoped, append-only Yunda evidence and audited financial decisions."""

import json

from shared.finance.db import fetchall, fetchone, json_text, request_sha256
from shared.finance.models import parse_month
from shared.finance.yunda_source import check
from shared.finance.yunda_statement import decision, statement


def _history(c, month):
    c.execute("SELECT id,evidence,created_at FROM finance_yunda_decisions WHERE period_month=%s "
              "OR (period_month<%s AND decision_kind='collect') ORDER BY id", (month, month))
    return [dict(json.loads(r["evidence"]), id=r["id"], created_at=str(r["created_at"])) for r in fetchall(c)]


def _latest(c, month):
    c.execute("SELECT id,snapshot,created_at FROM finance_yunda_statements WHERE period_month=%s "
              "ORDER BY id DESC LIMIT 1", (month,))
    row = fetchone(c)
    if not row:
        return None
    doc = statement(json.loads(row["snapshot"]), _history(c, month))
    revision = request_sha256("yunda.book", str(c.book_id), [row["id"], doc["revision"]])
    return {**doc, "id": row["id"], "created_at": str(row["created_at"]), "revision": revision}


class YundaReviewMixin:
    def check_yunda_pull(self):
        def verify(c):
            c.execute("SELECT archived FROM finance_books WHERE id=%s", (c.book_id,))
            book = fetchone(c)
            check(book and not book["archived"], "请先选择可操作的账套。")
        self._read(verify)

    def yunda_statement(self, month):
        month = parse_month(month)
        return self._read(lambda c: _latest(c, month))

    def save_yunda_statement(self, snapshot, *, actor, request_id):
        month = parse_month(snapshot["month"])
        digest = request_sha256("yunda.snapshot", month, snapshot)

        def save(c):
            c.execute("SELECT id,digest FROM finance_yunda_statements WHERE period_month=%s ORDER BY id DESC LIMIT 1",
                      (month,))
            latest = fetchone(c)
            if latest and latest["digest"] == digest:
                return {"id": latest["id"], "duplicate": True}
            statement(snapshot, _history(c, month))
            c.execute("INSERT INTO finance_yunda_statements(period_month,digest,snapshot,actor) VALUES(%s,%s,%s,%s)",
                      (month, digest, json_text(snapshot), actor.actor_id))
            return {"id": c.lastrowid, "duplicate": False}

        return self._write(request_id=request_id, action="yunda.snapshot", target_type="yunda_statement",
                           target_id=month, payload={"digest": digest}, actor=actor, work=save)

    def review_yunda(self, month, body, *, actor, request_id):
        month = parse_month(month)

        def save(c):
            doc = _latest(c, month)
            check(doc, "本月没有已核对的原站明细。")
            evidence = decision(doc, body, actor)
            if previous := evidence.get("previous_id"):
                c.execute("SELECT id FROM finance_yunda_decisions WHERE original_id=%s", (previous,))
                check(not fetchone(c), "原补收已处理，请勿重复抵扣。")
            c.execute("INSERT INTO finance_yunda_decisions(statement_id,period_month,line_key,decision_kind,"
                      "evidence,actor,original_id) VALUES(%s,%s,%s,%s,%s,%s,%s)",
                      (doc["id"], month, evidence["key"], evidence["kind"], json_text(evidence), actor.actor_id,
                       evidence.get("previous_id")))
            return {"id": c.lastrowid}

        return self._write(request_id=request_id, action="yunda.review", target_type="yunda_decision",
                           target_id=month, payload=body, actor=actor, work=save)
