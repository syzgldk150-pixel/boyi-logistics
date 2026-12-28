"""An opaque preview of one native pickup, with no contact or order fields in the projection."""
from __future__ import annotations

from datetime import datetime

from shared.automatic_service_rules import pickup_requires_review
from shared.automation_project_authorization import canonical_sha256
from shared.original_page_actions import (
    DATE_FORMAT, ORDER_PENDING_STATUS, _transfer_additional_charge, automatic_accept_block, order_manual_reason, order_status,
)


def evidence(platform, row):
    """Include the complete native row in the digest. Even an unrelated change requires re-reading."""
    unknown = {"state": "unknown"}
    try:
        if platform == "ronghui":
            if order_manual_reason(row) or pickup_requires_review(platform, row):
                return {"state": "money"}
            if order_status(row) != ORDER_PENDING_STATUS or not row.get("PREPARE_SITE") or not row.get("TX_LOGISTIC_ID"):
                return unknown
            created = row["CREATE_DATE"]
        elif platform == "yunda":
            if _transfer_additional_charge(row) or pickup_requires_review(platform, row):
                return {"state": "money"}
            if not row.get("Order_Id") or not row.get("Replace_Id") or row.get("Abnormal_Type"):
                return unknown
            created = row["Create_Time"]
        else:
            return unknown
        if automatic_accept_block(platform, row):
            return unknown
        date = datetime.strptime(created, DATE_FORMAT)
        if date.strftime(DATE_FORMAT) != created:
            return unknown
        return {"state": "ready", "created": created, "digest": canonical_sha256([platform, row])}
    except (TypeError, ValueError, KeyError, OverflowError):
        return unknown
