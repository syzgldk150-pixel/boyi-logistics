"""Shared, JSON-safe waybill fields consumed by the existing label renderer."""

from collections.abc import Mapping
from datetime import date
import re
from typing import Any

from shared.automation_project_authorization import canonical_sha256
from shared.waybill_links import normalize_waybill_status


WAYBILL_PRINT_FIELDS = (
    "waybill_no", "open_date", "destination_site", "receiver_name",
    "receiver_phone", "receiver_address", "sender_name", "sender_phone",
    "sender_address", "goods_name_lines", "package_type_lines", "quantity_lines",
    "weight_volume", "delivery_method", "freight_fee", "transfer_fee",
    "payment_method", "insurance_amount", "cod_amount", "remark",
)


def build_waybill_print_data(waybill: Mapping[str, Any]) -> dict[str, str | bool]:
    if not str(waybill.get("waybill_no") or "").strip():
        raise ValueError("Waybill number is required for printing")
    data: dict[str, str | bool] = {
        name: str(waybill[name]) if waybill.get(name) is not None else ""
        for name in WAYBILL_PRINT_FIELDS
    }
    data["receipt_required"] = waybill.get("receipt_required") == 1
    return data


PLATFORM_LABEL_SOURCES = {"ronghui": "融辉", "yunda": "韵达"}
PRINT_NUMBER = re.compile(r"[A-Za-z0-9-]{4,40}")


def _open_date(value: Any) -> str:
    text = value.isoformat() if hasattr(value, "isoformat") else str(value or "")
    return text.strip()[:10]


def _platform_row(waybill, linked_lookup):
    source = waybill.get("source")
    if source in PLATFORM_LABEL_SOURCES:
        row = waybill
    else:
        platform = waybill.get("linked_platform")
        linked_no = str(waybill.get("linked_waybill_no") or "").strip()
        if source != "manual" or platform not in PLATFORM_LABEL_SOURCES or not linked_no:
            return None
        row = linked_lookup(platform, linked_no)
        if not row:
            raise LookupError("绑定的平台运单尚未入库，请先在寄件运单查询中查询该平台运单。")
        if row.get("source") != platform or row.get("waybill_no") != linked_no:
            raise LookupError("绑定的平台或单号不一致，请重新查询。")
    if any(normalize_waybill_status(item.get("status")) == "cancelled" for item in (waybill, row)):
        raise LookupError("运单已作废，不能打印或登记打印次数。")
    return row


def _target(row) -> dict[str, str]:
    platform = row["source"]
    waybill_no = str(row.get("waybill_no") or "").strip()
    account_id = str(row.get("source_account_id") or "").strip()
    if not row.get("id") or not PRINT_NUMBER.fullmatch(waybill_no):
        raise LookupError("平台运单信息不完整，请先在寄件运单查询中核对。")
    if not account_id:
        raise LookupError(f"这张{PLATFORM_LABEL_SOURCES[platform]}运单没有记录同步账号，无法确定用哪个账号读取原站面单；"
                          "请重新查询一次该日期的运单后再打印。")
    day = _open_date(row.get("open_date"))
    if platform == "yunda" or day:
        try:
            date.fromisoformat(day)
        except ValueError:
            raise LookupError("平台运单开单日期缺失或无效，请先在寄件运单查询中核对。") from None
    return {"platform": platform, "waybill_no": waybill_no, "account_id": account_id, "open_date": day}


def platform_print_target(waybill: Mapping[str, Any], linked_lookup) -> dict[str, str] | None:
    """Use the original account on the direct or linked platform row, never a guessed account."""
    row = _platform_row(waybill, linked_lookup)
    return _target(row) if row else None


def _identity(row) -> tuple:
    # A status refresh does not change the identity of an uncancelled shipment.
    return (row.get("source"), row.get("id"), row.get("waybill_no"), _open_date(row.get("open_date")),
            row.get("source_record_id"), row.get("source_account_id"),
            row.get("linked_platform"), row.get("linked_waybill_no"))


def platform_print_binding(waybill, by_number, *, source, waybill_id) -> tuple[dict[str, str], str] | None:
    """Check the preview identity again on return from C-Lodop. This digest grants no permissions."""
    if (waybill.get("source"), waybill.get("id")) != (source, waybill_id):
        raise LookupError("运单来源或记录不一致，请重新查询。")

    def unique(platform, number):
        try:
            return by_number(number, source=platform)
        except ValueError:
            raise LookupError("同一来源的单号不唯一，无法核对打印记录。") from None

    row = _platform_row(waybill, unique)
    if row is None:
        return None
    target = _target(row)
    number = str(waybill.get("waybill_no") or "").strip()
    current = unique(source, number) if number else None
    if not current or _identity(current) != _identity(waybill):
        raise LookupError("运单或平台绑定已变化，请重新查询。")
    if normalize_waybill_status(current.get("status")) == "cancelled":
        raise LookupError("运单已作废，不能打印或登记打印次数。")
    return target, canonical_sha256([_identity(current), _identity(row)])
