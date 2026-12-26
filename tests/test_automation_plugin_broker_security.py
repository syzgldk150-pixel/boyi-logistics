from __future__ import annotations

import asyncio
import json
import threading
import uuid
import zlib
from pathlib import Path
from typing import Mapping

import pytest

from agent.automation_plugins import broker as broker_module
from agent.automation_plugins.broker import (
    LocalBrokerCapabilityIssuer,
    LocalCoreAutomationBroker,
    _assert_redacted,
)
from agent.automation_plugins.errors import PluginExecutionError
from agent.automation_plugins.execution import PluginExecutionRouter
from agent.automation_plugins.host_capability_registry import (
    CapabilityEffect,
    HOST_CAPABILITY_API_VERSION,
    default_host_capability_registry,
    governance_for_effect,
)
from agent.automation_plugins.sdk import PLUGIN_SDK_SOURCE
from agent.tool_registry import validate_schema_instance
from service_v2_plugins._shared.boyi_plugin_sdk import (
    broker_call as service_v2_broker_call,
)


def _host_contract(operation: str, action: str, role: str, effect: CapabilityEffect) -> dict[str, object]:
    """A signed static Host capability grant in the current V2 contract shape."""
    governance = governance_for_effect(effect)
    return {
        "operation": operation,
        "action": action,
        "roles": [role],
        "effect": governance.effect.value,
        "broker_effect": governance.broker_effect,
        "governance": governance.to_mapping(),
        "dynamic_effect": False,
    }


async def _framed_call(socket_path: Path, request: Mapping[str, object]) -> dict[str, object]:
    """Send one request the way the plugin SDK does: a compressed length-prefixed frame."""
    compressed = zlib.compress(json.dumps(request, separators=(",", ":")).encode("utf-8"))
    reader, writer = await asyncio.open_unix_connection(str(socket_path))
    writer.write(broker_module._BROKER_FRAME_PREFIX + str(len(compressed)).encode("ascii") + b"\n" + compressed)
    await writer.drain()
    response = json.loads((await reader.read()).decode("utf-8"))
    writer.close()
    await writer.wait_closed()
    return response


@pytest.mark.parametrize(
    "field",
    (
        "account_id",
        "account_ids",
        "source_account_id",
        "source-account-ids",
        "nested_customer_account_id",
    ),
)
def test_broker_rejects_account_identifiers_from_malicious_handlers(field: str) -> None:
    with pytest.raises(PluginExecutionError, match="sensitive data"):
        _assert_redacted({"result": ({field: "must-not-cross-broker"},)})


def test_broker_allows_opaque_business_evidence_references() -> None:
    _assert_redacted(
        {
            "source_ref": "opaque:source:1",
            "evidence_ref": "opaque:evidence:1",
            "business_accounting_state": "verified",
        }
    )


def test_service_invoke_receives_a_distinct_outer_host_evidence_ref(
    tmp_path: Path,
) -> None:
    provider_ref = "provider:evidence:read"

    class ProviderAdapter:
        async def invoke(self, **_kwargs):
            return {
                "status": "SUCCESS",
                "data": {"rows": []},
                "meta": {"evidence_refs": [provider_ref]},
                "warnings": [],
                "error": None,
            }

    async def invoke():
        socket_path = tmp_path / "service-broker.sock"
        issuer = LocalBrokerCapabilityIssuer(socket_path)
        broker = LocalCoreAutomationBroker(issuer=issuer, adapter=ProviderAdapter())
        governance = governance_for_effect(CapabilityEffect.EXTERNAL_WRITE)
        await broker.start()
        try:
            capability = issuer.issue(
                automation_id="consumer-project",
                plugin_version="1.0.0",
                tool_name="service.consumer",
                ttl_seconds=60,
                runtime_permissions={
                    "browser": False,
                    "network": False,
                    "office": False,
                    "file_roles": [],
                    "max_broker_calls": 1,
                    "_service_effect_ceiling": "read",
                    "broker_operations": [
                        {
                            "operation": "service.invoke",
                            "action": "get",
                            "roles": ["__system__"],
                            "effect": governance.effect.value,
                            "broker_effect": governance.broker_effect,
                            "governance": governance.to_mapping(),
                            "dynamic_effect": True,
                        }
                    ],
                },
                account_roles=(),
                resource_roles=(),
                account_bindings={},
                resource_bindings={},
            )
            request = {
                "schema_version": 1,
                "request_id": str(uuid.uuid4()),
                "capability": capability,
                "operation": "service.invoke",
                "action": "get",
                "role": "__system__",
                "arguments": {
                    "service": "plugin.provider.reader@1",
                    "operation": "get",
                    "arguments": {},
                },
            }
            response = await _framed_call(socket_path, request)
            return response, issuer.broker_call_observations(capability)
        finally:
            await broker.stop()

    response, observations = asyncio.run(invoke())

    outer_ref = response["host_evidence_ref"]
    assert outer_ref.startswith("host-call:")
    assert outer_ref != provider_ref
    assert "evidence_ref" not in response["data"]
    assert response["data"]["meta"]["evidence_refs"] == [provider_ref]
    assert observations[0]["evidence_ref"] == outer_ref
    assert "evidence_ref" not in observations[0]["result"]


def test_service_invoke_enforces_signed_action_limit_and_keeps_legacy_default(
    tmp_path: Path,
) -> None:
    governance = governance_for_effect(CapabilityEffect.EXTERNAL_WRITE)

    def issue(*, per_action_limit: int | None, max_calls: int) -> tuple[LocalBrokerCapabilityIssuer, str]:
        issuer = LocalBrokerCapabilityIssuer(tmp_path / f"broker-{max_calls}.sock")
        operation = {
            "operation": "service.invoke",
            "action": "query",
            "roles": ["__system__"],
            "effect": governance.effect.value,
            "broker_effect": governance.broker_effect,
            "governance": governance.to_mapping(),
            "dynamic_effect": True,
        }
        if per_action_limit is not None:
            operation["per_action_limit"] = per_action_limit
        capability = issuer.issue(
            automation_id="bounded-consumer",
            plugin_version="1.0.0",
            tool_name="service.bounded_consumer",
            ttl_seconds=60,
            runtime_permissions={
                "browser": False,
                "network": False,
                "office": False,
                "file_roles": [],
                "max_broker_calls": max_calls,
                "broker_operations": [operation],
            },
            account_roles=(),
            resource_roles=(),
            account_bindings={},
            resource_bindings={},
        )
        return issuer, capability

    limited, limited_capability = issue(per_action_limit=3, max_calls=4)
    for _ in range(3):
        limited.consume(
            limited_capability,
            request_id=str(uuid.uuid4()),
            operation="service.invoke",
            action="query",
            role="__system__",
        )
    with pytest.raises(PluginExecutionError) as limited_error:
        limited.consume(
            limited_capability,
            request_id=str(uuid.uuid4()),
            operation="service.invoke",
            action="query",
            role="__system__",
        )
    assert limited_error.value.code == "BROKER_CALL_LIMIT"

    legacy, legacy_capability = issue(per_action_limit=None, max_calls=65)
    for _ in range(64):
        legacy.consume(
            legacy_capability,
            request_id=str(uuid.uuid4()),
            operation="service.invoke",
            action="query",
            role="__system__",
        )
    with pytest.raises(PluginExecutionError) as legacy_error:
        legacy.consume(
            legacy_capability,
            request_id=str(uuid.uuid4()),
            operation="service.invoke",
            action="query",
            role="__system__",
        )
    assert legacy_error.value.code == "BROKER_CALL_LIMIT"


def test_sdk_exposes_host_evidence_as_out_of_band_result_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class StorageAdapter:
        async def invoke(self, **_kwargs):
                return {
                    "found": True,
                    "value": {"status": "ready"},
                    "version": 1,
                }

    async def invoke():
        socket_path = tmp_path / "storage-broker.sock"
        issuer = LocalBrokerCapabilityIssuer(socket_path)
        broker = LocalCoreAutomationBroker(issuer=issuer, adapter=StorageAdapter())
        await broker.start()
        try:
            governance = governance_for_effect(CapabilityEffect.READ)
            capability = issuer.issue(
                automation_id="storage-project",
                plugin_version="1.0.0",
                tool_name="service.storage-reader",
                ttl_seconds=60,
                runtime_permissions={
                    "browser": False,
                    "network": False,
                    "office": False,
                    "file_roles": [],
                    "max_broker_calls": 1,
                    "broker_operations": [
                        {
                            "operation": "storage.kv",
                            "action": "get",
                            "roles": ["__system__"],
                            "effect": governance.effect.value,
                            "broker_effect": governance.broker_effect,
                            "governance": governance.to_mapping(),
                            "dynamic_effect": False,
                        }
                    ],
                },
                account_roles=(),
                resource_roles=(),
                account_bindings={},
                resource_bindings={},
            )
            monkeypatch.setenv(
                "BOYI_PLUGIN_BROKER_ENDPOINT", f"unix://{socket_path}"
            )
            monkeypatch.setenv("BOYI_PLUGIN_EXECUTION_CAPABILITY", capability)
            monkeypatch.setenv("BOYI_PLUGIN_BROKER_CALL_TIMEOUT", "60")
            result = await asyncio.to_thread(
                service_v2_broker_call,
                "storage.kv",
                action="get",
                role="__system__",
                arguments={"key": "state"},
            )
            return result, issuer.broker_call_observations(capability)
        finally:
            await broker.stop()

    result, observations = asyncio.run(invoke())

    assert result == {
        "found": True,
        "value": {"status": "ready"},
        "version": 1,
    }
    assert "evidence_ref" not in result
    assert result.host_evidence_ref.startswith("host-call:")
    assert observations[0]["evidence_ref"] == result.host_evidence_ref
    assert observations[0]["result"] == dict(result)
    descriptor = default_host_capability_registry().resolve(
        api_version=HOST_CAPABILITY_API_VERSION,
        capability="storage.kv",
        action="get",
    )
    validate_schema_instance(
        "storage.kv.get Broker data",
        dict(result),
        descriptor.output_schema,
    )


def test_sdk_compresses_and_broker_accepts_snapshot_larger_than_legacy_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class LargeReadAdapter:
        async def invoke(self, *, arguments, **_kwargs):
            from shared.mcp_execution import active_tools

            assert active_tools() == ("host.http.request.read_json",)
            return {"observed_length": len(arguments["body"]["payload"])}

    async def invoke() -> dict[str, object]:
        socket_path = tmp_path / "broker.sock"
        issuer = LocalBrokerCapabilityIssuer(socket_path)
        broker = LocalCoreAutomationBroker(issuer=issuer, adapter=LargeReadAdapter())
        await broker.start()
        try:
            capability = issuer.issue(
                automation_id="instance-a",
                plugin_version="1.0.0",
                tool_name="automation.instance-a.run",
                ttl_seconds=60,
                runtime_permissions={
                    "browser": False,
                    "network": True,
                    "office": False,
                    "max_broker_calls": 1,
                    "broker_operations": [_host_contract("http.request", "read_json", "source", CapabilityEffect.READ)],
                },
                account_roles=({"role": "source"},),
                resource_roles=(),
                account_bindings={"source": "opaque-binding"},
                resource_bindings={},
            )
            monkeypatch.setenv("BOYI_PLUGIN_BROKER_ENDPOINT", f"unix://{socket_path}")
            monkeypatch.setenv("BOYI_PLUGIN_EXECUTION_CAPABILITY", capability)
            monkeypatch.setenv("BOYI_PLUGIN_BROKER_CALL_TIMEOUT", "60")
            namespace: dict[str, object] = {}
            exec(PLUGIN_SDK_SOURCE, namespace)
            broker_call = namespace["broker_call"]
            return await asyncio.to_thread(
                broker_call,
                "http.request",
                action="read_json",
                role="source",
                arguments={"request": "snapshot", "body": {"payload": "x" * (11 * 1024 * 1024)}},
            )
        finally:
            await broker.stop()

    assert asyncio.run(invoke()) == {"observed_length": 11 * 1024 * 1024}


def test_broker_cpu_heavy_frame_and_response_phases_keep_async_ticker_running(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ReadAdapter:
        async def invoke(self, *, arguments, **_kwargs):
            return {
                "observed_length": len(arguments["body"]["payload"]),
                "nested": [{"status": "verified"}],
            }

    phases = (
        "decompress",
        "decode",
        "arguments",
        "consume",
        "mark_hook",
        "redact",
        "serialize",
    )
    started = {phase: threading.Event() for phase in phases}
    release = {phase: threading.Event() for phase in phases}
    worker_threads: dict[str, int] = {}
    loop_thread: dict[str, int] = {}

    def blocking_wrapper(phase, target):
        def wrapped(*args, **kwargs):
            worker_threads[phase] = threading.get_ident()
            started[phase].set()
            if not release[phase].wait(timeout=2):
                raise AssertionError(f"test did not release Broker {phase} phase")
            return target(*args, **kwargs)

        return wrapped

    monkeypatch.setattr(
        broker_module,
        "_decompress_broker_request",
        blocking_wrapper("decompress", broker_module._decompress_broker_request),
    )
    monkeypatch.setattr(
        broker_module,
        "_decode_broker_request",
        blocking_wrapper("decode", broker_module._decode_broker_request),
    )
    monkeypatch.setattr(
        broker_module,
        "_copy_broker_arguments",
        blocking_wrapper("arguments", broker_module._copy_broker_arguments),
    )
    monkeypatch.setattr(
        LocalBrokerCapabilityIssuer,
        "consume",
        blocking_wrapper("consume", LocalBrokerCapabilityIssuer.consume),
    )
    monkeypatch.setattr(
        LocalBrokerCapabilityIssuer,
        "mark_write_started_hook",
        blocking_wrapper(
            "mark_hook",
            LocalBrokerCapabilityIssuer.mark_write_started_hook,
        ),
    )
    monkeypatch.setattr(
        broker_module,
        "_assert_redacted",
        blocking_wrapper("redact", broker_module._assert_redacted),
    )
    monkeypatch.setattr(
        broker_module,
        "_serialize_broker_response",
        blocking_wrapper("serialize", broker_module._serialize_broker_response),
    )

    async def wait_for_phase(phase: str) -> None:
        deadline = asyncio.get_running_loop().time() + 1
        while not started[phase].is_set():
            if asyncio.get_running_loop().time() >= deadline:
                raise AssertionError(f"Broker {phase} phase did not start")
            await asyncio.sleep(0.001)

        ticked = False

        async def ticker() -> None:
            nonlocal ticked
            await asyncio.sleep(0)
            ticked = True

        await ticker()
        assert ticked
        release[phase].set()

    async def invoke() -> dict[str, object]:
        loop_thread["id"] = threading.get_ident()
        socket_path = tmp_path / "broker-offloop.sock"
        issuer = LocalBrokerCapabilityIssuer(socket_path)
        broker = LocalCoreAutomationBroker(issuer=issuer, adapter=ReadAdapter())
        await broker.start()
        try:
            capability = issuer.issue(
                automation_id="instance-a",
                plugin_version="1.0.0",
                tool_name="automation.instance-a.run",
                ttl_seconds=60,
                runtime_permissions={
                    "browser": False,
                    "network": True,
                    "office": False,
                    "max_broker_calls": 1,
                    "broker_operations": [_host_contract("http.request", "read_json", "source", CapabilityEffect.READ)],
                },
                account_roles=({"role": "source"},),
                resource_roles=(),
                account_bindings={"source": "opaque-binding"},
                resource_bindings={},
            )
            request = {
                "schema_version": 1,
                "request_id": str(uuid.uuid4()),
                "capability": capability,
                "operation": "http.request",
                "action": "read_json",
                "role": "source",
                "arguments": {"request": "snapshot", "body": {"payload": "x" * 250_000}},
            }
            payload = json.dumps(request, separators=(",", ":")).encode("utf-8")
            compressed = zlib.compress(payload)

            async def client() -> dict[str, object]:
                reader, writer = await asyncio.open_unix_connection(str(socket_path))
                writer.write(
                    broker_module._BROKER_FRAME_PREFIX
                    + str(len(compressed)).encode("ascii")
                    + b"\n"
                    + compressed
                )
                await writer.drain()
                response = json.loads((await reader.readline()).decode("utf-8"))
                writer.close()
                await writer.wait_closed()
                return response

            task = asyncio.create_task(client())
            for phase in phases:
                await wait_for_phase(phase)
            return await task
        finally:
            await broker.stop()

    response = asyncio.run(invoke())

    assert str(response.pop("host_evidence_ref")).startswith("host-call:")
    assert response == {
        "ok": True,
        "data": {
            "nested": [{"status": "verified"}],
            "observed_length": 250_000,
        },
    }
    assert set(worker_threads) == set(phases)
    assert all(thread_id != loop_thread["id"] for thread_id in worker_threads.values())


def test_sdk_broker_timeout_is_core_owned_and_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    environment = PluginExecutionRouter._minimal_environment(
        capability="opaque-capability",
        automation_id="instance-a",
        plugin_id="action-a",
        plugin_version="1.0.0",
        broker_endpoint="unix:///run/boyi/plugin.sock",
        broker_call_timeout_seconds=95,
    )
    assert environment["BOYI_PLUGIN_BROKER_CALL_TIMEOUT"] == "95"

    namespace: dict[str, object] = {}
    exec(PLUGIN_SDK_SOURCE, namespace)
    monkeypatch.setenv("BOYI_PLUGIN_BROKER_CALL_TIMEOUT", "95")
    assert namespace["_broker_timeout"]() == 95
    monkeypatch.setenv("BOYI_PLUGIN_BROKER_CALL_TIMEOUT", "0")
    with pytest.raises(RuntimeError, match="BROKER_TIMEOUT_INVALID"):
        namespace["_broker_timeout"]()
    monkeypatch.setenv("BOYI_PLUGIN_BROKER_CALL_TIMEOUT", "infinite")
    with pytest.raises(RuntimeError, match="BROKER_TIMEOUT_UNAVAILABLE"):
        namespace["_broker_timeout"]()


def test_read_broker_failure_never_counts_as_a_started_write(tmp_path: Path) -> None:
    issuer = LocalBrokerCapabilityIssuer(tmp_path / "broker.sock")
    capability = issuer.issue(
        automation_id="instance-a",
        plugin_version="1.0.0",
        tool_name="automation.instance-a.run",
        ttl_seconds=60,
        runtime_permissions={
            "browser": False,
            "network": True,
            "office": False,
            "max_broker_calls": 1,
            "broker_operations": [_host_contract("http.request", "read_json", "source", CapabilityEffect.READ)],
        },
        account_roles=({"role": "source"},),
        resource_roles=(),
        account_bindings={"source": "opaque-binding"},
        resource_bindings={},
    )
    issuer.consume(
        capability,
        request_id=str(uuid.uuid4()),
        operation="http.request",
        action="read_json",
        role="source",
    )
    assert issuer.started_mutating_call_count(capability) == 0


def test_write_receipt_persistence_does_not_hold_the_issuer_lock(tmp_path: Path) -> None:
    recorder_entered = threading.Event()
    release_recorder = threading.Event()
    observer_finished = threading.Event()
    receipts: list[Mapping[str, object]] = []
    marker_errors: list[Exception] = []

    def recorder(receipt: Mapping[str, object]) -> None:
        recorder_entered.set()
        release_recorder.wait(timeout=2)
        receipts.append(receipt)

    issuer = LocalBrokerCapabilityIssuer(
        tmp_path / "broker.sock",
        write_attempt_recorder=recorder,
    )
    capability = issuer.issue(
        automation_id="arrive_list",
        plugin_version="1.0.0",
        tool_name="automation.arrive_list.run",
        ttl_seconds=60,
        runtime_permissions={
            "browser": False,
            "network": True,
            "office": False,
            "max_broker_calls": 1,
            "broker_operations": [_host_contract("http.request", "write_json", "target", CapabilityEffect.EXTERNAL_WRITE)],
        },
        account_roles=({"role": "target"},),
        resource_roles=(),
        account_bindings={"target": "opaque-binding"},
        resource_bindings={},
        write_attempt_context={
            "automation_id": "arrive_list",
            "plugin_id": "sync_arrive_list",
            "generation": 1,
            "lease_id": str(uuid.uuid4()),
            "invocation_id": str(uuid.uuid4()),
        },
    )
    request_id = str(uuid.uuid4())
    issuer.consume(
        capability,
        request_id=request_id,
        operation="http.request",
        action="write_json",
        role="target",
        arguments={"records": [], "target_date": "2026-08-28"},
    )
    marker = issuer.mark_write_started_hook(capability, request_id=request_id)
    assert marker is not None

    def mark() -> None:
        try:
            marker()
        except Exception as exc:  # pragma: no cover - asserted below
            marker_errors.append(exc)

    marker_thread = threading.Thread(target=mark)
    marker_thread.start()
    assert recorder_entered.wait(timeout=1)

    observed: list[int] = []

    def observe() -> None:
        observed.append(issuer.started_mutating_call_count(capability))
        observer_finished.set()

    observer_thread = threading.Thread(target=observe)
    observer_thread.start()
    issuer_was_responsive = observer_finished.wait(timeout=0.2)
    release_recorder.set()
    marker_thread.join(timeout=1)
    observer_thread.join(timeout=1)

    assert issuer_was_responsive is True
    assert observed == [0]
    assert marker_errors == []
    assert len(receipts) == 1
    assert marker.started() is True
    assert issuer.started_mutating_call_count(capability) == 1

