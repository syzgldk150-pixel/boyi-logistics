"""连接器流水的异常记录：已封账期间的流水发生变化时记一条，由人确认知悉（财务第③期起流水不再自动记账）."""

from __future__ import annotations

import json
from typing import Any

from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.errors import FinanceError, FinanceNotFoundError, FinanceValidationError
from shared.finance.models import FinanceActor, optional_text


class AnomaliesMixin:
    def list_anomalies(self, *, status: Any = "open") -> list[dict[str, Any]]:
        def work(cursor: Any) -> list[dict[str, Any]]:
            condition = "WHERE status=%s" if status else ""
            cursor.execute(f"SELECT * FROM finance_anomalies {condition} ORDER BY id DESC LIMIT 500", (status,) if status else ())
            return [{"id": int(row["id"]), "kind": row["kind"], "source_id": row["source_id"], "batch_id": row["batch_id"],
                     "period_month": row["period_month"], "status": row["status"],
                     "detail": json.loads(row["detail_json"]) if isinstance(row["detail_json"], (str, bytes)) else row["detail_json"],
                     "acknowledged_by": row["acknowledged_by"], "acknowledge_reason": row["acknowledge_reason"],
                     "created_at": row["created_at"].isoformat(sep=" ", timespec="seconds")} for row in fetchall(cursor)]

        return self._read(work)

    def acknowledge_anomaly(self, anomaly_id: Any, payload: dict[str, Any], *, request_id: Any, actor: FinanceActor) -> dict[str, Any]:
        anomaly_id = int(anomaly_id)
        reason = optional_text((payload or {}).get("reason"), "确认原因", 255)
        if not reason:
            raise FinanceValidationError("请填写确认知悉的原因。", code="ACK_REASON_REQUIRED")

        def work(cursor: Any) -> dict[str, Any]:
            cursor.execute("SELECT status FROM finance_anomalies WHERE id=%s FOR UPDATE", (anomaly_id,))
            row = fetchone(cursor)
            if row is None:
                raise FinanceNotFoundError("异常不存在。", code="ANOMALY_NOT_FOUND")
            if row["status"] != "open":
                raise FinanceError("ANOMALY_NOT_OPEN", "该异常已确认。")
            cursor.execute("UPDATE finance_anomalies SET status='acknowledged', acknowledged_by=%s, acknowledged_at=CURRENT_TIMESTAMP(6),"
                           " acknowledge_reason=%s WHERE id=%s", (actor.label, reason, anomaly_id))
            return {"id": anomaly_id, "status": "acknowledged"}

        return self._write(request_id=request_id, action="anomaly.acknowledge", target_type="anomaly", target_id=anomaly_id,
                           payload={"reason": reason}, actor=actor, work=work)

    @staticmethod
    def _record_anomaly(cursor: Any, kind: str, *, source_id: int | None, batch_id: int | None, period_month: str | None,
                        detail: dict[str, Any]) -> None:
        cursor.execute("INSERT INTO finance_anomalies (kind, source_id, batch_id, period_month, detail_json) VALUES (%s, %s, %s, %s, %s)",
                       (kind, source_id, batch_id, period_month, json_text(detail)))
