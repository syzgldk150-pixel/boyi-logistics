"""Shared closed validators and opaque evidence helpers for the reviewed Host primitives.

The public handler facade stays in :mod:`host_primitive_handlers`.  This module
contains only deterministic contract validation and broker-owned codec logic,
so the action-specific handler class can remain reviewable without duplicating
security-sensitive validation rules.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import zlib
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable, Mapping, Protocol, Sequence

from agent.automation_plugins.core_adapter import CoreBrokerInvocationContext
from agent.automation_plugins.errors import PluginExecutionError
from agent.automation_plugins.manifest import canonical_json_bytes


AccountDescriptorPort = Callable[[str], Mapping[str, Any]]


class _AccountDescriptorPorts(Protocol):
    describe_account: AccountDescriptorPort


_SENSITIVE_KEY_MARKERS = (
    "password",
    "cookie",
    "credential",
    "secret",
    "token",
    "session",
    "authorization",
)
_MAX_RECORDS = 20_000


def _error(message: str, code: str) -> PluginExecutionError:
    return PluginExecutionError(message, code=code)


def _strict_arguments(arguments: Mapping[str, Any], allowed: set[str]) -> dict[str, Any]:
    values = dict(arguments)
    unknown = set(values) - allowed
    if unknown:
        raise _error("broker primitive received undeclared arguments", "BROKER_ARGUMENT_INVALID")
    return values


def _text(value: object, label: str, *, maximum: int = 1024) -> str:
    result = str(value or "").strip()
    if not result or len(result) > maximum:
        raise _error(f"{label} is invalid", "BROKER_ARGUMENT_INVALID")
    return result


def _clock_site(value: object) -> dict[str, str]:
    if not isinstance(value, Mapping) or set(value) != {
        "sitecode",
        "sitefbcode",
        "sitename",
        "sitefbname",
    }:
        raise _error("clock site is invalid", "BROKER_ARGUMENT_INVALID")
    return {
        "sitecode": _text(value.get("sitecode"), "sitecode", maximum=64),
        "sitefbcode": _text(value.get("sitefbcode"), "sitefbcode", maximum=64),
        "sitename": _text(value.get("sitename"), "sitename", maximum=100),
        "sitefbname": _text(value.get("sitefbname"), "sitefbname", maximum=100),
    }


def _page_size(value: object) -> int:
    if isinstance(value, bool):
        raise _error("page_size is invalid", "BROKER_ARGUMENT_INVALID")
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise _error("page_size is invalid", "BROKER_ARGUMENT_INVALID") from exc
    if not 1 <= result <= 200:
        raise _error("page_size is outside the closed limit", "BROKER_ARGUMENT_INVALID")
    return result


def _business_date(value: object) -> str:
    text = _text(value, "target_date", maximum=10)
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as exc:
        raise _error("target_date is invalid", "BROKER_ARGUMENT_INVALID") from exc


def _optional_finite_number(value: object, label: str) -> int | float | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise _error(f"{label} is invalid", "BROKER_ARGUMENT_INVALID")
    try:
        number = Decimal(str(value))
    except Exception as exc:
        raise _error(f"{label} is invalid", "BROKER_ARGUMENT_INVALID") from exc
    if not number.is_finite():
        raise _error(f"{label} is invalid", "BROKER_ARGUMENT_INVALID")
    if number == number.to_integral_value():
        return int(number)
    return float(number)


def _one_account(context: CoreBrokerInvocationContext) -> str:
    if len(context.account_ids) != 1:
        raise _error("broker action requires exactly one bound account", "BROKER_ROLE_INVALID")
    return context.account_ids[0]


def _one_role_account(context: CoreBrokerInvocationContext, role: str) -> str:
    values = context.account_bindings.get(role)
    if not isinstance(values, tuple) or len(values) != 1 or not values[0]:
        raise _error(
            "broker action requires one exact account for every signed role",
            "BROKER_ROLE_INVALID",
        )
    return values[0]


def _require_context(
    context: CoreBrokerInvocationContext,
    *,
    tool_name: str,
    role: str,
) -> None:
    if context.tool_name != tool_name or context.role != role:
        raise _error("broker action is not valid for this signed tool role", "BROKER_CONTEXT_INVALID")


def _account_descriptor(
    ports: _AccountDescriptorPorts,
    account_id: str,
    *,
    systems: set[str],
) -> dict[str, Any]:
    raw = ports.describe_account(account_id)
    if not isinstance(raw, Mapping):
        raise _error("account adapter returned an invalid descriptor", "BROKER_ACCOUNT_INVALID")
    descriptor = dict(raw)
    if str(descriptor.get("account_id") or "") != account_id:
        raise _error("account adapter changed the exact binding", "BROKER_ACCOUNT_MISMATCH")
    if str(descriptor.get("system") or "").strip().lower() not in systems:
        raise _error("account system does not match the primitive", "BROKER_ACCOUNT_SYSTEM_MISMATCH")
    return descriptor


class _OpaqueCodec:
    _COMPRESSED_PREFIX = b"Z1\0"

    def __init__(self, secret: bytes) -> None:
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("broker cursor secret must contain at least 32 bytes")
        self._secret = secret

    @staticmethod
    def _context_material(context: CoreBrokerInvocationContext, purpose: str) -> bytes:
        return canonical_json_bytes(
            {
                "automation_id": context.automation_id,
                "plugin_version": context.plugin_version,
                "tool_name": context.tool_name,
                "role": context.role,
                "purpose": purpose,
                "account_ids": list(context.account_ids),
                "resource_id": context.resource_id,
            }
        )

    def encode(
        self,
        context: CoreBrokerInvocationContext,
        purpose: str,
        payload: Mapping[str, Any],
    ) -> str:
        body = canonical_json_bytes(dict(payload))
        compressed = self._COMPRESSED_PREFIX + zlib.compress(body, level=9)
        if len(compressed) < len(body):
            body = compressed
        signature = hmac.new(
            self._secret,
            self._context_material(context, purpose) + b"\0" + body,
            hashlib.sha256,
        ).digest()
        return base64.urlsafe_b64encode(body + signature).rstrip(b"=").decode("ascii")

    def decode(
        self,
        context: CoreBrokerInvocationContext,
        purpose: str,
        token: object,
    ) -> dict[str, Any]:
        value = _text(token, "cursor", maximum=2048)
        try:
            padding = "=" * (-len(value) % 4)
            decoded = base64.urlsafe_b64decode((value + padding).encode("ascii"))
            if len(decoded) <= 32:
                raise ValueError("short token")
            body, supplied = decoded[:-32], decoded[-32:]
            expected = hmac.new(
                self._secret,
                self._context_material(context, purpose) + b"\0" + body,
                hashlib.sha256,
            ).digest()
            if not hmac.compare_digest(supplied, expected):
                raise ValueError("bad signature")
            if body.startswith(self._COMPRESSED_PREFIX):
                body = zlib.decompress(body[len(self._COMPRESSED_PREFIX) :])
            payload = json.loads(body.decode("utf-8"))
        except (
            ValueError,
            TypeError,
            UnicodeDecodeError,
            json.JSONDecodeError,
            zlib.error,
        ) as exc:
            raise _error("broker cursor is invalid", "BROKER_CURSOR_INVALID") from exc
        if not isinstance(payload, dict):
            raise _error("broker cursor is invalid", "BROKER_CURSOR_INVALID")
        return payload

    def evidence(
        self,
        context: CoreBrokerInvocationContext,
        label: str,
        payload: Mapping[str, Any],
    ) -> str:
        digest = hmac.new(
            self._secret,
            self._context_material(context, label) + b"\0" + canonical_json_bytes(dict(payload)),
            hashlib.sha256,
        ).hexdigest()
        return f"broker-evidence:{label}:{digest}"


def _page_state(
    codec: _OpaqueCodec,
    context: CoreBrokerInvocationContext,
    purpose: str,
    cursor: object,
    *,
    initial: Mapping[str, Any],
) -> dict[str, Any]:
    if cursor in (None, ""):
        return dict(initial)
    state = codec.decode(context, purpose, cursor)
    if state.get("v") != 1:
        raise _error("broker cursor version is invalid", "BROKER_CURSOR_INVALID")
    return state


def _declared_page_result(
    raw: Mapping[str, Any],
    *,
    expected_total: int | None,
    cumulative: int,
    page_size: int,
) -> tuple[list[Any], int | None, int, bool]:
    items = raw.get("items")
    returned = raw.get("returned")
    if not isinstance(items, list) or isinstance(returned, bool) or not isinstance(returned, int):
        raise _error("source page response is invalid", "BROKER_SOURCE_INVALID")
    if returned < 0 or returned > page_size or returned != len(items):
        raise _error("source page count is invalid", "BROKER_SOURCE_INVALID")
    authoritative = raw.get("total_authoritative") is True
    raw_total = raw.get("total")
    total: int | None = None
    if authoritative:
        if isinstance(raw_total, bool) or not isinstance(raw_total, int) or raw_total < 0:
            raise _error("source total is invalid", "BROKER_SOURCE_INVALID")
        total = raw_total
        if expected_total is not None and expected_total != total:
            raise _error("source total changed during pagination", "BROKER_SOURCE_CHANGED")
    elif expected_total is not None:
        raise _error("source lost its authoritative total", "BROKER_SOURCE_CHANGED")
    next_cumulative = cumulative + returned
    if total is not None:
        if next_cumulative > total:
            raise _error("source returned more rows than its declared total", "BROKER_SOURCE_INVALID")
        if returned == 0 and next_cumulative < total:
            raise _error("source pagination ended before its declared total", "BROKER_PAGINATION_INCOMPLETE")
        complete = next_cumulative == total
    else:
        complete = returned < page_size
    return items, total, next_cumulative, complete


def _scrub_business_value(value: Any, *, private_fields: frozenset[str] = frozenset()) -> Any:
    if isinstance(value, Mapping):
        output: dict[str, Any] = {}
        for raw_key, child in value.items():
            key = str(raw_key)
            normalized = key.strip().lower().replace("-", "_")
            if normalized in private_fields:
                continue
            if normalized in {"account_id", "account_ids", "account_label"} or normalized.endswith(
                ("_account_id", "_account_ids")
            ):
                continue
            if any(marker in normalized for marker in _SENSITIVE_KEY_MARKERS):
                continue
            output[key] = _scrub_business_value(child, private_fields=private_fields)
        return output
    if isinstance(value, list):
        return [_scrub_business_value(item, private_fields=private_fields) for item in value]
    if isinstance(value, tuple):
        return [_scrub_business_value(item, private_fields=private_fields) for item in value]
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _strict_record_list(
    value: object,
    *,
    fields: Sequence[str],
    label: str,
) -> list[dict[str, Any]]:
    if not isinstance(value, list) or len(value) > _MAX_RECORDS:
        raise _error(f"{label} records are invalid", "BROKER_ARGUMENT_INVALID")
    required = set(fields)
    output: list[dict[str, Any]] = []
    for raw in value:
        if not isinstance(raw, Mapping) or set(raw) != required:
            raise _error(f"{label} record schema is invalid", "BROKER_ARGUMENT_INVALID")
        output.append(dict(raw))
    return output


def _nonnegative_int(value: object, label: str, *, maximum: int) -> int:
    if isinstance(value, bool):
        raise _error(f"{label} is invalid", "BROKER_ARGUMENT_INVALID")
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise _error(f"{label} is invalid", "BROKER_ARGUMENT_INVALID") from exc
    if result < 0 or result > maximum:
        raise _error(f"{label} is outside the closed limit", "BROKER_ARGUMENT_INVALID")
    return result


def _committed_result_count(raw: Mapping[str, Any], expected: int) -> None:
    observed = raw.get(
        "record_count",
        raw.get("rows", raw.get("replaced", raw.get("upserted"))),
    )
    if isinstance(observed, bool) or not isinstance(observed, int) or observed != expected:
        raise _error("projection commit count is invalid", "BROKER_PROJECTION_MISMATCH")
