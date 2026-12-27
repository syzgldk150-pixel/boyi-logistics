"""One calculation of the private and public receipt space, used by Console and Agent."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping

from shared import receipt_share_repository as repo
from shared.receipt_share import ReceiptShareError, SHARE_PLATFORMS

MATCH_LIMIT = 5000
PHOTO_KINDS = ("sign", "receipt")


def active(share: Mapping[str, Any], now: datetime) -> bool:
    return (share["status"] == "active" and bool(share["customer_active"])
            and (not share["expires_at"] or share["expires_at"] > now))


def identity(row):
    return row["platform"], row["waybill_no"]


def photo_key(row):
    return row["photo_platform"], row["photo_waybill_no"]


def can_fetch(row):
    return bool(row["photo_platform"]) and (row["platform"] == "boyi" or row["signed"])


def eligible(connection, share, rows):
    if share["scope"] != "approved":
        return rows
    approved = set()
    for platform in {row["photo_platform"] for row in rows if row["photo_platform"]}:
        numbers = [row["photo_waybill_no"] for row in rows if row["photo_platform"] == platform]
        approved.update((platform, number) for number in repo.approved_receipt_waybills(connection, platform, numbers))
    return [row for row in rows if photo_key(row) in approved]


def verified_waybill(connection, share, platform, number):
    """Look up an exact identity independently of pagination and independently of the 5k refresh cap."""
    if platform not in SHARE_PLATFORMS or not isinstance(number, str) or not 1 <= len(number.strip()) <= 128:
        raise ReceiptShareError("请指定平台和运单号。")
    rows = repo.matching_waybills(connection, share, identity=(platform, number.strip()), limit=2)
    if len(rows) != 1 or not eligible(connection, share, rows):
        raise ReceiptShareError("该运单不唯一或不符合本客户、日期及审核范围，请重新核对。")
    return rows[0]


def snapshot(connection, share, *, diagnose=False):
    """Re-resolve live business identities before merging manual uploads and durable exclusions."""
    share_id = share["id"]
    matched = repo.matching_waybills(connection, share, limit=MATCH_LIMIT + 1)
    capped = len(matched) > MATCH_LIMIT
    matched = matched[:MATCH_LIMIT]
    overrides = repo.share_overrides(connection, share_id)
    if capped:
        known = {identity(row) for row in matched}
        pinned = repo.matching_waybills(connection, share, include_pinned=True, limit=len(overrides) + 1)
        matched += [row for row in pinned if identity(row) not in known]
    rows = eligible(connection, share, matched)
    orders = {identity(row): row for row in rows}
    targets = {photo_key(row) for row in rows if can_fetch(row)}
    images = repo.images_of_waybills(connection, targets)
    # Exclude a second platform URL representing the exact same removed file, but
    # do not affect any other waybill, document type or share.
    hidden = {r["image_id"] for r in overrides if r["is_hidden"]}
    hidden_files = {(identity(r), r["kind"], r["content_sha256"]) for r in overrides if r["is_hidden"]}
    seen, archive, items = set(), set(), []
    kinds = set(share["image_types"])

    def include(row, image):
        image_id = image["image_id"] if "image_id" in image else image["id"]
        archive.add(image_id)
        if image["kind"] not in kinds or image_id in seen or image_id in hidden:
            return
        if (identity(row), image["kind"], image["content_sha256"]) in hidden_files:
            return
        seen.add(image_id)
        items.append({"image_id": image_id, "platform": row["platform"], "waybill_no": row["waybill_no"],
                      "shipment_no": row.get("shipment_no") or "", "kind": image["kind"], "seq": image["seq"],
                      "doc_date": image["doc_date"] or row["open_day"] or None})

    for row in rows:
        if can_fetch(row):
            for image in images.get(photo_key(row), ()):
                include(row, image)
    for override in overrides:
        if override["is_upload"] and identity(override) in orders:
            include(orders[identity(override)], override)
    # Per-waybill sequence numbers must still be unique after a hide or a manual upload.
    counts = {}
    for item in items:
        group = item["waybill_no"], item["kind"]
        counts[group] = counts.get(group, 0) + 1
        item["seq"] = counts[group]
    stats = {}
    if diagnose:
        states = repo.waybill_states(connection, targets)
        stats = dict(matched=len(matched), capped=capped, eligible=len(rows), fetchable=len(targets),
                     unsigned=sum(1 for r in rows if r["photo_platform"] and not can_fetch(r)),
                     unlinked=sum(1 for r in rows if not r["photo_platform"]),
                     unapproved=len(matched) - len(rows), archived=len(archive),
                     unchecked=len(targets - states.keys()),
                     failed=sum(bool(v["last_error"]) for v in states.values()),
                     no_images=sum(not (v["last_error"] or v["sign_count"] or v["receipt_count"]) for v in states.values()),
                     **repo.visibility_counts(connection, share_id))
    return number_by_shipment(items), stats


def rebuild(connection, share):
    """Caller holds the share lock through the swap. No remote I/O in this transaction."""
    items, _ = snapshot(connection, share)
    repo.replace_share_items(connection, share["id"], items)
    return len(items)


def number_by_shipment(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Number the pictures of one kind under one delivery note (the waybill number when there is none).

    A file name made of {发货单号} without {运单号} uses these, so two waybills
    of the same delivery note never get the same name. The order is fixed
    (waybill, then picture), so names stay the same between refreshes.
    """

    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in items:
        groups.setdefault((item["shipment_no"] or item["waybill_no"], item["kind"]), []).append(item)
    for members in groups.values():
        members.sort(key=lambda item: (item["waybill_no"], int(item["seq"]), int(item["image_id"])))
        for index, item in enumerate(members, start=1):
            item["shipment_seq"], item["shipment_of"] = index, len(members)
    return items
