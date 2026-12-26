"""Archive one verified driver receipt without publishing an image or a share link."""
from __future__ import annotations

from time import monotonic

from agent.boyi_mcp import ToolProblem, delivery
from agent.receipt_share_refresh import normalize_image
from agent.release_activity import scheduled
from agent.tms_runtime import driver_delivery as office
from agent.tms_runtime.direct_execution import call_blocking
from agent.tms_runtime.scripts import receipts_sync
from shared.automation_project_authorization import canonical_sha256
from shared.driver_dispatch import check, digest, event
from shared.finance.delivery_bills import SETTLEMENT_ACCOUNT_ID
from shared.receipt_share import nas_image_path

INSPECT = "inspect_receipt_archive"
WRITE = "archive_verified_receipt"
_OPERATION = "mcp-ronghui-driver-receipt-archive"
_ACTOR = "mcp:station-receipt-archive"
_EVENT = "mcp_receipt_archive"
_ARCHIVED = {"status": "archived", "executed": True, "archive_confirmed": True, "retry_allowed": False}
_UNKNOWN = {"status": "unknown", "executed": None, "archive_confirmed": None, "retry_allowed": False,
            "message": "无法核实完整归档记录。请核对归档及凭证，禁止重传。"}
_BLOCKED = {"status": "blocked", "executed": False, "retry_allowed": False,
            "message": "凭证或归档条件发生变化，未发起归档。"}


def _proof(db, number):
    with db() as cur:
        cur.execute("""SELECT p.id,p.tracking_number,p.driver_id,p.revision,p.sign_image,p.receipt_image,
                       p.sign_digest,p.receipt_digest,p.state,p.verified_code,p.signed_at,p.receipt_at"""
                    + delivery._JOIN, (number,))
        job = cur.fetchone()
    if job is not None:
        check(job["tracking_number"] == number and job["state"] in delivery._STATES)
    return job


def evidence(db, number, *, job=None, for_archive=False):
    """A matching barcode and a platform photo are independent pieces of evidence."""
    job = job or _proof(db, number)
    if job is None:
        return delivery._inspect(None)
    session, _ = office.session()
    facts = office.query(session, number)
    check(type(facts["signed"]) is bool and facts["receipt"] is (job["receipt_image"] is not None))
    if for_archive:
        check(not facts.get("abnormal_sign"), "融辉已有异常签收，请办公室核实，未归档")
    office.validate_photos(job, facts)
    sign = office._has_picture(session, number, office.RONGHUI_SIGN_PIC_TYPE)
    receipt = None
    if facts["receipt"]:
        receipt = office._has_picture(session, number, receipts_sync._ronghui_process_pic_type("派方登记"))
    current = delivery._read(db, number)
    check(current and delivery._reference(job) == delivery._reference(current) and job["state"] == current["state"])
    return {"status": "read", "executed": False, "proof_state": job["state"],
            "original_digests_and_barcodes_checked": True, "receipt_required": facts["receipt"],
            "platform_signed_scan": facts["signed"], "platform_sign_photo_confirmed": sign,
            "platform_delivery_receipt_confirmed": receipt, "uploaded_bytes_match": None, "retry_allowed": False}


def _confirmed(db, job):
    facts = evidence(db, job["tracking_number"], job=job, for_archive=True)
    return all(facts[key] is True for key in ("platform_signed_scan", "platform_sign_photo_confirmed",
                                               "platform_delivery_receipt_confirmed"))


def _missing(job):
    if not job:
        return ["driver_proof"]
    needed = {"signed": job["state"] == "signed" and job["signed_at"], "receipt_confirmation": job["receipt_at"],
              "sign_original": job["sign_image"], "receipt_original": job["receipt_image"],
              "barcode_check": job["verified_code"]}
    return [field for field, value in needed.items() if not value]


def _target(job):
    payload = job["receipt_image"]
    check(digest(payload) == job["receipt_digest"] and digest(job["sign_image"]) == job["sign_digest"])
    original, _, extension = normalize_image(payload)
    check(original == payload)  # Refuse a conversion or resize of an original.
    reference = canonical_sha256([_OPERATION, delivery._reference(job), job["receipt_at"].isoformat()])
    relative = nas_image_path("ronghui", job["tracking_number"], "receipt", job["receipt_digest"],
                              extension, job["receipt_at"].strftime("%Y-%m"))
    # Separate namespace. Never insert into receipt_share_images or receipt_share_items.
    return reference, "driver-verified/" + relative


def _audited(db, job, ref, actor):
    with db() as cur:
        cur.execute("""SELECT id FROM driver_events WHERE tracking_number=%s AND action=%s AND detail=%s
                       AND actor=%s AND task_driver_id=%s AND task_revision=%s LIMIT 2""",
                    (job["tracking_number"], _EVENT, ref, "mcp:" + actor, job["driver_id"], job["revision"]))
        return len(cur.fetchall()) == 1


def _status(db, invocations, store, number, expected_ref, proof_ref=None):
    job = _proof(db, number)
    missing = _missing(job)
    if missing:
        return {"status": "incomplete", "missing": missing, "executed": False, "retry_allowed": False}
    if proof_ref is not None and delivery._reference(job) != proof_ref:
        return dict(_BLOCKED)
    ref, path = _target(job)
    if expected_ref is not None and ref != expected_ref:
        return dict(_BLOCKED)
    record = invocations.repository.by_request(canonical_sha256(["mcp", _ACTOR, _OPERATION, ref]))
    if record is not None:
        args = record.get("arguments_json") or {}
        actor = args.get("requested_by")
        if (record.get("operation") == _OPERATION and record.get("actor_id") == _ACTOR
                and record.get("source") == "mcp" and record.get("request_id") == ref
                and args.get("waybill_no") == number and args.get("archive_ref") == ref
                and isinstance(actor, str) and actor and record.get("status") == "COMPLETED"
                and record.get("result_json") == _ARCHIVED and _audited(db, job, ref, actor)
                and store.exists(path) and store.read(path) == job["receipt_image"]):
            return dict(_ARCHIVED)
        return dict(_UNKNOWN)
    if store.exists(path):
        return dict(_UNKNOWN)
    if expected_ref is None and not _confirmed(db, job):
        return {"status": "incomplete", "missing": ["platform_confirmation"], "executed": False,
                "retry_allowed": False}
    return {"status": "ready", "archive_ref": ref, "archive_confirmed": False, "executed": False,
            "retry_allowed": False}


def _commit(db, store, number, ref, actor, deadline):
    job = _proof(db, number)
    check(not _missing(job))
    actual, path = _target(job)
    check(actual == ref and _confirmed(db, job) and monotonic() < deadline)
    # The committed Direct intent precedes any WebDAV write. A timeout or a
    # concurrent file is never repaired by another PUT, even by a different user.
    check(store.put_if_absent(path, job["receipt_image"]) is True)
    check(store.read(path) == job["receipt_image"])
    with db() as cur:
        cur.execute("""SELECT p.id,p.tracking_number,p.driver_id,p.revision,p.sign_digest,p.receipt_digest,
                       p.state,p.signed_at,p.receipt_at""" + delivery._JOIN + " FOR UPDATE", (number,))
        current = cur.fetchone()
        check(current and current["state"] == "signed" and current["signed_at"] == job["signed_at"]
              and current["receipt_at"] == job["receipt_at"] and delivery._reference(current) == delivery._reference(job))
        event(cur, "mcp:" + actor, _EVENT, number, ref, driver=job["driver_id"], revision=job["revision"])
    return dict(_ARCHIVED)


async def inspect(db, invocations, store, number, *, expected_ref=None, proof_ref=None):
    async def read():
        return await call_blocking(_status, db, invocations, store, number, expected_ref, proof_ref, timeout_sec=65)

    try:
        return await invocations.call_read(operation=INSPECT, account_ids=(SETTLEMENT_ACCOUNT_ID,), handler=read)
    except Exception:
        raise ToolProblem("未能核实司机原件、原站凭证或归档记录，请人工检查。") from None


@scheduled("driver_job")
async def archive(db, invocations, store, number, reference, actor):
    status = await inspect(db, invocations, store, number, expected_ref=reference)
    if status["status"] != "ready":
        return status
    deadline = monotonic() + 45

    async def write():
        try:
            return await call_blocking(_commit, db, store, number, reference, actor, deadline, timeout_sec=75)
        except Exception:
            return dict(_UNKNOWN)

    try:
        await invocations.call_business(
            operation=_OPERATION, source="mcp", actor_id=_ACTOR, request_id=reference,
            arguments={"waybill_no": number, "archive_ref": reference, "requested_by": actor},
            account_ids=(SETTLEMENT_ACCOUNT_ID,),
            resource_keys=(("business", "driver-receipt-archive", SETTLEMENT_ACCOUNT_ID, number),),
            handler=write, write=True, verify=lambda result: result == _ARCHIVED,
        )
        saved = await inspect(db, invocations, store, number, expected_ref=reference)
        if saved == _ARCHIVED:
            return saved
    except Exception:
        pass
    return dict(_UNKNOWN)
