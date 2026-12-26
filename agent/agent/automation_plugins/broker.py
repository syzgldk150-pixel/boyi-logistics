"""Single-use local broker for credential-free core adapter access."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import uuid
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, AsyncContextManager, Callable, Mapping, Protocol, Sequence, runtime_checkable

from agent.automation_plugins.errors import PluginExecutionError
from agent.automation_plugins.host_observation import ServiceInvocationResult
from agent.automation_plugins.problem_progress import PICKUP_PROGRESS, SelfPickupProgress
from agent.automation_plugins.host_capability_registry import (
    CapabilityEffect,
    HOST_CAPABILITY_API_VERSION,
    default_host_capability_registry,
    governance_for_effect,
)
from agent.automation_plugins.manifest import canonical_json_bytes
from agent.automation_plugins.service_v2_contract import (
    SERVICE_INVOKE_PER_CALL_LIMIT,
    SYSTEM_CAPABILITY_ROLE,
)
from shared.mcp_execution import ToolRejected, ToolSet, call_request, qualified_tool_name
from shared.redaction import redact_text
from agent.orchestration.execution_resources import EXECUTION_ACTION_SCOPES, ActionKey, LockKey


_OPERATIONS = frozenset(
    {
        "account.context",
        "browser.invoke",
        "browser.session",
        "event.publish",
        "office.invoke",
        "file.read",
        "file.write",
        "http.request",
        "network.request",
        "projection.invoke",
        "ledger.invoke",
        "service.invoke",
        "storage.collection",
        "storage.kv",
    }
)
_SERVICE_V2_OPERATIONS = frozenset(
    {
        "account.context",
        "browser.session",
        "event.publish",
        "file.read",
        "file.write",
        "http.request",
        "service.invoke",
        "storage.collection",
        "storage.kv",
    }
)
_SENSITIVE_KEYS = (
    "api_key",
    "authorization",
    "cookie",
    "credential",
    "password",
    "secret",
    "session",
    "token",
)
_BROKER_FRAME_PREFIX = b"BOYI-BROKER-V2 "
_MAX_BROKER_FRAME_HEADER_BYTES = 64 * 1024
_MAX_BROKER_COMPRESSED_REQUEST_BYTES = 16 * 1024 * 1024
_MAX_BROKER_REQUEST_BYTES = 64 * 1024 * 1024
_TARGET_REF_FIELDS = frozenset(
    {
        "schema", "automation_id", "operation", "action", "role_sha256",
        "binding_sha256", "request_sha256", "business_date_sha256",
        "batch_sha256", "run_sha256", "idempotency_key_sha256",
        "record_count", "content_sha256",
    }
)
_DATE_FIELDS = ("target_date", "business_date", "date")
_BATCH_FIELDS = ("batch_id", "batch_ref")
_RUN_FIELDS = ("run_ref", "run_id")
_IDEMPOTENCY_FIELDS = ("idempotency_key", "contract_sha256")
_RECORD_COLLECTION_FIELDS = (
    "records", "values", "bill_codes", "outcomes", "transactions", "items",
)


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _first_text(arguments: Mapping[str, Any], fields: Sequence[str], *, label: str) -> str:
    values: list[str] = []
    for field in fields:
        if field not in arguments:
            continue
        value = arguments[field]
        if isinstance(value, bool) or not isinstance(value, (str, int)) or not str(value).strip():
            raise PluginExecutionError(
                f"write locator {label} is invalid",
                code="WRITE_ATTEMPT_LOCATOR_INVALID",
            )
        values.append(str(value).strip())
    if len(set(values)) > 1:
        raise PluginExecutionError(
            f"write locator {label} is ambiguous",
            code="WRITE_ATTEMPT_LOCATOR_INVALID",
        )
    return values[0] if values else ""


def _record_count(arguments: Mapping[str, Any]) -> int:
    counts: list[int] = []
    for field in _RECORD_COLLECTION_FIELDS:
        if field not in arguments:
            continue
        value = arguments[field]
        if not isinstance(value, list):
            raise PluginExecutionError(
                "write locator record collection is invalid",
                code="WRITE_ATTEMPT_LOCATOR_INVALID",
            )
        counts.append(len(value))
    if len(counts) > 1 and len(set(counts)) > 1:
        # A multi-collection write has one authoritative primary collection;
        # its action-specific validation below decides whether it is allowed.
        return max(counts)
    return counts[0] if counts else 0


def _generic_record_count(arguments: Mapping[str, Any]) -> int:
    """Count only plainly-shaped collections without rejecting old writes."""

    return max(
        (len(value) for field, value in arguments.items()
         if field in _RECORD_COLLECTION_FIELDS and isinstance(value, list)),
        default=0,
    )


def _optional_locator_text(arguments: Mapping[str, Any], fields: Sequence[str]) -> str:
    """Return an optional scalar only when it is unambiguous and safe to hash."""

    values = {
        str(arguments[field]).strip()
        for field in fields
        if field in arguments
        and not isinstance(arguments[field], bool)
        and isinstance(arguments[field], (str, int))
        and str(arguments[field]).strip()
    }
    return next(iter(values)) if len(values) == 1 else ""


def _extract_write_target_ref(
    *,
    automation_id: str,
    operation: str,
    action: str,
    role: str,
    binding: object,
    request_id: str,
    arguments: Mapping[str, Any],
) -> tuple[dict[str, Any], str]:
    """Build a payload-free locator before adapter invocation.

    Every protected write receives the same redacted durable receipt shape;
    known date, batch, run and idempotency fields are hashed when present.
    """

    if not isinstance(arguments, Mapping) or not isinstance(role, str) or not role.strip():
        raise PluginExecutionError("write locator input is invalid", code="WRITE_ATTEMPT_LOCATOR_INVALID")
    business_date = _optional_locator_text(arguments, _DATE_FIELDS)
    batch = _optional_locator_text(arguments, _BATCH_FIELDS)
    run = _optional_locator_text(arguments, _RUN_FIELDS)
    idempotency = _optional_locator_text(arguments, _IDEMPOTENCY_FIELDS)
    record_count = _generic_record_count(arguments)
    content_sha256 = hashlib.sha256(canonical_json_bytes(dict(arguments))).hexdigest()
    target_ref = {
        "schema": 1,
        "automation_id": automation_id,
        "operation": operation,
        "action": action,
        "role_sha256": _sha256_text(role.strip()),
        "binding_sha256": _sha256_text(str(binding)),
        "request_sha256": _sha256_text(request_id),
        "business_date_sha256": _sha256_text(business_date) if business_date else "",
        "batch_sha256": _sha256_text(batch) if batch else "",
        "run_sha256": _sha256_text(run) if run else "",
        "idempotency_key_sha256": _sha256_text(idempotency) if idempotency else "",
        "record_count": record_count,
        "content_sha256": content_sha256,
    }
    if set(target_ref) != _TARGET_REF_FIELDS:
        raise AssertionError("write target locator schema drifted")
    return target_ref, hashlib.sha256(canonical_json_bytes(target_ref)).hexdigest()


def _is_account_identifier_key(value: object) -> bool:
    normalized = str(value).strip().lower().replace("-", "_")
    return normalized in {"account_id", "account_ids"} or normalized.endswith(
        ("_account_id", "_account_ids")
    )


@dataclass(frozen=True)
class BrokerGrant:
    automation_id: str
    plugin_version: str
    tool_name: str
    expires_at: datetime
    runtime_permissions: Mapping[str, object]
    account_roles: tuple[Mapping[str, object], ...]
    resource_roles: tuple[Mapping[str, object], ...]
    account_bindings: Mapping[str, object]
    resource_bindings: Mapping[str, str]
    # Direct adapter tests do not cross the Broker issuer/write boundary, so
    # they may construct a grant without durable receipt context.  Issuer
    # consume still rejects every write unless its exact context and recorder
    # are present.
    write_attempt_context: Mapping[str, object] = field(default_factory=dict)
    execution_resource_keys: tuple[tuple[str, ...], ...] = ()
    execution_action_scopes: Mapping[ActionKey, tuple[LockKey, ...]] = field(default_factory=dict)
    on_completion: Callable[[Callable[[], None]], None] | None = field(default=None, repr=False, compare=False)
    pickup_progress: SelfPickupProgress | None = field(default=None, repr=False, compare=False)
    # Read-only view of this grant's completed Host calls, for a reviewed
    # primitive that must prove submitted data came from an earlier call.
    host_call_observations: Callable[[], tuple[Mapping[str, Any], ...]] | None = field(
        default=None, repr=False, compare=False
    )


@dataclass
class _BrokerGrantState:
    grant: BrokerGrant
    remaining_calls: int
    request_ids: set[str]
    consumed_calls: int = 0
    started_mutating_calls: int = 0
    pending_write_calls: dict[str, tuple[str, str, str, object, dict[str, Any]]] = field(
        default_factory=dict
    )
    dynamic_effect_calls: set[str] = field(default_factory=set)
    completed_calls: dict[str, dict[str, Any]] = field(default_factory=dict)
    operation_call_counts: dict[tuple[str, str], int] = field(default_factory=dict)


@runtime_checkable
class CoreAutomationBrokerAdapterPort(Protocol):
    async def invoke(
        self,
        *,
        grant: BrokerGrant,
        operation: str,
        action: str,
        role: str,
        binding: object,
        arguments: Mapping[str, Any],
        mark_write_started: Callable[[], None] | None = None,
        write_operation_guard: Callable[..., AsyncContextManager] | None = None,
    ) -> Mapping[str, Any]:
        """Revalidate exact sessions/resources and return redacted business data.

        Account-backed operations must fail ``BLOCKED_LOGIN`` when any selected
        account is missing, inactive or unauthenticated. Implementations may
        never substitute another account or return credential/session values.
        """


class LocalBrokerCapabilityIssuer:
    """Store token digests and a bounded, replay-protected invocation grant."""

    def __init__(
        self,
        socket_path: Path | str,
        *,
        write_attempt_recorder: Callable[[Mapping[str, object]], None] | None = None,
    ) -> None:
        self._socket_path = Path(socket_path).resolve()
        if self._socket_path == self._socket_path.parent:
            raise ValueError("broker socket path is unsafe")
        self._grants: dict[str, _BrokerGrantState] = {}
        self._lock = threading.Lock()
        self._write_attempt_recorder = write_attempt_recorder
        self._closing: set[str] = set()
        self._host_tasks: dict[str, set[asyncio.Task]] = {}
        self._completion_callbacks: dict[str, list[Callable[[], None]]] = {}

    def _register_completion(self, digest: str, callback: Callable[[], None]) -> None:
        with self._lock:
            if digest not in self._grants:
                raise PluginExecutionError("invocation already finished", code="BROKER_CAPABILITY_INVALID")
            self._completion_callbacks.setdefault(digest, []).append(callback)

    def register_host_call(self, capability: str, task: asyncio.Task) -> None:
        digest = hashlib.sha256(capability.encode("ascii")).hexdigest()
        with self._lock:
            if digest in self._closing or digest not in self._grants:
                raise PluginExecutionError("invocation is stopping", code="BROKER_CAPABILITY_INVALID")
            self._host_tasks.setdefault(digest, set()).add(task)
        task.add_done_callback(lambda done: self._host_tasks.get(digest, set()).discard(done))

    async def drain_host_calls(self, capability: str) -> None:
        """Stop admitting calls and wait for already dispatched host work.

        Cancelling an await cannot stop a synchronous platform operation. Its
        real completion must precede releasing the invocation's resources.
        """
        digest = hashlib.sha256(capability.encode("ascii")).hexdigest()
        with self._lock:
            self._closing.add(digest)
            tasks = tuple(self._host_tasks.get(digest, ()))
        if tasks:
            waiter = asyncio.gather(*tasks, return_exceptions=True)
            try:
                await asyncio.shield(waiter)
            except asyncio.CancelledError:
                await asyncio.shield(waiter)
                raise

    @property
    def broker_endpoint(self) -> str:
        return f"unix://{self._socket_path}"

    @property
    def broker_socket_path(self) -> Path:
        return self._socket_path

    def issue(
        self,
        *,
        automation_id: str,
        plugin_version: str,
        tool_name: str,
        ttl_seconds: int,
        runtime_permissions: Mapping[str, object],
        account_roles: Sequence[Mapping[str, object]],
        resource_roles: Sequence[Mapping[str, object]],
        account_bindings: Mapping[str, object],
        resource_bindings: Mapping[str, str],
        write_attempt_context: Mapping[str, object] | None = None,
    ) -> str:
        ttl = max(1, min(int(ttl_seconds), 3600))
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode("ascii")).hexdigest()
        from shared.execution_resource_journal import EXECUTION_RESOURCE_KEYS

        progress = PICKUP_PROGRESS.get()
        identity = write_attempt_context or {}
        grant = BrokerGrant(
            pickup_progress=progress if (
                progress is not None and progress.invocation_id == identity.get("invocation_id")
                and identity.get("plugin_id") == "self_pickup_problem_upload_v2"
            ) else None,
            automation_id=str(automation_id),
            plugin_version=str(plugin_version),
            tool_name=str(tool_name),
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=ttl),
            runtime_permissions=dict(runtime_permissions),
            account_roles=tuple(dict(role) for role in account_roles),
            resource_roles=tuple(dict(role) for role in resource_roles),
            account_bindings=dict(account_bindings),
            resource_bindings=dict(resource_bindings),
            write_attempt_context=dict(write_attempt_context or {}),
            execution_resource_keys=EXECUTION_RESOURCE_KEYS.get(),
            execution_action_scopes=dict(EXECUTION_ACTION_SCOPES.get()),
            on_completion=lambda callback: self._register_completion(digest, callback),
            host_call_observations=lambda: self.broker_call_observations(token),
        )
        raw_limit = runtime_permissions.get("max_broker_calls")
        if isinstance(raw_limit, bool) or not isinstance(raw_limit, int) or not 0 <= raw_limit <= 1000:
            raise PluginExecutionError(
                "signed broker call limit is invalid",
                code="BROKER_CONTRACT_INVALID",
            )
        with self._lock:
            now = datetime.now(timezone.utc)
            self._grants = {
                key: state
                for key, state in self._grants.items()
                if state.grant.expires_at > now or self._host_tasks.get(key) or self._completion_callbacks.get(key)
            }
            self._grants[digest] = _BrokerGrantState(
                grant=grant,
                remaining_calls=raw_limit,
                request_ids=set(),
            )
        return token

    def revoke(self, capability: str) -> None:
        digest = hashlib.sha256(str(capability).encode("ascii", errors="ignore")).hexdigest()
        with self._lock:
            self._grants.pop(digest, None)
            self._host_tasks.pop(digest, None)
            self._closing.discard(digest)
            callbacks = self._completion_callbacks.pop(digest, ())
        for callback in callbacks:
            callback()

    def consumed_call_count(self, capability: str) -> int:
        """Legacy diagnostic counter; never use this to infer a write."""
        digest = hashlib.sha256(str(capability).encode("ascii", errors="ignore")).hexdigest()
        with self._lock:
            state = self._grants.get(digest)
            if state is None:
                raise PluginExecutionError(
                    "core broker capability observation is unavailable",
                    code="BROKER_OBSERVATION_UNAVAILABLE",
                )
            return state.consumed_calls

    def started_mutating_call_count(self, capability: str) -> int:
        """Return only signed writes that crossed the adapter invocation boundary."""

        digest = hashlib.sha256(str(capability).encode("ascii", errors="ignore")).hexdigest()
        with self._lock:
            state = self._grants.get(digest)
            if state is None:
                raise PluginExecutionError(
                    "core broker capability observation is unavailable",
                    code="BROKER_OBSERVATION_UNAVAILABLE",
                )
            return state.started_mutating_calls

    def broker_call_observations(
        self,
        capability: str,
    ) -> tuple[Mapping[str, Any], ...]:
        """Return Host-observed successful Broker results for one invocation."""

        digest = hashlib.sha256(
            str(capability).encode("ascii", errors="ignore")
        ).hexdigest()
        with self._lock:
            state = self._grants.get(digest)
            if state is None:
                raise PluginExecutionError(
                    "core broker capability observation is unavailable",
                    code="BROKER_OBSERVATION_UNAVAILABLE",
                )
            return tuple(
                json.loads(canonical_json_bytes(observation))
                for observation in state.completed_calls.values()
            )

    def record_broker_call_result(
        self,
        capability: str,
        *,
        request_id: str,
        operation: str,
        action: str,
        role: str,
        arguments: Mapping[str, Any],
        result: Mapping[str, Any],
        evidence_ref: str | None,
        write_started: bool,
        service_target: Mapping[str, str] | None = None,
    ) -> None:
        """Capture a successful redacted Host result outside plugin JSON."""

        normalized_request_id = str(uuid.UUID(str(request_id)))
        digest = hashlib.sha256(
            str(capability).encode("ascii", errors="ignore")
        ).hexdigest()
        observation = {
            "request_id": normalized_request_id,
            "operation": str(operation),
            "action": str(action),
            "role": str(role),
            "arguments_sha256": hashlib.sha256(
                canonical_json_bytes(dict(arguments))
            ).hexdigest(),
            "write_started": bool(write_started),
            "evidence_ref": evidence_ref,
            "result": json.loads(canonical_json_bytes(dict(result))),
        }
        if service_target is not None:
            observation["service_target"] = dict(service_target)
        with self._lock:
            state = self._grants.get(digest)
            if (
                state is None
                or normalized_request_id not in state.request_ids
                or normalized_request_id in state.completed_calls
            ):
                raise PluginExecutionError(
                    "core broker result observation is invalid",
                    code="BROKER_OBSERVATION_UNAVAILABLE",
                )
            state.completed_calls[normalized_request_id] = observation

    def consume(
        self,
        capability: str,
        *,
        request_id: str,
        operation: str,
        action: str,
        role: str,
        arguments: Mapping[str, Any] | None = None,
    ) -> tuple[BrokerGrant, object]:
        if operation not in _OPERATIONS:
            raise PluginExecutionError("core broker operation is unsupported", code="BROKER_OPERATION_DENIED")
        try:
            normalized_request_id = str(uuid.UUID(str(request_id)))
        except (ValueError, TypeError, AttributeError) as exc:
            raise PluginExecutionError(
                "core broker request_id is invalid",
                code="BROKER_REQUEST_INVALID",
            ) from exc
        digest = hashlib.sha256(str(capability).encode("ascii", errors="ignore")).hexdigest()
        with self._lock:
            state = self._grants.get(digest)
            if state is None or datetime.now(timezone.utc) >= state.grant.expires_at:
                self._grants.pop(digest, None)
                state = None
        if state is None:
            raise PluginExecutionError("core broker capability is invalid or expired", code="BROKER_CAPABILITY_INVALID")
        grant = state.grant
        raw_contracts = grant.runtime_permissions.get("broker_operations")
        if not isinstance(raw_contracts, list):
            raise PluginExecutionError("signed broker contract is invalid", code="BROKER_CONTRACT_INVALID")
        matches = [
            contract
            for contract in raw_contracts
            if isinstance(contract, Mapping)
            and contract.get("operation") == operation
            and contract.get("action") == action
        ]
        if len(matches) != 1:
            raise PluginExecutionError(
                "broker operation/action is not signed for this plugin",
                code="BROKER_OPERATION_DENIED",
            )
        contract = matches[0]
        v2_fields = {
            "operation",
            "action",
            "roles",
            "effect",
            "broker_effect",
            "governance",
            "dynamic_effect",
        }
        v2_limited_fields = v2_fields | {"per_action_limit"}
        if frozenset(contract) in {
            frozenset(v2_fields),
            frozenset(v2_limited_fields),
        }:
            try:
                effect = CapabilityEffect(str(contract.get("effect") or ""))
            except (TypeError, ValueError) as exc:
                raise PluginExecutionError(
                    "broker effect classification is not signed",
                    code="BROKER_CONTRACT_INVALID",
                ) from exc
            governance = contract.get("governance")
            if not isinstance(governance, Mapping) or canonical_json_bytes(
                dict(governance)
            ) != canonical_json_bytes(governance_for_effect(effect).to_mapping()):
                raise PluginExecutionError(
                    "broker effect governance is invalid",
                    code="BROKER_CONTRACT_INVALID",
                )
            broker_effect = contract.get("broker_effect")
            dynamic_effect = contract.get("dynamic_effect")
            if (
                not isinstance(dynamic_effect, bool)
                or broker_effect != governance_for_effect(effect).broker_effect
                or (
                    dynamic_effect
                    and not (
                        operation == "service.invoke"
                        and effect is CapabilityEffect.EXTERNAL_WRITE
                        and broker_effect == "write"
                    )
                )
                or (not dynamic_effect and operation == "service.invoke")
            ):
                raise PluginExecutionError(
                    "broker dynamic effect contract is invalid",
                    code="BROKER_CONTRACT_INVALID",
                )
            if dynamic_effect:
                signed_limit = contract.get("per_action_limit")
                if "per_action_limit" not in contract:
                    per_action_limit = SERVICE_INVOKE_PER_CALL_LIMIT
                elif (
                    isinstance(signed_limit, bool)
                    or not isinstance(signed_limit, int)
                    or not 1 <= signed_limit <= 1000
                ):
                    raise PluginExecutionError(
                        "signed service action call limit is invalid",
                        code="BROKER_CONTRACT_INVALID",
                    )
                else:
                    per_action_limit = signed_limit
            else:
                if "per_action_limit" in contract:
                    raise PluginExecutionError(
                        "signed Host capability cannot override its call limit",
                        code="BROKER_CONTRACT_INVALID",
                    )
                try:
                    descriptor = default_host_capability_registry().resolve(
                        api_version=HOST_CAPABILITY_API_VERSION,
                        capability=operation,
                        action=action,
                    )
                except PluginExecutionError as exc:
                    raise PluginExecutionError(
                        "signed Host capability is unavailable",
                        code="CAPABILITY_UNAVAILABLE",
                    ) from exc
                if (
                    descriptor.governance.effect is not effect
                    or descriptor.governance.broker_effect != broker_effect
                ):
                    raise PluginExecutionError(
                        "signed Host capability governance drifted",
                        code="BROKER_CONTRACT_INVALID",
                    )
                per_action_limit = descriptor.per_call_limit
        else:
            raise PluginExecutionError(
                "signed broker operation contract is invalid",
                code="BROKER_CONTRACT_INVALID",
            )
        allowed_roles = contract.get("roles")
        if not isinstance(allowed_roles, list) or role not in allowed_roles:
            raise PluginExecutionError(
                "broker role is not signed for this operation",
                code="BROKER_ROLE_DENIED",
            )
        if operation.startswith("browser.") and grant.runtime_permissions.get("browser") is not True:
            raise PluginExecutionError("browser adapter was not signed for this plugin", code="BROKER_OPERATION_DENIED")
        if operation.startswith("office.") and grant.runtime_permissions.get("office") is not True:
            raise PluginExecutionError("Office adapter was not signed for this plugin", code="BROKER_OPERATION_DENIED")
        if operation in {"network.request", "http.request"} and grant.runtime_permissions.get("network") is not True:
            raise PluginExecutionError("network adapter was not signed for this plugin", code="BROKER_OPERATION_DENIED")
        if operation.startswith("file."):
            file_roles = grant.runtime_permissions.get("file_roles")
            if (
                not isinstance(file_roles, list)
                or operation not in file_roles
                and role not in file_roles
            ):
                raise PluginExecutionError(
                    "file adapter was not signed for this plugin",
                    code="BROKER_OPERATION_DENIED",
                )
        account_roles = {str(item.get("role") or "") for item in grant.account_roles}
        resource_roles = {str(item.get("role") or "") for item in grant.resource_roles}
        if SYSTEM_CAPABILITY_ROLE in account_roles | resource_roles:
            raise PluginExecutionError(
                "the internal broker role cannot be externally declared",
                code="BROKER_CONTRACT_INVALID",
            )
        if role in account_roles and role in resource_roles:
            raise PluginExecutionError("broker role declaration is ambiguous", code="BROKER_CONTRACT_INVALID")
        if role == SYSTEM_CAPABILITY_ROLE:
            if operation not in _SERVICE_V2_OPERATIONS or allowed_roles != [role]:
                raise PluginExecutionError(
                    "the internal broker role is invalid for this operation",
                    code="BROKER_CONTRACT_INVALID",
                )
            binding = None
        elif role in account_roles:
            if role not in grant.account_bindings:
                raise PluginExecutionError("account role is unbound", code="BROKER_ROLE_UNBOUND")
            binding = grant.account_bindings[role]
        elif role in resource_roles:
            if role not in grant.resource_bindings:
                raise PluginExecutionError("resource role is unbound", code="BROKER_ROLE_UNBOUND")
            binding = grant.resource_bindings[role]
        else:
            raise PluginExecutionError("broker role is undeclared", code="BROKER_ROLE_UNBOUND")

        # Consuming a capability reserves its request id and call quota.  It is
        # deliberately *not* the started-write boundary: production adapters
        # still have to prove their handler/session/resource/exact-binding
        # checks before they may call ``mark_write_started``.
        with self._lock:
            current = self._grants.get(digest)
            if current is not state or datetime.now(timezone.utc) >= grant.expires_at:
                self._grants.pop(digest, None)
                raise PluginExecutionError("core broker capability is invalid or expired", code="BROKER_CAPABILITY_INVALID")
            if normalized_request_id in current.request_ids:
                raise PluginExecutionError(
                    "core broker request replayed",
                    code="BROKER_REQUEST_REPLAYED",
                )
            if current.remaining_calls <= 0:
                raise PluginExecutionError(
                    "core broker call limit was exhausted",
                    code="BROKER_CALL_LIMIT",
                )
            if frozenset(contract) in {
                frozenset(v2_fields),
                frozenset(v2_limited_fields),
            }:
                operation_identity = (operation, action)
                operation_calls = current.operation_call_counts.get(
                    operation_identity,
                    0,
                )
                if operation_calls >= per_action_limit:
                    raise PluginExecutionError(
                        "Host capability per-action call limit was exhausted",
                        code="BROKER_CALL_LIMIT",
                    )
                current.operation_call_counts[operation_identity] = (
                    operation_calls + 1
                )
            current.request_ids.add(normalized_request_id)
            current.remaining_calls -= 1
            current.consumed_calls += 1
            if broker_effect == "write":
                current.pending_write_calls[normalized_request_id] = (
                    operation,
                    action,
                    role,
                    binding,
                    dict(arguments or {}),
                )
                if dynamic_effect:
                    current.dynamic_effect_calls.add(normalized_request_id)
        return grant, binding

    def mark_write_started_hook(
        self,
        capability: str,
        *,
        request_id: str,
    ) -> Callable[[], None] | None:
        """Return the one-shot durable started-write marker for a consumed call.

        The callback is intentionally handed only to the production adapter.
        Calling it is the sole point that creates a receipt and increments the
        observable started count.
        """

        digest = hashlib.sha256(str(capability).encode("ascii", errors="ignore")).hexdigest()
        try:
            normalized_request_id = str(uuid.UUID(str(request_id)))
        except (ValueError, TypeError, AttributeError) as exc:
            raise PluginExecutionError("core broker request_id is invalid", code="BROKER_REQUEST_INVALID") from exc
        with self._lock:
            state = self._grants.get(digest)
            if state is None:
                raise PluginExecutionError("core broker capability is invalid or expired", code="BROKER_CAPABILITY_INVALID")
            pending = state.pending_write_calls.get(normalized_request_id)
        if pending is None:
            return None

        phase = "ready"
        with self._lock:
            dynamic_effect = normalized_request_id in state.dynamic_effect_calls

        def mark_write_started() -> None:
            nonlocal phase
            with self._lock:
                if phase != "ready":
                    raise PluginExecutionError("write start marker was called more than once", code="WRITE_ATTEMPT_START_REPLAYED")
                current = self._grants.get(digest)
                if current is not state or normalized_request_id not in current.pending_write_calls:
                    raise PluginExecutionError("write start marker is no longer valid", code="WRITE_ATTEMPT_START_INVALID")
                if digest in self._closing:
                    raise PluginExecutionError("invocation is stopping", code="BROKER_CAPABILITY_INVALID")
                context = current.grant.write_attempt_context
                required = {
                    "automation_id", "plugin_id", "generation", "lease_id", "invocation_id",
                }
                if set(context) != required or self._write_attempt_recorder is None:
                    raise PluginExecutionError("durable write attempt evidence is unavailable", code="WRITE_ATTEMPT_RECEIPT_UNAVAILABLE")
                operation, action, role, binding, arguments = current.pending_write_calls[normalized_request_id]
                recorder = self._write_attempt_recorder
                receipt_context = dict(context)
                phase = "persisting"

            # Target hashing and durable storage may be expensive. The issuer
            # lock only reserves this one-shot transition; no other capability
            # observation or Broker call waits for persistence.
            try:
                target_ref, target_ref_sha256 = _extract_write_target_ref(
                    automation_id=str(receipt_context["automation_id"]),
                    operation=operation,
                    action=action,
                    role=role,
                    binding=binding,
                    request_id=normalized_request_id,
                    arguments=arguments,
                )
                receipt = {
                    **{key: value for key, value in receipt_context.items() if key != "plugin_id"},
                    "request_id": normalized_request_id,
                    "operation": operation,
                    "action": action,
                    "argument_sha256": str(target_ref["content_sha256"]),
                    "target_ref_sha256": target_ref_sha256,
                    "target_ref_json": target_ref,
                }
                from agent.orchestration.execution_resources import HOST_OPERATION_RESOURCE_KEYS
                held_scope = HOST_OPERATION_RESOURCE_KEYS.get()
                scope = current.grant.execution_action_scopes.get((operation, action, role))
                if scope and not set(scope).issubset(current.grant.execution_resource_keys):
                    raise PluginExecutionError(
                        "write action scope is not held by this execution",
                        code="BROKER_WRITE_CONTEXT_REQUIRED",
                    )
                scope = held_scope if held_scope is not None else (scope or current.grant.execution_resource_keys)
                if scope:
                    receipt['execution_resource_keys_json'] = [list(key) for key in scope]
                recorder(receipt)
            except Exception:
                with self._lock:
                    phase = "failed"
                raise

            # Persistence must succeed before this callback returns to the
            # adapter and permits its first external mutation.
            with self._lock:
                current = self._grants.get(digest)
                if current is not state or normalized_request_id not in current.pending_write_calls:
                    phase = "failed"
                    raise PluginExecutionError(
                        "write start marker is no longer valid",
                        code="WRITE_ATTEMPT_START_INVALID",
                    )
                current.pending_write_calls.pop(normalized_request_id, None)
                current.dynamic_effect_calls.discard(normalized_request_id)
                current.started_mutating_calls += 1
                phase = "started"

        def started() -> bool:
            with self._lock:
                return phase == "started"

        setattr(mark_write_started, "started", started)
        setattr(mark_write_started, "dynamic_effect", dynamic_effect)

        return mark_write_started


@dataclass(frozen=True)
class _PreparedBrokerInvocation:
    capability: str
    request_id: str
    grant: BrokerGrant
    binding: object
    operation: str
    action: str
    role: str
    arguments: dict[str, Any]
    mark_write_started: Callable[[], None] | None
    dynamic_effect: bool


def _copy_broker_arguments(arguments: Mapping[str, Any]) -> dict[str, Any]:
    return dict(arguments)


def _prepare_broker_invocation(
    issuer: LocalBrokerCapabilityIssuer,
    request: Mapping[str, Any],
) -> _PreparedBrokerInvocation:
    """Reserve the grant and prepare immutable call inputs off the event loop."""

    capability = str(request.get("capability") or "")
    request_id = str(request.get("request_id") or "")
    operation = str(request.get("operation") or "")
    action = str(request.get("action") or "")
    role = str(request.get("role") or "")
    arguments = _copy_broker_arguments(request["arguments"])
    grant, binding = issuer.consume(
        capability,
        request_id=request_id,
        operation=operation,
        action=action,
        role=role,
        arguments=arguments,
    )
    mark_write_started = issuer.mark_write_started_hook(
        capability,
        request_id=request_id,
    )
    return _PreparedBrokerInvocation(
        capability=capability,
        request_id=request_id,
        grant=grant,
        binding=binding,
        operation=operation,
        action=action,
        role=role,
        arguments=arguments,
        mark_write_started=mark_write_started,
        dynamic_effect=bool(
            mark_write_started is not None
            and getattr(mark_write_started, "dynamic_effect", False)
        ),
    )


def _assert_redacted(value: Any) -> None:
    if isinstance(value, Mapping):
        for key, nested in value.items():
            normalized = str(key).lower().replace("-", "_")
            if (
                any(marker in normalized for marker in _SENSITIVE_KEYS)
                or _is_account_identifier_key(key)
            ):
                raise PluginExecutionError("core broker adapter returned sensitive data")
            _assert_redacted(nested)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _assert_redacted(item)


def _decompress_broker_request(compressed: bytes) -> bytes:
    decompressor = zlib.decompressobj()
    try:
        payload = decompressor.decompress(
            compressed,
            _MAX_BROKER_REQUEST_BYTES + 1,
        )
    except zlib.error as exc:
        raise PluginExecutionError(
            "core broker request compression is invalid",
            code="BROKER_REQUEST_INVALID",
        ) from exc
    if (
        len(payload) > _MAX_BROKER_REQUEST_BYTES
        or decompressor.unconsumed_tail
        or not decompressor.eof
        or decompressor.unused_data
    ):
        raise PluginExecutionError(
            "core broker request is too large or invalid",
            code="BROKER_REQUEST_TOO_LARGE",
        )
    return payload


def _decode_broker_request(payload: bytes) -> dict[str, Any]:
    request = json.loads(payload.decode("utf-8"))
    if not isinstance(request, dict) or set(request) != {
        "schema_version",
        "request_id",
        "capability",
        "operation",
        "action",
        "role",
        "arguments",
    }:
        raise PluginExecutionError("core broker request schema is invalid")
    if request.get("schema_version") != 1 or not isinstance(request.get("arguments"), dict):
        raise PluginExecutionError("core broker request fields are invalid")
    uuid.UUID(str(request.get("request_id") or ""))
    return request


def _serialize_broker_response(response: Mapping[str, Any]) -> bytes:
    data = canonical_json_bytes(response)
    if len(data) > 10 * 1024 * 1024:
        return canonical_json_bytes({"ok": False, "error_code": "BROKER_RESPONSE_TOO_LARGE"})
    return data


def _host_call_evidence_ref(
    *,
    request_id: str,
    operation: str,
    action: str,
    result: Mapping[str, Any],
) -> str:
    digest = hashlib.sha256(
        canonical_json_bytes(
            {
                "request_id": request_id,
                "operation": operation,
                "action": action,
                "result": dict(result),
            }
        )
    ).hexdigest()
    return f"host-call:{request_id}:{digest}"


class LocalCoreAutomationBroker:
    """Length-bounded JSON-over-Unix-socket broker; one request per token."""

    def __init__(
        self,
        *,
        issuer: LocalBrokerCapabilityIssuer,
        adapter: CoreAutomationBrokerAdapterPort,
    ) -> None:
        self._issuer = issuer
        self._adapter = adapter
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        path = self._issuer.broker_socket_path
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._reclaim_dead_sibling_sockets(path)
        if path.exists():
            if path.is_symlink() or not path.is_socket():
                raise PluginExecutionError("refusing to replace an unsafe broker endpoint")
            path.unlink()
        self._server = await asyncio.start_unix_server(
            self._handle,
            path=str(path),
            limit=_MAX_BROKER_FRAME_HEADER_BYTES,
        )
        path.chmod(0o600)

    @staticmethod
    def _reclaim_dead_sibling_sockets(current: Path) -> None:
        """Remove only dead-agent sibling Unix sockets; preserve all other entries."""

        pattern = re.compile(r"agent-([1-9][0-9]*)\.sock\Z")
        try:
            entries = tuple(current.parent.iterdir())
        except OSError:
            return
        for entry in entries:
            if entry == current:
                continue
            matched = pattern.fullmatch(entry.name)
            if matched is None:
                continue
            try:
                if entry.is_symlink() or not entry.is_socket():
                    continue
                pid = int(matched.group(1))
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    entry.unlink()
                except PermissionError:
                    continue
                except OSError as exc:
                    if exc.errno != errno.ESRCH:
                        continue
                    entry.unlink()
            except OSError:
                continue

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        path = self._issuer.broker_socket_path
        if path.exists() and path.is_socket() and not path.is_symlink():
            path.unlink()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        response: dict[str, Any]
        prepared = None
        try:
            payload = await self._read_request_payload(reader)
            request = await asyncio.to_thread(_decode_broker_request, payload)
            if request["operation"] == "tools/call":
                request = self._resolve_tool_request(request)
            prepared = await asyncio.to_thread(
                _prepare_broker_invocation,
                self._issuer,
                request,
            )
            self._issuer.register_host_call(prepared.capability, asyncio.current_task())
            guard = getattr(self._issuer, "host_operation_guard", None)
            if guard is not None and prepared.grant.write_attempt_context.get("invocation_id") and prepared.dynamic_effect:
                # service.invoke's signed ceiling is not its actual effect.
                # The proxy resolves that effect before entering this guard.
                result = await self._invoke_adapter(prepared, write_operation_guard=lambda **resolved: guard(prepared, **resolved))
            elif guard is not None and prepared.grant.write_attempt_context.get("invocation_id"):
                async with guard(prepared):
                    result = await self._invoke_adapter(prepared)
            else:
                result = await self._invoke_adapter(prepared)
            public_result = dict(result)
            if (
                prepared.mark_write_started is not None
                and not prepared.dynamic_effect
                and not prepared.mark_write_started.started()
            ):
                # A write adapter that returns without crossing the marker
                # has not established a durable boundary and must never be
                # treated as a successful invocation.
                raise PluginExecutionError(
                    "core broker write adapter did not mark its started boundary",
                    code="WRITE_ATTEMPT_START_NOT_RECORDED",
                )
            host_evidence_ref: str | None = None
            if prepared.operation in _SERVICE_V2_OPERATIONS:
                # Registry output schemas describe only ``data``.  A distinct
                # Host-owned call reference therefore lives in the Broker
                # envelope and private observation, never in that output.
                # This also prevents service.invoke from promoting a nested
                # Provider reference into the consumer's Host namespace.
                host_evidence_ref = _host_call_evidence_ref(
                    request_id=prepared.request_id,
                    operation=prepared.operation,
                    action=prepared.action,
                    result=public_result,
                )
            await asyncio.to_thread(_assert_redacted, public_result)
            await asyncio.to_thread(
                self._issuer.record_broker_call_result,
                prepared.capability,
                request_id=prepared.request_id,
                operation=prepared.operation,
                action=prepared.action,
                role=prepared.role,
                arguments=prepared.arguments,
                result=public_result,
                evidence_ref=host_evidence_ref,
                service_target=result.service_target if isinstance(result, ServiceInvocationResult) else None,
                write_started=bool(
                    prepared.mark_write_started is not None
                    and prepared.mark_write_started.started()
                ),
            )
            response = {"ok": True, "data": public_result}
            if host_evidence_ref is not None:
                response["host_evidence_ref"] = host_evidence_ref
        except Exception as exc:
            # Only signed operation names and closed error codes are logged;
            # never include request arguments, result data or exception text.
            code = str(getattr(exc, "code", type(exc).__name__.upper()))[:64]
            logging.getLogger(__name__).error(
                "broker_call_failed operation=%s action=%s exception_type=%s code=%s",
                prepared.operation if prepared is not None else "unprepared",
                prepared.action if prepared is not None else "unprepared",
                type(exc).__name__, code if re.fullmatch(r"[A-Z0-9_]+", code) else "UNCLASSIFIED",
            )
            response = {
                "ok": False,
                "error_code": getattr(exc, "code", type(exc).__name__.upper())[:64],
                "error": redact_text(exc)[:300],
            }
        data = await asyncio.to_thread(_serialize_broker_response, response)
        try:
            writer.write(data)
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    def _resolve_tool_request(self, request):
        """Native tool name -> the same signed declaration used by historical ZIPs.

        Only code-owned Connector targets exist here. Service membership, role,
        action limits, per-call receipt, write guard and readback are still
        enforced by the issuer/adapter, exactly once.
        """
        target_for = getattr(self._adapter, "mcp_target", None)
        name = request["action"]
        target = target_for(name) if (isinstance(name, str) and callable(target_for)
                                      and request["role"] == SYSTEM_CAPABILITY_ROLE) else None
        if target is None:
            raise PluginExecutionError("Host MCP tool is unavailable", code="BROKER_OPERATION_DENIED")
        service, operation = target
        return {
            **request, "operation": "service.invoke", "action": operation,
            "arguments": {"service": service, "operation": operation, "arguments": request["arguments"]},
        }

    async def _invoke_adapter(self, prepared, *, write_operation_guard=None):
        # Project exactly one signed action after consuming the single-use call
        # id. A package can neither name a different tool nor supply a binding.
        tools = ToolSet()
        name = qualified_tool_name("host." + prepared.operation, prepared.action)
        if prepared.dynamic_effect:
            schema = {
                "type": "object",
                "properties": {
                    "service": {"type": "string", "minLength": 1},
                    "operation": {"const": prepared.action},
                    "arguments": {"type": "object"},
                    "preflight_services": {"type": "array", "items": {"type": "string"},
                                           "maxItems": 8, "uniqueItems": True},
                },
                "additionalProperties": False,
                "required": ["service", "operation", "arguments"],
            }
            output_schema = None  # resolved by the selected Provider or Connector
        else:
            descriptor = default_host_capability_registry().resolve(
                api_version=HOST_CAPABILITY_API_VERSION,
                capability=prepared.operation, action=prepared.action,
            ).to_mapping()
            schema, output_schema = descriptor["input_schema"], descriptor["output_schema"]

        async def execute(context, arguments):
            extra = {"write_operation_guard": write_operation_guard} if write_operation_guard is not None else {}
            return await self._adapter.invoke(
                grant=context.grant, operation=context.operation,
                action=context.action, role=context.role, binding=context.binding,
                arguments=arguments, mark_write_started=context.mark_write_started,
                **extra,
            )

        tools.register(
            name, execute, description="V2 已授权的单次主机调用，执行前核对角色、绑定与写入边界。",
            schema=schema, output_schema=output_schema, read_only=prepared.mark_write_started is None,
        )
        try:
            return await tools.acall(call_request(name, prepared.arguments), context=prepared)
        except ToolRejected:
            code = ("SERVICE_OPERATION_MISMATCH" if prepared.dynamic_effect
                    and prepared.arguments.get("operation") != prepared.action else "CAPABILITY_ARGUMENT_INVALID")
            raise PluginExecutionError("Host MCP tool request rejected", code=code) from None

    @staticmethod
    async def _read_request_payload(reader: asyncio.StreamReader) -> bytes:
        """Read one bounded, compressed length-prefixed request frame.

        The frame keeps a legitimate snapshot out of ``StreamReader.readline``;
        the decoded request remains strictly bounded.
        """

        try:
            first_line = await reader.readline()
        except (asyncio.LimitOverrunError, ValueError) as exc:
            raise PluginExecutionError(
                "core broker request is too large",
                code="BROKER_REQUEST_TOO_LARGE",
            ) from exc
        if not first_line or not first_line.endswith(b"\n"):
            raise PluginExecutionError(
                "core broker request is incomplete",
                code="BROKER_REQUEST_INVALID",
            )
        if not first_line.startswith(_BROKER_FRAME_PREFIX):
            raise PluginExecutionError(
                "core broker request is not a framed request",
                code="BROKER_REQUEST_INVALID",
            )

        raw_length = first_line[len(_BROKER_FRAME_PREFIX) : -1]
        if not raw_length.isdigit() or len(raw_length) > 9:
            raise PluginExecutionError(
                "core broker frame length is invalid",
                code="BROKER_REQUEST_INVALID",
            )
        compressed_length = int(raw_length)
        if not 1 <= compressed_length <= _MAX_BROKER_COMPRESSED_REQUEST_BYTES:
            raise PluginExecutionError(
                "core broker request is too large",
                code="BROKER_REQUEST_TOO_LARGE",
            )
        try:
            compressed = await reader.readexactly(compressed_length)
        except asyncio.IncompleteReadError as exc:
            raise PluginExecutionError(
                "core broker request is incomplete",
                code="BROKER_REQUEST_INVALID",
            ) from exc
        return await asyncio.to_thread(_decompress_broker_request, compressed)
