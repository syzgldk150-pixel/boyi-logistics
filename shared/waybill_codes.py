"""Waybill identity rules shared by arrival imports and driver delivery."""

import re
from typing import Any

_R_CHILD_TRACKING_RE = re.compile(r"^(?:R\d{11}|RC\d{10})\d{4}$")
_RONGHUI_NUMERIC_CHILD_TRACKING_RE = re.compile(r"^200\d{11}$")


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def is_receipt_like_tracking(value: Any) -> bool:
    text = _clean_text(value)
    if not text:
        return False
    return text.upper().startswith("H")


def is_child_like_tracking(value: Any, known_tracking_numbers: set[str] | None = None) -> bool:
    text = _clean_text(value)
    if not text or len(text) <= 4:
        return False
    if is_receipt_like_tracking(text):
        return False
    if _R_CHILD_TRACKING_RE.fullmatch(text):
        return True
    if _RONGHUI_NUMERIC_CHILD_TRACKING_RE.fullmatch(text):
        return True
    if known_tracking_numbers is None:
        return False
    return text[:-4] in known_tracking_numbers


def main_tracking_from_scan_code(value: Any, known_tracking_numbers: set[str] | None = None) -> str | None:
    text = _clean_text(value)
    if not text or is_receipt_like_tracking(text):
        return None
    if is_child_like_tracking(text, known_tracking_numbers):
        return text[:-4]
    return text


def should_include_waybill_tracking(
    value: Any,
    *,
    include_receipt_like: bool = False,
    include_child_like: bool = False,
) -> bool:
    if not include_receipt_like and is_receipt_like_tracking(value):
        return False
    if not include_child_like and is_child_like_tracking(value):
        return False
    return True
