"""Business ordering for non-financial operations. The host independently enforces authority."""
from __future__ import annotations

import hashlib
import json

_COMMON = {"kind", "platform"}
_SHIPPING = {"funds", "shipment", "receipt", "printing"}
_SERVICE = {"category", "risk", "ready"}
_DELIVERY = {"funds", "complete", "released", "proof", "receipt", "original", "archive"}
_CATEGORIES = {
    "ronghui": {"published_to_me", "my_published", "work_response", "work_processing", "complaints_against",
                "complaints_filed", "appeals", "problems", "pickups", "orders"},
    "yunda": {"published_to_me", "my_published", "work_orders", "work_order_replies", "arbitrations",
              "problems", "transfers"},
}


def _check(value):
    if not value:
        raise ValueError


def _choose(row):
    platform, kind = row["platform"], row["kind"]
    _check(platform in {"ronghui", "best", "yunda"})
    if kind == "service":
        _check(set(row) == _COMMON | _SERVICE and type(row["ready"]) is bool
               and row["risk"] in {"money", "unknown", "ordinary"}
               and row["category"] in _CATEGORIES.get(platform, ()))
        if row["risk"] == "money":
            return "human_funds"
        if row["risk"] == "unknown":
            return "human_exception"
        if row["category"] in {"orders", "transfers"} and row["ready"]:
            return "accept_pickup"
        if row["category"] in {"work_response", "work_orders"} and row["ready"]:
            return "acknowledge"
        return "human_service"
    _check(row["funds"] in {"zero", "due", "unknown"} and row["receipt"] in {"yes", "no", "unknown"})
    if kind == "shipping":
        _check(set(row) == _COMMON | _SHIPPING
               and row["shipment"] in {"pending", "in_transit", "signed", "cancelled", "unknown"}
               and row["printing"] in {"not_requested", "unknown", "blocked", "unavailable", "pending",
                                       "queued", "not_applicable"})
    else:
        _check(kind == "delivery" and set(row) == _COMMON | _DELIVERY and platform == "ronghui"
               and all(row[key] is None or type(row[key]) is bool for key in ("complete", "released", "original"))
               and row["proof"] in {"ready", "signed", "no_linked_proof", "blocked", "unknown"}
               and row["archive"] in {"archived", "ready", "unknown", "not_checked", "blocked"})
    if row["funds"] == "due":
        return "human_funds"
    if row["funds"] != "zero":
        return "verify_funds"
    if kind == "shipping":
        if row["shipment"] == "signed":
            return {"yes": "review_receipt", "no": "verify_delivery"}.get(row["receipt"], "human_exception")
        if row["shipment"] not in {"pending", "in_transit"}:
            return "human_exception"
        if row["printing"] == "not_requested":
            return "first_copy" if platform == "ronghui" else "human_print"
        if row["printing"] in {"unknown", "blocked", "unavailable"}:
            return "human_print"
        if row["printing"] == "pending":
            return "check_print"
        _check(row["printing"] in {"queued", "not_applicable"})
        return "track"
    if row["complete"] is not True or row["proof"] in {"blocked", "unknown"}:
        return "human_exception"
    if row["proof"] == "no_linked_proof":
        return "await_proof"
    if row["released"] is None and row["archive"] == "not_checked":
        return "inspect_delivery"
    if row["released"] is not True:
        return "human_exception"
    if row["receipt"] not in {"yes", "no"}:
        return "human_exception"
    if row["proof"] == "ready":
        if row["receipt"] == "no":
            return "sign"
        return "sign_and_archive" if row["original"] is True else "await_proof"
    if row["proof"] == "signed":
        if row["receipt"] == "no" or row["archive"] == "archived":
            return "verified"
        if row["archive"] == "ready":
            return "archive"
        return "review_receipt"
    return "human_exception"


def review(rows):
    _check(isinstance(rows, list) and 1 <= len(rows) <= 40)
    decisions = []
    for index, row in enumerate(rows):
        _check(isinstance(row, dict))
        decisions.append({"index": index, "next": _choose(row)})
    packed = json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return {"facts_sha256": hashlib.sha256(packed).hexdigest(), "decisions": decisions}
