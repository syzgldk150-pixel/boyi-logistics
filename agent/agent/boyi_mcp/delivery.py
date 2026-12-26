"""Process only existing, driver-confirmed Ronghui proof records at the configured station."""
from __future__ import annotations

import asyncio
import hashlib
import re
from decimal import Decimal
from functools import partial

from agent import driver_worker
from agent.boyi_mcp import ToolProblem
from agent.release_activity import scheduled
from shared.async_work import drain_thread
from shared.driver_dispatch import DriverError, check, event, numeric_text
from shared.identity_permissions import AGENT, CONSOLE

INSPECT = "inspect_delivery_proof"
PROCESS = "process_delivery_proof"
_NUMBER = r"^(?:R[0-9]{11}|RC[0-9]{10}|200[0-9]{7})$"
_REF = r"^[a-f0-9]{64}$"


def _tool(name, description):
    properties = {
        "platform": {"type": "string", "enum": ["ronghui"]},
        "waybill_no": {"type": "string", "pattern": _NUMBER},
    }
    if name == PROCESS:
        properties["proof_ref"] = {"type": "string", "pattern": _REF}
    return {"name": name, "description": description, "inputSchema": {
        "type": "object", "additionalProperties": False, "properties": properties, "required": list(properties),
    }}


TOOLS = [
    _tool(INSPECT, "查询融辉大祥 S 站该主单已由司机提交的签收联、派方回单及核验状态。仅 ready 返回本次凭证引用。"),
    _tool(PROCESS, "真实提交融辉大祥 S 站已交付正常签收及所需派方回单。仅凭 inspect_delivery_proof 返回的 ready 引用执行。"
                   "不得代签、补造凭证或尝试收费。结果不明只核查，禁止重试。"),
]
_JOIN = """ FROM driver_tasks t JOIN driver_proofs p ON p.id=t.proof_id
    AND p.tracking_number=t.tracking_number AND p.driver_id=t.driver_id AND p.revision=t.revision
    WHERE t.tracking_number=%s"""
_STATES = frozenset({"ready", "pilot", "sending", "verify", "review", "checked", "signed", "unknown"})


def allowed(access, name):
    if not access or not access.active or not access.person_id or name not in (INSPECT, PROCESS):
        return False
    permission = "driver.delivery:operate" if name == PROCESS else "driver.delivery:view"
    return access.for_channel(AGENT).allows("business.query") and access.for_channel(CONSOLE).allows(permission)


def _reference(proof):
    # Bind the read to this exact primary key, claimant, revision and pair of originals.
    identity = [proof[k] for k in ("id", "tracking_number", "driver_id", "revision", "sign_digest", "receipt_digest")]
    return hashlib.sha256("|".join(map(str, identity)).encode()).hexdigest()


def _read(db, number):
    with db() as cur:
        cur.execute("""SELECT p.id,p.tracking_number,p.driver_id,p.revision,p.sign_digest,p.receipt_digest,
            p.state,p.signed_at IS NOT NULL AS sign_verified,p.receipt_at IS NOT NULL AS receipt_verified,
            p.receipt_image IS NOT NULL AS has_receipt""" + _JOIN, (number,))
        row = cur.fetchone()
    if row and (row["tracking_number"] != number or row["state"] not in _STATES):
        raise ToolProblem("司机凭证状态或主单不匹配，请核实。")
    return row


def _inspect(row):
    if not row:
        return {"status": "no_linked_proof", "executed": False, "message": "未找到该主单当前关联的司机签收凭证。"}
    result = {
        "status": "read", "executed": False, "proof_state": row["state"],
        "has_receipt_photo": bool(row["has_receipt"]), "sign_verified": bool(row["sign_verified"]),
        "receipt_verified": bool(row["receipt_verified"]),
    }
    if row["state"] == "ready":
        result["proof_ref"] = _reference(row)
    return result


def _claim(db, number, reference, actor):
    # The normal polling worker locks the same proof row. Do not pick the next job
    # or run its queue-wide timeout maintenance from a targeted request.
    with db() as cur:
        cur.execute("SELECT p.*" + _JOIN + " AND p.state='ready' FOR UPDATE OF p SKIP LOCKED", (number,))
        job = cur.fetchone()
        check(job and job["state"] == "ready" and job["tracking_number"] == number and _reference(job) == reference)
        check(job["sign_image"] and not job["signed_at"] and not job["receipt_at"] and not job["reason"])
        row = driver_worker.check_job(cur, job, printing=False)
        check(row["proofState"] == "ready" and not row["detailError"] and not row["handover"])
        for field in ("pay", "cod"):
            value = numeric_text(row[field])
            check(value is not None and Decimal(value).is_zero())
        # submit() independently re-reads both amounts, scope, scans and quantities
        # from the platform and verifies the stored original image digests/barcodes.
        cur.execute("UPDATE driver_proofs SET state='sending' WHERE id=%s AND state='ready'", (job["id"],))
        check(cur.rowcount == 1)
        event(cur, actor, "mcp_sign_request", number, driver=job["driver_id"], revision=job["revision"])
        return job


def _blocked():
    return {"status": "blocked", "executed": False,
            "message": "未领取单票任务。请查看当前司机凭证、自动签收开关、金额及交付条件，勿重复提交。"}


@scheduled("driver_job")
async def _process(db, invocations, number, reference, actor):
    try:
        job = await asyncio.to_thread(_claim, db, number, reference, actor)
    except DriverError:
        return _blocked()
    try:
        result = await driver_worker.execute_reserved(db, invocations, "sign", job, strict_release=True)
        saved = await asyncio.to_thread(_read, db, number)
        if (result.get("verified") is True and result.get("signed") is True and result.get("state") == "signed"
                and saved and _reference(saved) == reference and saved["state"] == "signed"
                and saved["sign_verified"] and bool(saved["has_receipt"]) == bool(job["receipt_image"])
                and (not saved["has_receipt"] or (result.get("received") is True and saved["receipt_verified"]))):
            return {"status": "verified", "executed": True, "sign_verified": True,
                    "receipt_verified": bool(saved["receipt_verified"]), "has_receipt_photo": bool(saved["has_receipt"])}
    except Exception:
        # A lost result or commit response cannot be reported as "not executed".
        pass
    return {"status": "unknown", "executed": None, "retry_allowed": False,
            "message": "签收或回单未取得完整核验。仅查看凭证及原站记录，交办公室核实，禁止重提。"}


async def execute(name, arguments, *, connection_factory, invocations, principal, access):
    if (not allowed(access, name) or not isinstance(principal, dict)
            or principal.get("authenticated_by") != "mcp_client" or principal.get("actor_type") != "mcp"
            or not re.fullmatch(r"[1-9][0-9]{0,19}", str(principal.get("actor_id")))):
        raise ToolProblem("未取得司机派送权限。")
    fields = {"platform", "waybill_no"} | ({"proof_ref"} if name == PROCESS else set())
    if (not isinstance(arguments, dict) or set(arguments) != fields or arguments.get("platform") != "ronghui"
            or not isinstance(arguments.get("waybill_no"), str)
            or not re.fullmatch(_NUMBER, arguments["waybill_no"])):
        raise ToolProblem("仅支持融辉派送主单，不接受额外字段。")
    number = arguments["waybill_no"]
    db = partial(driver_worker.transaction, connection_factory)
    if name == INSPECT:
        return _inspect(await drain_thread(_read, db, number))
    reference = arguments["proof_ref"]
    if not isinstance(reference, str) or not re.fullmatch(_REF, reference) or invocations is None:
        raise ToolProblem("缺少有效的司机凭证引用或受控执行服务。")
    return await _process(db, invocations, number, reference, "mcp:" + str(principal["actor_id"])) or _blocked()
