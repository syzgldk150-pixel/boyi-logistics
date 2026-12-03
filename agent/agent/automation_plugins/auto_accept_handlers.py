"""Reviewed Host primitives for the auto-accept plugins (2026-12-03).

用户定（2026-12-03）：融辉订单、韵达调拨件自动接单各拆成一个独立插件；“读待接单”“接单”这类基础功能
留在主程序，和消息中心“接单”按钮用同一段代码，插件只调用。插件决定隔多久查一次、哪些单接、哪些只提醒、
提醒怎么写、发给谁之前记住哪些已处理过；主程序只负责：

* ``pending``（读）：按实例所选的每个账号读取原站待接单，返回消息中心同一查询的条目与“接单”按钮的
  原页规则结果（``blocked``/``confirm``）；单个账号读取失败只报告该账号。
* ``accept``（外部写）：按 ``slot``（实例账号的序号，不把账号 ID 交给插件）与单号接一单，重新读取记录、
  按原页检查、提交并读回（``original_page_processing``）；登录失效等写入前就停下的记为 ``not_started``，
  写入结果不能确认的记为 ``failed``，从不自动重试。
* ``notify``（外部写）：把插件写好的提醒发到与登录提醒相同的飞书推送目标。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from agent.automation_plugins.core_adapter import CoreBrokerHandler, CoreBrokerInvocationContext
from agent.automation_plugins.errors import PluginExecutionError
from agent.automation_plugins.manifest import canonical_json_bytes
from agent.connector_namespaces import AUTO_ACCEPT_TOOL

TOOL = AUTO_ACCEPT_TOOL
ROLE = "accept_source"
PENDING_ACTION = ("browser.invoke", "auto_accept.pending")
ACCEPT_ACTION = ("browser.invoke", "auto_accept.accept")
NOTIFY_ACTION = ("network.request", "auto_accept.notify")
ACCEPT_KINDS = {"ronghui": "order", "yunda": "transfer"}
MAX_ITEMS_PER_ACCOUNT = 200
MAX_TEXT = 2000
MAX_NOTICE = 4000
_NOT_STARTED_CODES = frozenset({"AUTH_REQUIRED", "AUTH_PENDING_CODE", "BLOCKED_LOGIN", "ACCOUNT_DISABLED"})


@dataclass(frozen=True)
class AutoAcceptPorts:
    describe_account: Callable[[str], Mapping[str, Any]]
    read_pending: Callable[[Mapping[str, Any]], list[Mapping[str, Any]]]
    accept: Callable[[Mapping[str, Any], str], Mapping[str, Any]]
    notify: Callable[[str], bool]


def _error(message: str, code: str) -> PluginExecutionError:
    return PluginExecutionError(message, code=code)


def _text(value: Any, limit: int = 256) -> str:
    return str(value or "").strip()[:limit]


def candidate_from_item(system: str, account_id: str, item: Mapping[str, Any]) -> dict[str, str] | None:
    """A message-center item that carries this account's ``accept`` button, else None."""
    actions = item.get("actions")
    if not isinstance(actions, Mapping) or actions.get("platform") != system:
        return None
    spec = next((spec for spec in actions.get("specs") or () if isinstance(spec, Mapping)
                 and spec.get("kind") == ACCEPT_KINDS[system] and spec.get("operation") == "accept"), None)
    external_id = _text((actions.get("item") or {}).get("external_id"), 128)
    if spec is None or not external_id:
        return None
    if _text(actions.get("account_id")) != account_id:
        raise _error("pending item belongs to another account", "BROKER_SOURCE_INVALID")
    return {"external_id": external_id, "title": _text(item.get("title") or external_id),
            "content": _text(item.get("content"), MAX_TEXT), "source_label": _text(item.get("source_label")),
            "blocked": _text(spec.get("blocked"), 500), "confirm": _text(spec.get("confirm"), 500)}


class _Handlers:
    def __init__(self, ports: AutoAcceptPorts, *, secret: bytes) -> None:
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("auto-accept broker secret must contain at least 32 bytes")
        self._ports = ports
        self._secret = bytes(secret)

    def _evidence(self, context: CoreBrokerInvocationContext, purpose: str, proof: Mapping[str, Any]) -> str:
        body = canonical_json_bytes({
            "context": {"automation_id": context.automation_id, "plugin_version": context.plugin_version,
                        "tool_name": context.tool_name},
            "purpose": purpose, "payload": dict(proof),
        })
        signature = hmac.new(self._secret, body, hashlib.sha256).digest()
        return base64.urlsafe_b64encode(hashlib.sha256(body).digest() + signature).decode("ascii").rstrip("=")

    @staticmethod
    def _require(context: CoreBrokerInvocationContext, action: tuple[str, str]) -> None:
        if (context.tool_name, context.operation, context.action, context.role) != (TOOL, *action, ROLE):
            raise _error("auto-accept broker context is invalid", "BROKER_CONTEXT_INVALID")

    @staticmethod
    def _accounts(context: CoreBrokerInvocationContext) -> tuple[str, ...]:
        accounts = tuple(sorted(context.account_ids or ()))
        if not accounts:
            raise _error("auto-accept requires bound accounts", "BROKER_ACCOUNT_UNAVAILABLE")
        return accounts

    def _descriptor(self, account_id: str) -> dict[str, str]:
        descriptor = self._ports.describe_account(account_id)
        system = _text(descriptor.get("system") if isinstance(descriptor, Mapping) else "").lower()
        if (not isinstance(descriptor, Mapping) or _text(descriptor.get("account_id")) != account_id
                or system not in ACCEPT_KINDS or not _text(descriptor.get("session_profile"))):
            raise _error("auto-accept account binding is invalid", "BROKER_ACCOUNT_MISMATCH")
        return {"account_id": account_id, "system": system, "session_profile": _text(descriptor["session_profile"])}

    def pending(self, context: CoreBrokerInvocationContext, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        self._require(context, PENDING_ACTION)
        if not isinstance(arguments, Mapping) or dict(arguments):
            raise _error("auto-accept pending arguments are invalid", "BROKER_ARGUMENT_INVALID")
        accounts_out: list[dict[str, Any]] = []
        items: list[dict[str, Any]] = []
        for slot, account_id in enumerate(self._accounts(context)):
            descriptor = self._descriptor(account_id)
            entry: dict[str, Any] = {"slot": slot, "system": descriptor["system"], "ok": True, "error": ""}
            try:
                raw = self._ports.read_pending(descriptor)
                found = [c for c in (candidate_from_item(descriptor["system"], account_id, item)
                                     for item in raw if isinstance(item, Mapping)) if c]
            except PluginExecutionError as exc:
                if exc.code == "BROKER_SOURCE_INVALID":
                    raise
                entry.update(ok=False, error=_text(str(exc) or exc.code, 300))
                found = []
            except Exception as exc:  # one account failing never hides the others
                entry.update(ok=False, error=_text(str(exc) or type(exc).__name__, 300))
                found = []
            if len({c["external_id"] for c in found}) != len(found):
                entry.update(ok=False, error="原站待接单列表出现重复单号，本轮不处理这个账号。")
                found = []
            entry["count"] = len(found)
            accounts_out.append(entry)
            items.extend({"slot": slot, **c} for c in found[:MAX_ITEMS_PER_ACCOUNT])
        proof = {"accounts": [{k: a[k] for k in ("slot", "system", "ok", "count")} for a in accounts_out],
                 "items_sha256": hashlib.sha256(canonical_json_bytes(
                     sorted([item["slot"], item["external_id"]] for item in items))).hexdigest()}
        return {"accounts": accounts_out, "items": items,
                "evidence_ref": self._evidence(context, "auto-accept-pending", proof)}

    def accept(self, context: CoreBrokerInvocationContext, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        self._require(context, ACCEPT_ACTION)
        if not isinstance(arguments, Mapping) or set(arguments) != {"slot", "external_id"}:
            raise _error("auto-accept arguments are invalid", "BROKER_ARGUMENT_INVALID")
        slot, external_id = arguments["slot"], arguments["external_id"]
        accounts = self._accounts(context)
        if (type(slot) is not int or not 0 <= slot < len(accounts) or not isinstance(external_id, str)
                or not external_id.strip() or external_id != external_id.strip() or len(external_id) > 128):
            raise _error("auto-accept arguments are invalid", "BROKER_ARGUMENT_INVALID")
        descriptor = self._descriptor(accounts[slot])
        if context.mark_write_started is not None:
            context.mark_write_started()
        try:
            result = self._ports.accept(descriptor, external_id)
        except Exception as exc:  # the write may have started: never retried, reported as unknown
            result = {"ok": False, "error_code": "WRITE_OUTCOME_UNKNOWN", "error": str(exc) or type(exc).__name__}
        if not isinstance(result, Mapping):
            result = {"ok": False, "error_code": "WRITE_OUTCOME_UNKNOWN", "error": "原系统返回无法识别"}
        code = _text(result.get("error_code"), 64).upper()
        message = _text(result.get("error") or result.get("message"), 500)
        if result.get("ok") is True and result.get("verified") is True:
            state, message = "accepted", ""
        elif code in _NOT_STARTED_CODES or _text(result.get("status")) == "auth_required":
            state = "not_started"
        elif code == "REPLY_RULE_REJECTED":
            state = "manual"  # 原页规则在提交前拦下（例如需先确认收费），没有写入
        elif code == "PROBLEM_NOT_FOUND":
            state = "gone"  # 已不在待接单（可能已有人手动接单），没有写入
        else:
            state = "failed"
        proof = {"slot": slot, "external_id": external_id, "state": state, "code": code}
        return {"state": state, "message": message or code,
                "evidence_ref": self._evidence(context, "auto-accept-accept", proof)}

    def notify(self, context: CoreBrokerInvocationContext, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        self._require(context, NOTIFY_ACTION)
        if not isinstance(arguments, Mapping) or set(arguments) != {"text"}:
            raise _error("auto-accept notice arguments are invalid", "BROKER_ARGUMENT_INVALID")
        text = arguments["text"]
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_NOTICE:
            raise _error("auto-accept notice text is invalid", "BROKER_ARGUMENT_INVALID")
        if context.mark_write_started is not None:
            context.mark_write_started()
        try:
            sent = self._ports.notify(text) is True
        except Exception:
            sent = False
        proof = {"text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "sent": sent}
        return {"sent": sent, "evidence_ref": self._evidence(context, "auto-accept-notify", proof)}

    def handler_map(self) -> dict[tuple[str, str], CoreBrokerHandler]:
        return {PENDING_ACTION: self.pending, ACCEPT_ACTION: self.accept, NOTIFY_ACTION: self.notify}


def auto_accept_broker_action_keys() -> frozenset[tuple[str, str]]:
    return frozenset({PENDING_ACTION, ACCEPT_ACTION, NOTIFY_ACTION})


def build_auto_accept_handler_map(ports: AutoAcceptPorts, *, cursor_secret: bytes) -> dict[tuple[str, str], CoreBrokerHandler]:
    return _Handlers(ports, secret=cursor_secret).handler_map()


__all__ = ["ACCEPT_ACTION", "AutoAcceptPorts", "NOTIFY_ACTION", "PENDING_ACTION", "ROLE", "TOOL",
           "auto_accept_broker_action_keys", "build_auto_accept_handler_map", "candidate_from_item"]
