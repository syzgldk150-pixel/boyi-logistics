"""One explicit driver-proof operation with a separately authorized archival step."""
from __future__ import annotations

import re
from functools import partial

from agent import driver_worker
from agent.boyi_mcp import delivery, fulfillment, fulfillment_archive
from shared.async_work import drain_thread

NAME = "process_delivery_with_archive"
REQUIRES = frozenset({delivery.INSPECT, delivery.PROCESS, *fulfillment.ARCHIVE_TOOLS})
TOOLS = [{"name": NAME, "description": (
    "真实执行融辉大祥 S 站一票正常签收、派方回单上送及门店私有归档。仅接受司机已交的两份原图和当前 proof_ref。"
    "需同时有签收与归档权限，原站和本地逐项回读。部分完成或结果不明只查状态，严禁重提。"
), "inputSchema": delivery._tool(delivery.PROCESS, "")["inputSchema"]}]


def allowed(access):
    return (all(delivery.allowed(access, name) for name in (delivery.INSPECT, delivery.PROCESS))
            and all(fulfillment.allowed(access, name) for name in fulfillment.ARCHIVE_TOOLS))


async def execute(arguments, station, live):
    target = {"platform": "ronghui", "waybill_no": arguments["waybill_no"]}
    output = {**target, "status": "blocked", "executed": False, "delivery": "not_started",
              "archive": "not_started", "retry_allowed": False}
    if (arguments.get("platform") != "ronghui" or set(arguments) != {*target, "proof_ref"}
            or not re.fullmatch(delivery._NUMBER, target["waybill_no"])
            or not re.fullmatch(delivery._REF, arguments["proof_ref"]) or station.receipt_archive_store is None):
        return output

    async def services():
        access = await live.refresh_access()
        if not allowed(access) or access.person_id != station.access.person_id:
            return None
        return dict(access=access, principal=live.principal, connection_factory=station.connection_factory,
                    invocations=station.invocations)

    # No independent job selection. The proof must be the same one at all checkpoints.
    db = partial(driver_worker.transaction, station.connection_factory)
    try:
        common = await services()
        if not common:
            return output
        proof = await delivery.execute(delivery.INSPECT, target, **common)
        if proof.get("proof_ref") != arguments["proof_ref"] or proof.get("has_receipt_photo") is not True:
            return output
        common = await services()
        if not common:
            return output
    except Exception:
        return output

    output.update(status="unknown", executed=None, delivery="unknown")
    try:
        sent = await delivery.execute(delivery.PROCESS, arguments, **common)
        if sent.get("status") == "blocked" and sent.get("executed") is False:
            return {**output, "status": "blocked", "executed": False, "delivery": "blocked"}
        if sent.get("status") != "verified" or not all(sent.get(k) is True for k in
                ("executed", "sign_verified", "has_receipt_photo", "receipt_verified")):
            return output
        output.update(status="partial", executed=True, delivery="verified")
        common = await services()
        if not common:
            return output
        store = station.receipt_archive_store
        snapshot = await fulfillment_archive.inspect(db, station.invocations, store, target["waybill_no"],
                                                     proof_ref=arguments["proof_ref"])
        current = await drain_thread(delivery._read, db, target["waybill_no"])
        if (not current or current["state"] != "signed" or not current["sign_verified"] or not current["receipt_verified"]
                or delivery._reference(current) != arguments["proof_ref"]):
            return output
        state = snapshot.get("status")
        if state == "archived" and snapshot.get("archive_confirmed") is True:
            return {**output, "status": "verified", "archive": "archived"}
        if state != "ready" or not re.fullmatch(delivery._REF, snapshot.get("archive_ref", "")):
            return {**output, "archive": "unknown" if state == "unknown" else "not_started"}
        common = await services()
        if not common:
            return output
        output["archive"] = "unknown"
        saved = await fulfillment.execute(fulfillment.ARCHIVE, {**target, "archive_ref": snapshot["archive_ref"]},
                                          receipt_archive_store=store, **common)
        if (all(saved.get(k) == v for k, v in target.items()) and saved.get("status") == "archived"
                and saved.get("archive_confirmed") is True and saved.get("executed") is True):
            output.update(status="verified", archive="archived")
        elif saved.get("status") in ("blocked", "incomplete") and saved.get("executed") is False:
            output["archive"] = "blocked"
    except Exception:
        # A delivery can be final even if the subsequent NAS request is not.
        pass
    return output
