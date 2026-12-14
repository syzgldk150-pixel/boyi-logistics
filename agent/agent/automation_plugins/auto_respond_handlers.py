"""Reviewed Host primitives for the work-order auto-respond plugins (2026-12-04).

用户定（2026-12-04）：融辉、韵达收到的工单自动先“响应”，响应后飞书提醒；韵达要先“接单”到本账号名下
才能“立即响应”，所以先自动接单再响应。与自动接单一样拆成两个独立插件，基础功能留在主程序，和消息中心
“响应”“立即响应”“接单”按钮用同一段代码；插件决定隔多久跑、回复写什么、提醒怎么写、记住哪些已处理过。

* ``pending``（读）：按实例所选的每个账号读取原站需要响应的工单——融辉“收到工单 · 待响应”、韵达
  “收到的待处理工单”里“立即响应”可点（已接单）的；只返回能响应的条目，单个账号读取失败只报告该账号。
* ``receive``（外部写，只韵达）：把本站加急、普通待接单全部接到该账号，读回待接单量确认减少。
* ``respond``（外部写）：按 ``slot``（实例账号序号，不把账号 ID 交给插件）与工单号提交插件给的回复，
  重新读取工单、按原页检查、提交并读回（``original_page_processing``）；韵达外呼人按原页默认用投诉人。
  登录失效等写入前就停下的记为 ``not_started``，原页规则拦下的记为 ``manual``，写入结果不能确认的记为
  ``failed``，从不自动重试。
* ``notify`` 发到登录提醒的飞书推送目标，``notify_wechat`` 只供韵达推送给唯一有效、未限制的超级管理员微信。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping

from agent.automation_plugins.core_adapter import CoreBrokerHandler, CoreBrokerInvocationContext
from agent.automation_plugins.errors import PluginExecutionError
from agent.automation_plugins.manifest import canonical_json_bytes
from agent.connector_namespaces import AUTO_RESPOND_TOOL

TOOL = AUTO_RESPOND_TOOL
ROLE = "respond_source"
PENDING_ACTION = ("browser.invoke", "auto_respond.pending")
RECEIVE_ACTION = ("browser.invoke", "auto_respond.receive")
RESPOND_ACTION = ("browser.invoke", "auto_respond.respond")
NOTIFY_ACTION = ("network.request", "auto_respond.notify")
WECHAT_ACTION = ("network.request", "auto_respond.notify_wechat")
# 原页“响应”按钮：融辉工单工具栏“响应”，韵达工单详情“立即响应”
RESPOND_SPECS = {"ronghui": ("work_order", "respond"), "yunda": ("cssp", "prompt_resp")}
MAX_ITEMS_PER_ACCOUNT = 200
MAX_TEXT = 2000
MAX_REPLY = 500
MAX_NOTICE = 4000
_NOT_STARTED_CODES = frozenset({"AUTH_REQUIRED", "AUTH_PENDING_CODE", "BLOCKED_LOGIN", "ACCOUNT_DISABLED"})


@dataclass(frozen=True)
class AutoRespondPorts:
    describe_account: Callable[[str], Mapping[str, Any]]
    read_pending: Callable[[Mapping[str, Any]], list[Mapping[str, Any]]]
    receive: Callable[[Mapping[str, Any]], Mapping[str, Any]]
    respond: Callable[[Mapping[str, Any], Mapping[str, str], str], Mapping[str, Any]]
    notify: Callable[[str], bool]
    notify_wechat: Callable[[str], Awaitable[bool]] | None = None


def _error(message: str, code: str) -> PluginExecutionError:
    return PluginExecutionError(message, code=code)


def _text(value: Any, limit: int = 256) -> str:
    return str(value or "").strip()[:limit]


def candidate_from_item(system: str, account_id: str, item: Mapping[str, Any]) -> dict[str, str] | None:
    """A message-center item whose respond button is open on this account, else None."""
    actions = item.get("actions")
    if not isinstance(actions, Mapping) or actions.get("platform") != system:
        return None
    kind, operation = RESPOND_SPECS[system]
    spec = next((spec for spec in actions.get("specs") or () if isinstance(spec, Mapping)
                 and spec.get("kind") == kind and spec.get("operation") == operation), None)
    source = actions.get("item") if isinstance(actions.get("item"), Mapping) else {}
    external_id = _text(source.get("external_id"), 128)
    if spec is None or _text(spec.get("blocked")) or not external_id:
        return None  # 原页此时不能响应（没有按钮、已响应、已完结等），不是本插件要处理的工单
    if _text(actions.get("account_id")) != account_id:
        raise _error("pending item belongs to another account", "BROKER_SOURCE_INVALID")
    return {"external_id": external_id, "title": _text(item.get("title") or external_id),
            "content": _text(item.get("content"), MAX_TEXT), "source_label": _text(item.get("source_label")),
            "waybill_no": _text(item.get("waybill_no"), 64), "bill_code": _text(source.get("BILL_CODE"), 64),
            "work_type": _text(source.get("WORK_TYPE"), 128), "work_name": _text(source.get("WORK_NAME"), 128)}


def _state(result: Any) -> tuple[str, str]:
    if not isinstance(result, Mapping):
        result = {"ok": False, "error_code": "WRITE_OUTCOME_UNKNOWN", "error": "原系统返回无法识别"}
    code = _text(result.get("error_code"), 64).upper()
    message = _text(result.get("error") or result.get("message"), 500)
    if result.get("ok") is True and result.get("verified") is True:
        return "done", ""
    if code in _NOT_STARTED_CODES or _text(result.get("status")) == "auth_required":
        return "not_started", message or code
    if code == "REPLY_RULE_REJECTED":
        return "manual", message or code  # 原页规则在提交前拦下，没有写入
    if code == "PROBLEM_NOT_FOUND":
        return "gone", message or code  # 已不在待响应（可能有人手动处理了），没有写入
    return "failed", message or code


class _Handlers:
    def __init__(self, ports: AutoRespondPorts, *, secret: bytes) -> None:
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("auto-respond broker secret must contain at least 32 bytes")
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
            raise _error("auto-respond broker context is invalid", "BROKER_CONTEXT_INVALID")

    @staticmethod
    def _accounts(context: CoreBrokerInvocationContext) -> tuple[str, ...]:
        accounts = tuple(sorted(context.account_ids or ()))
        if not accounts:
            raise _error("auto-respond requires bound accounts", "BROKER_ACCOUNT_UNAVAILABLE")
        return accounts

    def _descriptor(self, account_id: str) -> dict[str, str]:
        descriptor = self._ports.describe_account(account_id)
        system = _text(descriptor.get("system") if isinstance(descriptor, Mapping) else "").lower()
        if (not isinstance(descriptor, Mapping) or _text(descriptor.get("account_id")) != account_id
                or system not in RESPOND_SPECS or not _text(descriptor.get("session_profile"))):
            raise _error("auto-respond account binding is invalid", "BROKER_ACCOUNT_MISMATCH")
        return {"account_id": account_id, "system": system, "session_profile": _text(descriptor["session_profile"])}

    def _slot(self, context: CoreBrokerInvocationContext, slot: Any) -> dict[str, str]:
        accounts = self._accounts(context)
        if type(slot) is not int or not 0 <= slot < len(accounts):
            raise _error("auto-respond arguments are invalid", "BROKER_ARGUMENT_INVALID")
        return self._descriptor(accounts[slot])

    def pending(self, context: CoreBrokerInvocationContext, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        self._require(context, PENDING_ACTION)
        if not isinstance(arguments, Mapping) or dict(arguments):
            raise _error("auto-respond pending arguments are invalid", "BROKER_ARGUMENT_INVALID")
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
                entry.update(ok=False, error="原站工单列表出现重复编号，本轮不处理这个账号。")
                found = []
            entry["count"] = len(found)
            accounts_out.append(entry)
            items.extend({"slot": slot, **c} for c in found[:MAX_ITEMS_PER_ACCOUNT])
        proof = {"accounts": [{k: a[k] for k in ("slot", "system", "ok", "count")} for a in accounts_out],
                 "items_sha256": hashlib.sha256(canonical_json_bytes(
                     sorted([item["slot"], item["external_id"]] for item in items))).hexdigest()}
        return {"accounts": accounts_out, "items": items,
                "evidence_ref": self._evidence(context, "auto-respond-pending", proof)}

    def receive(self, context: CoreBrokerInvocationContext, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        self._require(context, RECEIVE_ACTION)
        if not isinstance(arguments, Mapping) or set(arguments) != {"slot"}:
            raise _error("auto-respond receive arguments are invalid", "BROKER_ARGUMENT_INVALID")
        descriptor = self._slot(context, arguments["slot"])
        if descriptor["system"] != "yunda":
            raise _error("only yunda work orders are received before responding", "BROKER_ARGUMENT_INVALID")
        if context.mark_write_started is not None:
            context.mark_write_started()
        try:
            result = self._ports.receive(descriptor)
        except Exception as exc:  # the write may have started: never retried within this run
            result = {"ok": False, "error_code": "WRITE_OUTCOME_UNKNOWN", "error": str(exc) or type(exc).__name__}
        state, message = _state(result)
        received = 0
        if state == "done":
            counts = result.get("received") if isinstance(result.get("received"), Mapping) else {}
            received = sum(value for value in counts.values() if type(value) is int and value > 0)
            state = "received"
        proof = {"slot": arguments["slot"], "state": state, "received": received}
        return {"state": state, "received": received, "message": message,
                "evidence_ref": self._evidence(context, "auto-respond-receive", proof)}

    def respond(self, context: CoreBrokerInvocationContext, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        self._require(context, RESPOND_ACTION)
        keys = {"slot", "external_id", "bill_code", "work_type", "work_name", "text"}
        if not isinstance(arguments, Mapping) or set(arguments) != keys:
            raise _error("auto-respond arguments are invalid", "BROKER_ARGUMENT_INVALID")
        external_id, text = arguments["external_id"], arguments["text"]
        if (not isinstance(external_id, str) or not external_id.strip() or external_id != external_id.strip()
                or len(external_id) > 128 or not isinstance(text, str) or not text.strip() or len(text) > MAX_REPLY
                or any(not isinstance(arguments[key], str) or len(arguments[key]) > 128
                       for key in ("bill_code", "work_type", "work_name"))):
            raise _error("auto-respond arguments are invalid", "BROKER_ARGUMENT_INVALID")
        descriptor = self._slot(context, arguments["slot"])
        reference = {"external_id": external_id, "BILL_CODE": arguments["bill_code"],
                     "WORK_TYPE": arguments["work_type"], "WORK_NAME": arguments["work_name"]}
        if context.mark_write_started is not None:
            context.mark_write_started()
        try:
            result = self._ports.respond(descriptor, reference, text.strip())
        except Exception as exc:  # the write may have started: never retried, reported as unknown
            result = {"ok": False, "error_code": "WRITE_OUTCOME_UNKNOWN", "error": str(exc) or type(exc).__name__}
        state, message = _state(result)
        state = "responded" if state == "done" else state
        proof = {"slot": arguments["slot"], "external_id": external_id, "state": state,
                 "text_sha256": hashlib.sha256(text.strip().encode("utf-8")).hexdigest()}
        return {"state": state, "message": message,
                "evidence_ref": self._evidence(context, "auto-respond-respond", proof)}

    @staticmethod
    def _notice_text(arguments: Mapping[str, Any]) -> str:
        if not isinstance(arguments, Mapping) or set(arguments) != {"text"}:
            raise _error("auto-respond notice arguments are invalid", "BROKER_ARGUMENT_INVALID")
        text = arguments["text"]
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_NOTICE:
            raise _error("auto-respond notice text is invalid", "BROKER_ARGUMENT_INVALID")
        return text

    def notify(self, context: CoreBrokerInvocationContext, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        self._require(context, NOTIFY_ACTION)
        text = self._notice_text(arguments)
        if context.mark_write_started is not None:
            context.mark_write_started()
        try:
            sent = self._ports.notify(text) is True
        except Exception:
            sent = False
        proof = {"text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "sent": sent}
        return {"sent": sent, "evidence_ref": self._evidence(context, "auto-respond-notify", proof)}

    def notify_wechat(self, context: CoreBrokerInvocationContext, arguments: Mapping[str, Any]):
        self._require(context, WECHAT_ACTION)
        text = self._notice_text(arguments)
        if any(self._descriptor(key)["system"] != "yunda" for key in self._accounts(context)):
            raise _error("WeChat work-order notices require Yunda", "BROKER_ACCOUNT_MISMATCH")
        return self._send_wechat(context, text)

    async def _send_wechat(self, context: CoreBrokerInvocationContext, text: str) -> Mapping[str, Any]:
        if context.mark_write_started is not None:
            context.mark_write_started()
        send = self._ports.notify_wechat
        try:
            sent = send is not None and await send(text) is True
        except Exception:
            sent = False
        proof = {"text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "sent": sent}
        return {"sent": sent, "evidence_ref": self._evidence(context, "auto-respond-wechat", proof)}

    def handler_map(self) -> dict[tuple[str, str], CoreBrokerHandler]:
        return {PENDING_ACTION: self.pending, RECEIVE_ACTION: self.receive,
                RESPOND_ACTION: self.respond, NOTIFY_ACTION: self.notify, WECHAT_ACTION: self.notify_wechat}


def auto_respond_broker_action_keys() -> frozenset[tuple[str, str]]:
    return frozenset({PENDING_ACTION, RECEIVE_ACTION, RESPOND_ACTION, NOTIFY_ACTION, WECHAT_ACTION})


def build_auto_respond_handler_map(ports: AutoRespondPorts, *, cursor_secret: bytes) -> dict[tuple[str, str], CoreBrokerHandler]:
    return _Handlers(ports, secret=cursor_secret).handler_map()


__all__ = ["AutoRespondPorts", "NOTIFY_ACTION", "WECHAT_ACTION", "PENDING_ACTION", "RECEIVE_ACTION", "RESPOND_ACTION", "ROLE", "TOOL",
           "auto_respond_broker_action_keys", "build_auto_respond_handler_map", "candidate_from_item"]
