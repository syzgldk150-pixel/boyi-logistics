"""Reviewed Host primitives for authorized automatic customer-service replies (AI phase 4).

The plugin only picks *which* problems to try. Everything that decides whether
a reply may be sent, and what it says, is re-derived here from Host state. Problems
are read live from the original platform (2026-12-04: one source, no collected copy):

* ``candidates`` (read): problems of this invocation's bound accounts that the platform
  shows as waiting for a reply right now and never had an automatic reply, each as an
  opaque signed ``problem`` handle (no business account id field crosses the Connector); the same
  fresh read reports customers asking again after a confirmed automatic reply (their
  template's authorization is revoked) and accounts that could not be read.
* ``draft`` (read; stores only advice and its audit): AI advice for one problem, plus whether it qualifies
  (template authorized for automatic replies, reply follows it, confidence).
* ``reply`` (external write): takes only a ``suggestion_id``. The Host reloads
  the stored advice and re-checks authorization, reads the problem fresh from the
  platform and skips when it no longer waits for a reply, checks the problem's
  account belongs to this invocation's account collection, claims the
  one-per-problem record, sends through the problem page's reply action (which
  reads the reply back on the platform) and records the case. A reply refused by
  the platform's own rules before writing ends as ``refused``; anything else that
  cannot be confirmed ends as ``WRITE_OUTCOME_UNKNOWN`` and is never retried.
* ``notify`` (external write): a Feishu notice to the login-alert target.
"""
from __future__ import annotations

import asyncio
import hashlib
import base64
import hmac
import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from agent.automation_plugins.core_adapter import CoreBrokerInvocationContext
from agent.automation_plugins.errors import PluginExecutionError
from agent.connector_namespaces import CUSTOMER_AUTO_REPLY_TOOL
from shared.automatic_service_rules import automatic_reply_blocked

ROLE = "customer_service_source"
CANDIDATES_KEY = ("projection.invoke", "customer_auto_reply.candidates")
DRAFT_KEY = ("projection.invoke", "customer_auto_reply.draft")
REPLY_KEY = ("browser.invoke", "customer_auto_reply.reply")
NOTIFY_KEY = ("network.request", "customer_auto_reply.notify")
MARKED_WRITE_ACTION_KEYS = frozenset({REPLY_KEY, NOTIFY_KEY})
MAX_NOTICE = 1000
_REFUSED_BEFORE_WRITE = {"REPLY_RULE_REJECTED", "MISSING_REQUIRED_FIELDS", "LOGIN_INFO_MISSING", "PROBLEM_NOT_FOUND"}
"""Reply errors the problem page raises before anything is written to the platform."""
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_REF_FIELDS = ("account_id", "external_id", "source_direction", "waybill_no", "registered_at")


def _error(message: str, code: str) -> PluginExecutionError:
    return PluginExecutionError(message, code=code)


def _require_context(context: CoreBrokerInvocationContext) -> None:
    if context.tool_name != CUSTOMER_AUTO_REPLY_TOOL or context.role != ROLE:
        raise _error("broker action is not valid for this signed tool role", "BROKER_CONTEXT_INVALID")


def _strict(arguments: Mapping[str, Any], allowed: set[str]) -> dict[str, Any]:
    if not isinstance(arguments, Mapping) or set(arguments) - allowed:
        raise _error("primitive arguments are not closed", "BROKER_ARGUMENT_INVALID")
    return dict(arguments)


def _text(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


@dataclass(frozen=True)
class CustomerAutoReplyPorts:
    describe_account: Callable[[str], Mapping[str, Any]]
    customer_action: Callable[[Mapping[str, Any]], Mapping[str, Any]]
    service: Callable[[], Any]
    """Returns the bound ``CustomerServiceAIService`` or ``None`` until the Agent finished starting."""
    notify: Callable[[str], bool] = lambda text: False


class _Handlers:
    def __init__(self, ports: CustomerAutoReplyPorts, *, secret: bytes) -> None:
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("customer auto-reply secret must contain at least 32 bytes")
        self._ports = ports
        self._secret = bytes(secret)

    def _evidence(self, context: CoreBrokerInvocationContext, purpose: str, payload: Mapping[str, Any]) -> str:
        material = json.dumps({"automation_id": context.automation_id, "purpose": purpose, "payload": dict(payload)},
                              sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
        return f"broker-evidence:customer-auto-reply:{purpose}:v1:" + hmac.new(self._secret, material, hashlib.sha256).hexdigest()

    def _problem_handle(self, context: CoreBrokerInvocationContext, ref: Mapping[str, str]) -> str:
        """An opaque problem reference signed for this automation; the Host rejects any handle it did not issue."""
        body = base64.urlsafe_b64encode(json.dumps([ref[field] for field in _REF_FIELDS], ensure_ascii=False,
                                                   separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=")
        return body + "." + self._sign(context, body)

    def _sign(self, context: CoreBrokerInvocationContext, body: str) -> str:
        material = f"problem:{context.automation_id}:{body}".encode("utf-8")
        return hmac.new(self._secret, material, hashlib.sha256).hexdigest()[:32]

    def _read_handle(self, context: CoreBrokerInvocationContext, handle: Any) -> dict[str, str]:
        if not isinstance(handle, str) or len(handle) > 2048 or handle.count(".") != 1:
            raise _error("problem handle is invalid", "BROKER_ARGUMENT_INVALID")
        body, signature = handle.split(".")
        if not hmac.compare_digest(signature, self._sign(context, body)):
            raise _error("problem handle is invalid", "BROKER_ARGUMENT_INVALID")
        values = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode("utf-8"))
        return dict(zip(_REF_FIELDS, (str(value) for value in values)))

    def _service(self) -> Any:
        service = self._ports.service()
        if service is None:
            raise _error("customer-service AI is not available", "BROKER_ACTION_UNAVAILABLE")
        return service

    def candidates(self, context: CoreBrokerInvocationContext, arguments: Mapping[str, Any]):
        _require_context(context)
        values = _strict(arguments, {"max_items"})
        limit = values.get("max_items", 20)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise _error("max_items is invalid", "BROKER_ARGUMENT_INVALID")
        accounts = [str(item) for item in (context.account_ids or ())]
        if not accounts:
            raise _error("this invocation has no bound customer-service account", "BROKER_ACCOUNT_UNAVAILABLE")
        service = self._service()

        async def run() -> Mapping[str, Any]:
            result = await service.auto_candidates(accounts, limit=limit)
            items = [{"problem": self._problem_handle(context, {field: _text(item.get(field), 256) for field in _REF_FIELDS}),
                      "platform": _text(item.get("platform"), 16), "waybill_no": _text(item.get("waybill_no"), 100)}
                     for item in result["items"]]
            reasked = [{key: _text(item.get(key), 100) for key in ("platform", "waybill_no")} for item in result["reasked"]]
            failures = [{"message": _text(item.get("message"), 300)} for item in result["failures"]]
            proof = {"count": len(items), "reasked": len(reasked), "failures": len(failures)}
            return {"items": items, "reasked": reasked, "failures": failures,
                    "evidence_ref": self._evidence(context, "candidates", proof)}
        return run()

    def draft(self, context: CoreBrokerInvocationContext, arguments: Mapping[str, Any]):
        _require_context(context)
        values = self._read_handle(context, _strict(arguments, {"problem"}).get("problem"))
        if str(values.get("account_id") or "") not in {str(item) for item in (context.account_ids or ())}:
            raise _error("problem account is outside this invocation's bound accounts", "BROKER_ACCOUNT_MISMATCH")
        service = self._service()

        async def run() -> Mapping[str, Any]:
            try:
                result = await service.auto_draft(
                    str(values.get("account_id") or ""), str(values.get("external_id") or ""),
                    str(values.get("source_direction") or ""), waybill_no=str(values.get("waybill_no") or ""),
                    registered_at=str(values.get("registered_at") or ""))
            except Exception as exc:  # advice failure is a per-item outcome, not a broken run
                code = str(getattr(exc, "code", "") or "CS_AI_FAILED")
                return {"eligible": False, "reason": code[:64], "suggestion_id": "",
                        "evidence_ref": self._evidence(context, "draft", {"failed": code[:64]})}
            public = {"eligible": bool(result["eligible"]), "reason": str(result["reason"])[:200],
                      "suggestion_id": str(result["suggestion_id"]), "scenario_id": str(result.get("scenario_id") or ""),
                      "confidence": str(result.get("confidence") or "")}
            return {**public, "evidence_ref": self._evidence(context, "draft", public)}
        return run()

    def reply(self, context: CoreBrokerInvocationContext, arguments: Mapping[str, Any]):
        _require_context(context)
        values = _strict(arguments, {"suggestion_id"})
        suggestion_id = str(values.get("suggestion_id") or "")
        if not _UUID.fullmatch(suggestion_id):
            raise _error("suggestion_id is invalid", "BROKER_ARGUMENT_INVALID")
        service = self._service()
        ports = self._ports

        def platform_reply(plan: Mapping[str, Any], descriptor: Mapping[str, Any]) -> Mapping[str, Any]:
            key = plan["key"]
            return ports.customer_action({
                "platform": plan["platform"], "account_id": plan["account_id"], "account_label": plan["account_id"],
                "session_profile": str(descriptor.get("session_profile") or ""), "action": "reply",
                "direction": key[2],
                "item": {"platform": plan["platform"], "external_id": key[1], "source_direction": key[2],
                         "waybill_no": plan["waybill_no"], "status": plan["status"],
                         "registered_at": plan.get("registered_at") or ""},
                "payload": {"reply_text": plan["reply_text"], "prob_status": "已处理", "old_prob_status": plan["status"],
                            "automatic": True, "expected_text": plan["problem_text"], "expected_type": plan["problem_type"]},
            })

        async def run() -> Mapping[str, Any]:
            try:
                plan = await service.auto_reply_plan(suggestion_id)
            except Exception as exc:
                code = str(getattr(exc, "code", "") or "AUTO_NOT_ALLOWED")[:64]
                if code == "AUTO_NOT_NEEDED":
                    # The platform no longer shows it waiting (someone replied meanwhile): nothing to write.
                    proof = {"suggestion_id": suggestion_id, "skipped": "already_replied"}
                    return {"sent": False, "confirmed": False, "skipped": "already_replied",
                            "evidence_ref": self._evidence(context, "reply", proof)}
                raise _error("automatic reply is not authorized", code) from exc
            if plan["account_id"] not in context.account_ids:
                raise _error("problem account is outside this invocation's bound accounts", "BROKER_ACCOUNT_MISMATCH")
            descriptor = await asyncio.to_thread(ports.describe_account, plan["account_id"])
            if (not isinstance(descriptor, Mapping) or str(descriptor.get("account_id") or "") != plan["account_id"]
                    or str(descriptor.get("system") or "").lower() != plan["platform"]):
                raise _error("account binding changed", "BROKER_ACCOUNT_MISMATCH")
            detail = {"problem_text": plan.get("problem_text"), "problem_type": plan.get("problem_type")}
            if not detail["problem_type"] or automatic_reply_blocked(detail, "problem_text", plan.get("reply_text")):
                raise _error("automatic reply requires manual review", "AUTO_NOT_ALLOWED")
            await service.auto_reply_begin(plan)  # one automatic reply per problem, claimed before sending
            if context.mark_write_started is not None:
                context.mark_write_started()
            try:
                raw = await asyncio.to_thread(platform_reply, plan, descriptor)
            except Exception as exc:
                await service.auto_reply_finish(plan, "unknown")
                raise _error("automatic reply outcome is unknown", "WRITE_OUTCOME_UNKNOWN") from exc
            code = str(raw.get("error_code") or "") if isinstance(raw, Mapping) else ""
            if isinstance(raw, Mapping) and raw.get("ok") is not True and code in _REFUSED_BEFORE_WRITE:
                await service.auto_reply_finish(plan, "skipped")  # kept claimed: a person handles it
                proof = {"suggestion_id": suggestion_id, "skipped": "refused", "code": code}
                return {"sent": False, "confirmed": False, "skipped": "refused",
                        "message": _text(raw.get("message"), 200), "evidence_ref": self._evidence(context, "reply", proof)}
            if not isinstance(raw, Mapping) or raw.get("ok") is not True or raw.get("verified") is not True:
                await service.auto_reply_finish(plan, "unknown")
                raise _error("automatic reply was not confirmed on the platform", "WRITE_OUTCOME_UNKNOWN")
            await service.auto_reply_finish(plan, "confirmed")
            expected = re.sub(r"\s+", "", plan["reply_text"])
            proof = {"suggestion_id": suggestion_id, "reply_sha256": hashlib.sha256(expected.encode("utf-8")).hexdigest()}
            return {"sent": True, "confirmed": True, "skipped": "", "platform": plan["platform"],
                    "waybill_no": _text(plan["waybill_no"], 100), "reply_text": _text(plan["reply_text"], 300),
                    "evidence_ref": self._evidence(context, "reply", proof)}
        return run()

    def notify(self, context: CoreBrokerInvocationContext, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        _require_context(context)
        values = _strict(arguments, {"text"})
        text = values.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_NOTICE:
            raise _error("notice text is invalid", "BROKER_ARGUMENT_INVALID")
        if context.mark_write_started is not None:
            context.mark_write_started()
        try:
            sent = self._ports.notify(text) is True
        except Exception:
            sent = False
        proof = {"text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "sent": sent}
        return {"sent": sent, "evidence_ref": self._evidence(context, "notify", proof)}

    def handler_map(self) -> dict[tuple[str, str], Any]:
        return {CANDIDATES_KEY: self.candidates, DRAFT_KEY: self.draft, REPLY_KEY: self.reply, NOTIFY_KEY: self.notify}


def build_customer_auto_reply_handler_map(ports: CustomerAutoReplyPorts, *, cursor_secret: bytes) -> dict[tuple[str, str], Any]:
    return _Handlers(ports, secret=cursor_secret).handler_map()


__all__ = [
    "CANDIDATES_KEY", "CustomerAutoReplyPorts", "DRAFT_KEY", "MARKED_WRITE_ACTION_KEYS", "NOTIFY_KEY", "REPLY_KEY",
    "build_customer_auto_reply_handler_map",
]
