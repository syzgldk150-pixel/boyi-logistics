"""Mutual exclusion across scheduled plugins, human-triggered plugin runs and private MCP.

The native pre-write callback takes the claim only after source, identity and fee checks.
A timeout or a failed readback never frees a claim. A person can still use the native page.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from uuid import uuid4

from pymysql.err import IntegrityError

from agent.driver_worker import transaction
from agent.tms_runtime.scripts import customer_service_problem as base
from shared.automation_project_authorization import canonical_sha256

_OPERATIONS = {("ronghui", "order", "accept"): "pickup", ("yunda", "transfer", "accept"): "pickup",
               ("ronghui", "work_order", "respond"): "response", ("yunda", "cssp", "prompt_resp"): "response"}
_UNKNOWN = {"ok": False, "error_code": "WRITE_OUTCOME_UNKNOWN",
            "error": "已进入提交阶段，但无法核实结果。请到原站核对，不要重发。"}
_REFUSED = {"ok": False, "error_code": "REPLY_RULE_REJECTED",
            "error": "无法核实自动操作范围，未发起新提交，请人工复核。"}

# Only locally defined outcomes cross the connector boundary, never carrier errors or response text.
_RESPONSE_CHECKS = {
    "detail_missing": "融辉已返回保存成功，尚未查到本次响应记录。",
    "read_unavailable": "融辉已返回保存成功，未能读取响应记录。",
    "state_unavailable": "已查到本次响应记录，未能核对工单状态。",
    "state_pending": "已查到本次响应记录，工单状态或响应时间尚未对应。",
    "conflict": "工单或响应记录与本次提交不一致，无法确认结果。",
    "receipt_missing": "原站已查到本次响应和状态变更，保存回执未确认。",
    "save_unconfirmed": "未能核实保存回执和本次响应结果。",
    "claim_update": "原站已核实本次响应，本地防重记录更新未确认。",
}


def _unconfirmed_response(reason):
    if not isinstance(reason, str) or reason not in _RESPONSE_CHECKS:
        return dict(_UNKNOWN)
    logging.getLogger(__name__).warning("ronghui_response_unconfirmed reason=%s", reason)
    return {**_UNKNOWN, "error": _RESPONSE_CHECKS[reason] + "请到原站核对，不要重发。"}


def reference(platform, operation, identifier):
    if (platform not in {"ronghui", "yunda"} or operation not in {"pickup", "response"}
            or not isinstance(identifier, str) or not identifier.strip() or len(identifier) > 128
            or identifier != identifier.strip()):
        raise ValueError("invalid automatic service target")
    return canonical_sha256(["automatic-service-v1", platform, operation, identifier])


@dataclass(repr=False)
class Claim:
    factory: object
    platform: str
    operation: str
    identifier: str
    account: str
    origin: str
    attempt: str = field(default_factory=lambda: str(uuid4()), init=False)
    started: bool = field(default=False, init=False)

    @property
    def target(self):
        return reference(self.platform, self.operation, self.identifier)

    def reserve(self):
        if not self.account or self.origin not in {"plugin", "mcp"} or self.started:
            raise ValueError("invalid automatic service claim")
        try:
            with transaction(self.factory) as cur:
                cur.execute("""INSERT INTO automatic_service_claims
                    (target_hash,attempt_id,platform,operation,origin,account_hash,outcome,created_utc,updated_utc)
                    VALUES (%s,%s,%s,%s,%s,%s,'STARTED',UTC_TIMESTAMP(6),UTC_TIMESTAMP(6))""",
                    (self.target, self.attempt, self.platform, self.operation, self.origin, canonical_sha256(self.account)))
        except IntegrityError as exc:
            if not exc.args or exc.args[0] != 1062:
                raise
            raise base.CustomerServiceProblemError(
                "REPLY_RULE_REJECTED", "该平台单据已有自动操作记录，请先核对原站结果，不会重复提交。") from None
        self.started = True

    def verify(self):
        if not self.started:
            raise ValueError("missing automatic service claim")
        with transaction(self.factory) as cur:
            cur.execute("""UPDATE automatic_service_claims SET outcome='VERIFIED',updated_utc=UTC_TIMESTAMP(6)
                WHERE target_hash=%s AND attempt_id=%s AND outcome='STARTED'""", (self.target, self.attempt))
            if cur.rowcount != 1:
                raise ValueError("automatic service attempt no longer current")


def submit(factory, request, *, origin, guard=None):
    """No connector-supplied object can disable the hook or pass callbacks to the carrier."""
    platform = request.get("platform")
    route = (platform, request.get("kind"), request.get("operation"))
    operation = _OPERATIONS.get(route)
    if not operation or request.get("action") != "process":
        return dict(_REFUSED)
    identifier = request["item"]["external_id"]
    claim = Claim(factory, platform, operation, identifier, request["account_id"], origin)
    payload = {**request["payload"], "automatic": True}
    if route == ("yunda", "cssp", "prompt_resp") and payload.get("contact") != "complainant":
        return dict(_REFUSED)

    def before_send(row):
        if guard is not None:
            guard(row)
        claim.reserve()

    try:
        result = base.run_once({**request, "payload": payload}, before_send=before_send)
        if not claim.started:
            return result if result.get("ok") is False else dict(_REFUSED)
        same_target = (result.get("external_id") == identifier and result.get("account_id") == claim.account
                       and result.get("platform") == platform)
        if not same_target:
            return dict(_UNKNOWN)
        if result.get("ok") is True and result.get("verified") is True:
            try:
                claim.verify()
            except Exception:
                if route == ("ronghui", "work_order", "respond"):
                    return _unconfirmed_response("claim_update")
                raise
            return result
        if route == ("ronghui", "work_order", "respond") and result.get("error_code") == "WRITE_OUTCOME_UNKNOWN":
            return _unconfirmed_response(result.get("response_check"))
    except Exception:
        if not claim.started:
            return dict(_REFUSED)
    return dict(_UNKNOWN)
