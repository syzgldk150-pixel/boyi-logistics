"""The Console and confirmed carrier receipts use the same manual-waybill contract."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

# Fields of a saved Boyi manual waybill an operator may change from the query
# page; the waybill number, source and status are not editable here.
MANUAL_WAYBILL_EDIT_LABELS = {
    "sender_name": "发货人",
    "sender_phone": "发货电话",
    "sender_address": "发货地址",
    "receiver_name": "收货人",
    "receiver_phone": "收货电话",
    "receiver_address": "收货地址",
    "destination_site": "到站",
    "open_date": "开单日期",
    "goods_name_lines": "货物名称",
    "package_type_lines": "包装类型",
    "quantity_lines": "件数",
    "weight_volume": "重量 / 体积",
    "delivery_method": "送货方式",
    "freight_fee": "运费",
    "transfer_fee": "中转费",
    "payment_method": "结算方式",
    "insurance_amount": "保价金额",
    "cod_amount": "代收金额",
    "remark": "备注",
    "receipt_required": "需要回单",
}
MANUAL_WAYBILL_EDIT_FIELDS = tuple(MANUAL_WAYBILL_EDIT_LABELS)


def stored_waybill_text(value: Any) -> str:
    return "" if value is None else str(value)


def manual_waybill_fingerprint(row: dict[str, Any]) -> str:
    """Digest of the editable content and status the operator started from."""
    material = {field: stored_waybill_text(row.get(field)) for field in MANUAL_WAYBILL_EDIT_FIELDS}
    material["status"] = stored_waybill_text(row.get("status"))
    encoded = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


WAYBILL_STATUS_LABELS = {
    "pending": "待发货",
    "in_transit": "运输中",
    "signed": "已签收",
    "cancelled": "已取消",
}


def normalize_waybill_status(value: Any) -> str:
    status = str(value or "").strip().lower()
    if status in WAYBILL_STATUS_LABELS:
        return status
    legacy_map = {
        "待发货": "pending",
        "运输中": "in_transit",
        "运输途中": "in_transit",
        "未签收": "in_transit",
        "签收": "signed",
        "已签收": "signed",
        "已取消": "cancelled",
        "已作废": "cancelled",
        "作废": "cancelled",
        "取消": "cancelled",
    }
    return legacy_map.get(str(value or "").strip(), "in_transit")


# Platforms available for a Boyi waybill's live tracking link.
WAYBILL_LINK_PLATFORMS = {"ronghui": "融辉", "yunda": "韵达", "best": "百世"}
_WAYBILL_LINK_NUMBER = re.compile(r"^[A-Z0-9]{4,40}$")


def normalize_waybill_link(platform: Any, waybill_no: Any) -> tuple[str, str]:
    """Validated (platform, number), or ("", "") to clear; ValueError otherwise."""
    platform_text = str(platform or "").strip().lower()
    number = re.sub(r"\s+", "", str(waybill_no or "")).upper()
    if not platform_text and not number:
        return "", ""
    if platform_text not in WAYBILL_LINK_PLATFORMS:
        raise ValueError("请选择绑定平台：融辉、韵达或百世。")
    if not _WAYBILL_LINK_NUMBER.fullmatch(number):
        raise ValueError("平台运单号应为 4–40 位字母或数字。")
    return platform_text, number


def waybill_link_text(platform: Any, waybill_no: Any) -> str:
    platform_text = str(platform or "")
    number = str(waybill_no or "")
    if not platform_text and not number:
        return ""
    return f"{WAYBILL_LINK_PLATFORMS.get(platform_text, platform_text)} {number}".strip()


_MANUAL_WEIGHT_PART = re.compile(r"^(\d+(?:\.\d+)?)kg$")
_MANUAL_VOLUME_PART = re.compile(r"^(\d+(?:\.\d+)?)m³$")


def split_manual_weight_volume(text: Any) -> tuple[str, str] | None:
    """Split the entry page's weight/volume value; None for unrecognized text."""
    value = str(text or "").strip()
    if not value:
        return "", ""
    weight = volume = ""
    for part in (item.strip() for item in value.split(" / ")):
        weight_match = _MANUAL_WEIGHT_PART.fullmatch(part)
        volume_match = _MANUAL_VOLUME_PART.fullmatch(part)
        if weight_match and not weight and not volume:
            weight = weight_match.group(1)
        elif volume_match and not volume:
            volume = volume_match.group(1)
        else:
            return None
    return weight, volume
