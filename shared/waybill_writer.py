"""Boyi numbering and persistence inside the caller's MySQL transaction."""
from __future__ import annotations

from datetime import datetime
import re
from typing import Any

from shared.logistics_tables import waybill_table

MANUAL_WAYBILL_SEQUENCE_KEY = "boyi_manual_waybill"


def _waybill_date_bound(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    compact = re.sub(r"\s+", "", text)
    patterns = (
        r"(?P<year>\d{4})(?P<month>\d{2})(?P<day>\d{2})",
        r"(?P<year>\d{4})[./-](?P<month>\d{1,2})[./-](?P<day>\d{1,2})",
    )
    for pattern in patterns:
        match = re.fullmatch(pattern, compact)
        if not match:
            continue
        try:
            parsed = datetime(
                int(match.group("year")),
                int(match.group("month")),
                int(match.group("day")),
            )
        except ValueError:
            return text
        return parsed.strftime("%Y-%m-%d")
    return text


def format_manual_waybill_no(sequence_value: int) -> str:
    return f"BY{int(sequence_value):05d}"


class WaybillWriter:
    placeholder = "%s"

    # Shared columns for Boyi waybills (manual and OCR), which no longer carry
    # pickup or delivery fees; platform waybills keep both.
    _WAYBILL_FIELD_NAMES = [
        "waybill_no", "destination_site", "open_date", "receiver_address",
        "receiver_name", "receiver_phone", "sender_name", "sender_phone",
        "goods_name_lines", "package_type_lines", "quantity_lines",
        "weight_volume", "delivery_method", "freight_fee",
        "transfer_fee", "payment_method", "insurance_amount",
        "cod_amount", "remark", "scan_status",
    ]

    def _field_value(self, fields: dict[str, Any], field_name: str) -> str:
        entry = fields.get(field_name, "")
        if isinstance(entry, dict):
            return str(entry.get("value", "") or "")
        return str(entry or "")

    def _insert_waybill(
        self,
        cursor: Any,
        *,
        fields: dict[str, Any],
        document_id: int | None,
        writer_id: str,
        source: str,
        now: str,
    ) -> int:
        columns = [
            "document_id", *self._WAYBILL_FIELD_NAMES,
            "writer_id", "source", "created_at", "updated_at",
        ]
        values = [document_id]
        for fname in self._WAYBILL_FIELD_NAMES:
            value = self._field_value(fields, fname)
            values.append(_waybill_date_bound(value) if fname == "open_date" else value)
        values.extend([writer_id, source, now, now])

        if source == "manual":
            receipt_value = self._field_value(fields, "receipt_required")
            if receipt_value not in ("0", "1"):
                raise ValueError("博益运单回单选项必须明确为 0 或 1")
            columns.append("receipt_required")
            values.append(int(receipt_value))
            columns.append("sender_address")
            values.append(self._field_value(fields, "sender_address"))

        placeholders = ", ".join(self.placeholder for _ in columns)
        col_names = ", ".join(columns)
        table = waybill_table(source)
        sql = f"INSERT INTO {table} ({col_names}) VALUES ({placeholders})"
        cursor.execute(sql, values)
        return int(cursor.lastrowid)

    def _next_manual_waybill_no(self, cursor: Any, now: str) -> str:
        sequence_key = MANUAL_WAYBILL_SEQUENCE_KEY
        cursor.execute(
            (
                "INSERT INTO waybill_sequences "
                f"(sequence_key, current_value, updated_at) VALUES ({self.placeholder}, 1, {self.placeholder}) "
                "ON DUPLICATE KEY UPDATE current_value = current_value + 1, "
                f"updated_at = {self.placeholder}"
            ),
            [sequence_key, now, now],
        )
        cursor.execute(
            f"SELECT current_value FROM waybill_sequences WHERE sequence_key = {self.placeholder} FOR UPDATE",
            [sequence_key],
        )
        row = cursor.fetchone()
        if row is None or row.get("current_value") is None:
            raise ValueError("博益运单流水号状态缺失")
        return format_manual_waybill_no(int(row["current_value"]))

    def create_manual_in_transaction(self, cursor, fields, writer_id, now):
        waybill_no = self._next_manual_waybill_no(cursor, now)
        fields_with_number = dict(fields)
        fields_with_number["waybill_no"] = waybill_no
        waybill_id = self._insert_waybill(
            cursor,
            fields=fields_with_number,
            document_id=None,
            writer_id=writer_id,
            source="manual",
            now=now,
        )
        return waybill_id, waybill_no
