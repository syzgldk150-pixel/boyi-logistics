"""Process-owned calls with bounded resource waits; stored rows are never jobs."""
from __future__ import annotations

import asyncio
import copy
import inspect
import threading
import uuid
from concurrent.futures import Future
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping

from agent.automation_plugins.problem_progress import PICKUP_PROGRESS, SelfPickupProgress
from agent.orchestration.execution_resources import canonical_resource_write_locks, connector_write_locks, execution_keys_conflict, EXECUTION_ACTION_SCOPES, HOST_OPERATION_RESOURCE_KEYS
from agent.orchestration.models import OperationType, OrchestrationError
from shared import read_performance as metrics
from shared.worker_capacity import available_mib, parallel_limit
from shared.automation_project_authorization import canonical_sha256
from shared.execution_resource_journal import EXECUTION_RESOURCE_KEYS
from shared.plugin_invocation_repository import (
    PUBLIC_INVOCATION_FIELDS, TERMINAL_INVOCATION_STATUSES, invocation_write_receipts,
)
from shared.redaction import redact_text
from shared.async_work import drain_future, drain_thread as _preflight_thread


_BULK_SYNCS = frozenset({
    "sync_daily_should_sign_v2", "sync_site_send_list_v2", "sync_arrive_list_v2",
    "sync_delivery_status_v2", "sync_daily_send_orders_v2", "sync_self_pickup_should_sign_v2",
})


@dataclass(frozen=True)
class InvocationVerificationRequest:
    """Verifier's business contract; deliberately has no Run or Step ID."""
    tool_name: str
    arguments: Mapping[str, Any]
    operation_type: OperationType
    account_id: str | None = None


def public_invocation(row: Mapping[str, Any]) -> dict[str, Any]:
    result = {key: row.get(key) for key in PUBLIC_INVOCATION_FIELDS}
    for key in ("started_at", "finished_at"):
        if isinstance(result[key], datetime):
            value = result[key]
            result[key] = value.replace(tzinfo=timezone.utc).isoformat() if value.tzinfo is None else value.isoformat()
    result["success"] = row.get("status") == "COMPLETED"
    result["result"] = row.get("result_json")
    result["output"] = (row.get("result_json") or {}).get("data")
    result["error"] = ({"code": row.get("error_code"), "message": row.get("error_summary")} if row.get("error_code") else None)
    result["running"] = row.get("status") in {"STARTING", "RUNNING", "CANCELLING"}
    result["invocation_phase"] = (
        "formal" if row.get("preview_invocation_id") else
        "preview" if (row.get("arguments_json") or {}).get("dry_run") is True else "run"
    )
    result["status_url"] = f"/internal/v1/automation-invocations/{row['invocation_id']}"
    return result


class DirectPluginInvocationService:
    def __init__(self, repository: Any, executor: Any, verifier: Any, *, max_concurrency: int = 16, resource_wait_seconds: float = 30.0, release_hold_provider=None, saved_resource_provider=None, account_validator=None, prepare_arguments=None, publish_result=None) -> None:
        self.repository = repository
        self.executor = executor
        self.executor.direct_invocations = self
        self.verifier = verifier
        self.owner_id = str(uuid.uuid4())
        self.max_concurrency = max(1, int(max_concurrency))
        self.resource_wait_seconds = float(resource_wait_seconds)
        self.max_waiting = self.max_concurrency
        self._hold = release_hold_provider or (lambda: True)
        self._resources = saved_resource_provider
        self._account_validator = account_validator
        self._prepare_arguments = prepare_arguments
        self._publish_result = publish_result
        self._lock = threading.RLock()
        self._admission_lock = threading.Lock()
        self._active: dict[str, dict] = {}
        self._pending: dict[str, dict] = {}
        self._active_reads: dict[str, dict] = {}
        self._held_operations: dict[str, tuple] = {}
        self._operation_changed = asyncio.Event()
        issuer = getattr(executor, "_issuer", None)
        if issuer is not None:
            issuer.host_operation_guard = self.host_operation
        self._changing_accounts: set[str] = set()
        self._closed = False
        self._release_frozen = False
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None

    def release_counts(self) -> dict[str, int]:
        with self._lock:
            counts = {
                "direct_admission": int(self._admission_lock.locked()),
                "direct_pending": len(self._pending),
                "direct_active": len(self._active),
                "direct_reads": len(self._active_reads),
                "direct_external": len(self._held_operations),
                "credential_changes": len(self._changing_accounts),
            }
            return {key: value for key, value in counts.items() if value}

    def set_release_frozen(self, frozen: bool) -> None:
        # An already admitted operation may still need providers, reads or a
        # final receipt. Never interrupt that work to expedite a handover.
        with self._lock:
            if frozen and self.release_counts():
                raise RuntimeError("Direct work is still in progress")
            self._release_frozen = frozen

    async def startup(self) -> None:
        self._loop = asyncio.get_running_loop()
        await _preflight_thread(self.repository.close_interrupted, self.owner_id)

    def get(self, invocation_id: str) -> dict:
        row = self.repository.get(invocation_id)
        if row is None:
            raise OrchestrationError("INVOCATION_NOT_FOUND", "没有找到本次执行记录")
        return self.project_record(row)

    def project_record(self, row: Mapping[str, Any], *, connection=None) -> dict:
        """Project an already-read record within the caller's read snapshot."""
        result = self._public(row)
        if row["status"] in TERMINAL_INVOCATION_STATUSES:
            if connection is None:
                with self.repository._repository.unit_of_work() as uow:
                    return self.project_record(row, connection=uow.connection)
            result["write_receipts"] = invocation_write_receipts(connection, row["invocation_id"])
        return result

    def list_recent(self, automation_id: str, *, limit: int = 30) -> list[dict]:
        # History selects executions; full business output belongs to get(id).
        # Returning two copies of every historical result can exceed the
        # Console's short status-read deadline even while the task is healthy.
        return [{key: value for key, value in self._public(row).items()
                 if key not in {"result", "output"}}
                for row in self.repository.list_recent(automation_id, limit=limit)]

    def _public(self, row: Mapping[str, Any]) -> dict:
        result = public_invocation(row)
        with self._lock:
            active = self._active.get(row['invocation_id'])
            waiting = bool(active and (not active['admitted'] or active.get('resource_waiting'))
                and not active.get('cancel_requested') and result['running'])
        result['waiting_for_resource'] = waiting
        result['wait_message'] = '已受理，正在等待空闲资源，释放后会继续执行。' if waiting else None
        return result

    def _wake_waiters(self) -> None:
        if self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._operation_changed.set)

    async def _wait_for_admission(self, call_id: str) -> None:
        """Keep this accepted request cancellable without occupying a run slot."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.resource_wait_seconds
        with self._lock:
            bulk = self._active.get(call_id, {}).get("bulk", False)

        def admission_state():
            return self._hold(), available_mib() if bulk else None

        while True:
            held, free = await _preflight_thread(admission_state)
            with self._lock:
                current = self._active.get(call_id)
                if current is None or current.get('cancel_requested'):
                    raise asyncio.CancelledError
                if self._closed or held is not False:
                    raise OrchestrationError('PLUGIN_RELEASE_HELD', '系统正在更新，本次等待已结束')
                running = [item for identity, item in self._active.items() if identity != call_id and item['admitted']]
                bulk_busy = bulk and (
                    sum(bool(item.get("bulk")) for item in running)
                    >= parallel_limit(self.max_concurrency, free)
                )
                busy = (bulk_busy or bool(current['account_ids'] & self._changing_accounts)
                    or len(running) >= self.max_concurrency
                    or any(execution_keys_conflict(left, right) for item in running
                           for left in item['keys'] for right in current['keys']))
                if not busy:
                    current['admitted'] = True
                    return
                self._operation_changed.clear()
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise OrchestrationError('EXECUTION_RESOURCE_BUSY', '等待空闲资源超时，本次尚未开始执行，请稍后重试')
            try:
                await asyncio.wait_for(self._operation_changed.wait(), min(remaining, 1.0) if bulk_busy else remaining)
            except asyncio.TimeoutError as exc:
                if bulk_busy and loop.time() < deadline:
                    continue  # Memory can recover without a local job finishing.
                raise OrchestrationError('EXECUTION_RESOURCE_BUSY', '等待空闲资源超时，本次尚未开始执行，请稍后重试') from exc

    async def _mark_running(self, call_id: str) -> None:
        stored = await _preflight_thread(self.repository.update, call_id, status='RUNNING')
        if stored.get('owner_id') != self.owner_id or stored.get('status') != 'RUNNING':
            raise OrchestrationError('SERVICE_INTERRUPTED', '本次调用已终结，不能继续执行')

    def active_invocations(self) -> list[dict]:
        with self._lock:
            return [{"invocation_id": key, "automation_id": value["automation_id"], "operation": value["operation"]} for key, value in self._active.items()]

    def active_read_count(self) -> int:
        with self._lock:
            return len(self._active_reads)

    async def call_read(self, *, operation: str, handler, account_ids: tuple[str, ...] = ()):
        """One immediate read, with drain/account ownership but no stored record."""
        token = uuid.uuid4().hex
        with self._lock:
            if self._closed or self._release_frozen or self._hold() is not False:
                raise OrchestrationError("PLUGIN_RELEASE_HELD", "系统正在更新，请稍后重新查询")
            if set(account_ids) & self._changing_accounts:
                raise OrchestrationError("ACCOUNT_EXECUTION_BUSY", "所需账号正在更新，请稍后重新查询")
            task = asyncio.create_task(handler())
            # A chat adapter can own a different event loop from the stop caller.
            drained = Future()
            self._active_reads[token] = {"drained": drained, "account_ids": frozenset(account_ids), "operation": operation}
        try:
            return await drain_future(task)
        finally:
            with self._lock:
                self._active_reads.pop(token, None)
            drained.set_result(None)

    def begin_credentials_change(self, account_id: str):
        """Serialize a credential mutation with actual active account users."""
        if not isinstance(account_id, str) or not account_id:
            raise ValueError("credential change account is required")
        with self._lock:
            if self._release_frozen:
                raise OrchestrationError("PLUGIN_RELEASE_HELD", "正在进行发布交接，请稍后修改")
            if account_id in self._changing_accounts or any(account_id in item["account_ids"] for item in (*self._active.values(), *self._active_reads.values(), *self._pending.values())):
                raise OrchestrationError("ACCOUNT_EXECUTION_BUSY", "该账号正在执行，请待本次结束后修改")
            self._changing_accounts.add(account_id)
        def release():
            with self._lock:
                self._changing_accounts.discard(account_id)
            self._wake_waiters()
        return release

    async def reserve_provider(self, invocation_id: str, capability: Mapping) -> tuple:
        """Add a signed Provider's actual scopes to its current call, never enqueue."""
        metadata = capability["_plugin_runtime"]
        accounts = {str(value) for raw in metadata["account_bindings"].values() for value in (raw if isinstance(raw, (tuple, list)) else (raw,))}
        write = capability.get("operation_type") not in {"read", "compute"}
        scopes = {}
        keys, bounded = canonical_resource_write_locks(capability, accounts, self._resources, action_scopes=scopes) if write else (set(), True)
        if write and not bounded:
            keys.update(("account-write", account) for account in accounts)
        instance_keys = {("plugin-instance", metadata["automation_id"])}
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.resource_wait_seconds
        while True:
            with self._lock:
                current = self._active.get(invocation_id)
                if current is None or current.get('cancel_requested'):
                    raise OrchestrationError("INVOCATION_NOT_ACTIVE", "该调用已结束，不能继续调用插件服务")
                busy = accounts & self._changing_accounts or any(execution_keys_conflict(left, right)
                    for call_id, item in self._active.items() if call_id != invocation_id and item['admitted']
                    for left in item["keys"] for right in instance_keys)
                if not busy:
                    current['resource_waiting'] = False
                    current["keys"] = tuple(set(current["keys"]) | instance_keys)
                    current["account_ids"] = frozenset(set(current["account_ids"]) | accounts)
                    break
                current['resource_waiting'] = True
                self._operation_changed.clear()
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise OrchestrationError('EXECUTION_RESOURCE_BUSY', '等待插件服务资源超时，请稍后重试')
            try:
                await asyncio.wait_for(self._operation_changed.wait(), remaining)
            except asyncio.TimeoutError as exc:
                raise OrchestrationError('EXECUTION_RESOURCE_BUSY', '等待插件服务资源超时，请稍后重试') from exc
        return tuple(sorted(keys)), scopes

    @asynccontextmanager
    async def host_operation(self, prepared, *, connector=None):
        """Coordinate the actual host mutation inside this live request only."""
        grant = prepared.grant
        identity = grant.write_attempt_context.get("invocation_id")
        if not identity or prepared.mark_write_started is None:
            yield
            return
        keys = grant.execution_action_scopes.get((prepared.operation, prepared.action, prepared.role), grant.execution_resource_keys)
        if connector is not None:
            resolved = await _preflight_thread(connector_write_locks, *connector, self._resources)
            if resolved is not None:
                keys = resolved
        if not keys:
            # A signed unbounded host write has no narrower reviewed scope.
            keys = tuple(("account-write", account) for accounts in grant.account_bindings.values() for account in (accounts if isinstance(accounts, (tuple, list)) else (accounts,))) or (("unscoped-host-write",),)
        token = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        deadline = loop.time() + min(self.resource_wait_seconds, max(0.0, (grant.expires_at - datetime.now(timezone.utc)).total_seconds()))
        while True:
            with self._lock:
                active = self._active.get(identity)
                if active is None or active.get("cancel_requested"):
                    raise OrchestrationError("CANCELLED", "本次调用已停止，未发起新的写入")
                conflict = any(execution_keys_conflict(left, right) for owner, held in self._held_operations.values() if owner != identity for left in held for right in keys)
                if not conflict:
                    active['resource_waiting'] = False
                    self._held_operations[token] = (identity, keys)
                    break
                active['resource_waiting'] = True
                self._operation_changed.clear()
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise OrchestrationError("EXECUTION_RESOURCE_BUSY", "本次写入未能及时取得资源，请重新触发")
            try:
                await asyncio.wait_for(self._operation_changed.wait(), remaining)
            except asyncio.TimeoutError as exc:
                raise OrchestrationError("EXECUTION_RESOURCE_BUSY", "本次写入未能及时取得资源，请重新触发") from exc
        scope_token = HOST_OPERATION_RESOURCE_KEYS.set(tuple(keys))
        try:
            yield
        finally:
            HOST_OPERATION_RESOURCE_KEYS.reset(scope_token)
            with self._lock:
                self._held_operations.pop(token, None)
                self._operation_changed.set()

    def _settle_unstarted(self, call_id: str, cancelled: bool) -> None:
        # Keep ownership through the terminal write. A failed write must remain
        # visible as a nonterminal database record, never as a successful call.
        try:
            self.repository.update(call_id, status="CANCELLED" if cancelled else "FAILED",
                                   error_code="CANCELLED" if cancelled else "INVOCATION_RUNTIME_UNAVAILABLE",
                                   error_summary="执行启动前已取消" if cancelled else "执行服务启动失败，本次调用未执行")
        finally:
            with self._lock:
                self._active.pop(call_id, None)
            self._wake_waiters()

    def _reserve(self, *, row: dict, keys: tuple, coroutine_factory, account_ids: frozenset = frozenset(), admission_guard=None) -> dict:
        # Serialize admission transactions without holding the event loop's
        # resource/control lock over synchronous database I/O.
        with self._admission_lock:
            with self._lock:
                if self._release_frozen:
                    raise OrchestrationError("PLUGIN_RELEASE_HELD", "正在进行发布交接，请稍后再试")
            replay = self.repository.by_request(row["request_key_sha256"])
            if replay is not None:
                if replay["request_sha256"] != row["request_sha256"]:
                    raise OrchestrationError("IDEMPOTENCY_CONFLICT", "同一请求不能更换参数")
                return self._public(replay)
            try:
                caller_loop = asyncio.get_running_loop()
            except RuntimeError:
                caller_loop = None
            held = self._hold() is not False
            with self._lock:
                # Bound live requests separately; waiting never increases the
                # number of actually executing plugins or becomes durable work.
                busy = len(self._active) >= self.max_concurrency + self.max_waiting
                rejected = self._closed or held or busy
                row["status"] = "FAILED" if rejected else "STARTING"
                if not rejected:
                    loop = self._loop or caller_loop
                    if loop is None or not loop.is_running() or loop.is_closed():
                        raise OrchestrationError("INVOCATION_RUNTIME_UNAVAILABLE", "执行服务尚未启动")
                    self._loop = loop
                    self._pending[row["invocation_id"]] = {"account_ids": account_ids}
            try:
                stored = self.repository.create(row, admission_guard=admission_guard)
            except BaseException:
                with self._lock:
                    self._pending.pop(row["invocation_id"], None)
                raise
            with self._lock:
                self._pending.pop(row["invocation_id"], None)
                rejected = rejected or self._closed
                if not rejected and stored["invocation_id"] == row["invocation_id"]:
                    self._active[row["invocation_id"]] = {"keys": keys, "account_ids": account_ids,
                        "bulk": row.get("plugin_id") in _BULK_SYNCS,
                        "automation_id": row.get("automation_id"), "operation": row["operation"], "task": None, "admitted": False}
            if stored["invocation_id"] != row["invocation_id"]:
                return self._public(stored)
            if rejected:
                reason = "EXECUTION_RESOURCE_BUSY" if busy else "PLUGIN_RELEASE_HELD"
                message = '当前等待请求过多，请稍后重试' if busy else '系统正在更新，请稍后重试'
                return self._public(self.repository.update(row["invocation_id"], status="FAILED", error_code=reason, error_summary=message))
            call_id = row["invocation_id"]

            def settle_unstarted(active, cancelled):
                # These callbacks run serially on the owner loop. If its executor
                # is already shut down, close this never-started call inline,
                # outside the control lock. Do not submit the business work again.
                try:
                    future = loop.run_in_executor(None, self._settle_unstarted, call_id, cancelled)
                except RuntimeError:
                    self._settle_unstarted(call_id, cancelled)
                else:
                    with self._lock:
                        active["task"] = future

            def settle_if_cancelled(task):
                # Both real workers release ownership in finally. Only a task
                # cancelled before its first instruction can still own the row.
                if not task.cancelled():
                    return
                with self._lock:
                    active = self._active.get(call_id)
                    if active is None or active["task"] is not task:
                        return
                settle_unstarted(active, True)

            def launch():
                with self._lock:
                    active = self._active.get(call_id)
                    if active is None or active["task"] is not None:
                        return
                    cancelled = bool(active.get("cancel_requested"))
                    if not cancelled:
                        work = None
                        try:
                            work = coroutine_factory()
                            task = loop.create_task(work)
                        except BaseException as exc:
                            if inspect.iscoroutine(work):
                                work.close()
                            cancelled = isinstance(exc, asyncio.CancelledError)
                        else:
                            active["task"] = task
                            task.add_done_callback(settle_if_cancelled)
                            return
                settle_unstarted(active, cancelled)

            if caller_loop is loop:
                launch()
            else:
                try:
                    loop.call_soon_threadsafe(launch)
                except BaseException:
                    self._settle_unstarted(call_id, False)
                    raise
            return self._public(stored)

    def start(self, *, invocation, capability: Mapping, arguments: Mapping, source: str, actor_id: str, request_key: str, preview_invocation_id: str | None = None, admission_guard=None) -> dict:
        resolved = copy.deepcopy(dict(capability))
        metadata = resolved["_plugin_runtime"]
        row = self._row(operation=str(resolved["name"]), source=source, actor_id=actor_id, request_id=invocation.request_id, request_key=request_key, arguments=arguments)
        row.update(automation_id=invocation.automation_id, plugin_id=metadata["plugin_id"], plugin_version=metadata["version"], generation=invocation.automation_generation, invocation_json=invocation.to_dict(), preview_invocation_id=preview_invocation_id)
        row["request_sha256"] = canonical_sha256({"arguments": arguments, "invocation": row["invocation_json"], "actor": actor_id, "preview": preview_invocation_id})
        accounts = {str(value) for raw in metadata["account_bindings"].values() for value in (raw if isinstance(raw, (list, tuple)) else (raw,))}
        scopes = {}
        write = resolved.get("operation_type") not in {"read", "compute"}
        keys, bounded = canonical_resource_write_locks(resolved, accounts, self._resources, action_scopes=scopes) if write else (set(), True)
        if write and not bounded:
            keys.update(("account-write", account) for account in accounts)
        # Single instance calls cannot race browser state; independent instances
        # and HTTP readers share credentials without an account-wide read lock.
        return self._reserve(row=row, keys=(("plugin-instance", invocation.automation_id),), account_ids=frozenset(accounts), admission_guard=admission_guard, coroutine_factory=lambda: self._run_plugin(row, invocation, resolved, dict(arguments), tuple(sorted(keys)), scopes))

    def _row(self, *, operation, source, actor_id, request_id, request_key, arguments) -> dict:
        return {"invocation_id": str(uuid.uuid4()), "request_key_sha256": canonical_sha256([source, actor_id, operation, request_key]), "request_sha256": canonical_sha256(arguments), "request_id": request_id, "operation": operation, "source": source, "actor_id": actor_id, "owner_id": self.owner_id, "arguments_json": dict(arguments), "invocation_json": {}}

    async def _run_plugin(self, row, invocation, capability, arguments, keys, scopes) -> None:
        call_id = row["invocation_id"]
        resource_token = EXECUTION_RESOURCE_KEYS.set(keys)
        action_token = EXECUTION_ACTION_SCOPES.set(scopes)
        group = row.get("plugin_id")
        progress = None
        progress_token = None
        timer = metrics.PhaseTimer(group if group in _BULK_SYNCS else "other")
        try:
            await self._wait_for_admission(call_id)
            timer.next("prepare")
            await self._mark_running(call_id)
            with self._lock:
                account_ids = tuple(self._active[call_id]["account_ids"])
            if account_ids and self._account_validator is None:
                raise OrchestrationError("ACCOUNT_VALIDATION_UNAVAILABLE", "本次执行缺少账号校验接口")
            for account_id in account_ids:
                await _preflight_thread(self._account_validator, account_id)
            if self._prepare_arguments is not None:
                arguments = await _preflight_thread(self._prepare_arguments, invocation, capability, arguments)
            timer.next("execute")
            if group == "self_pickup_problem_upload_v2" and row.get("preview_invocation_id"):
                progress = SelfPickupProgress(call_id, arguments["selected_bill_codes"])
                progress_token = PICKUP_PROGRESS.set(progress)
            raw = await self.executor.execute(capability, arguments, trusted_invocation_context={"invocation_id": call_id, "_automation_project_invocation": invocation.to_dict()})
            timer.next("verify")
            request = InvocationVerificationRequest(str(capability["name"]), arguments, OperationType(str(capability["operation_type"])))
            verification = asyncio.create_task(asyncio.to_thread(self.verifier.verify, request, raw, capability))
            outcome = await drain_future(verification, preserve_result=True)
            timer.next("settle")
            result = outcome.result.to_dict() if outcome.result is not None else dict(raw)
            if progress is not None:
                result = progress.attach(result)
            async def finish():
                current = await asyncio.to_thread(self.repository.get, call_id)
                if (current is None or current.get('owner_id') != self.owner_id
                        or current.get('status') not in {'RUNNING', 'CANCELLING'}):
                    return
                if outcome.accepted and self._publish_result is not None:
                    await asyncio.to_thread(self._publish_result, call_id, invocation.automation_id, capability, arguments, outcome)
                unknown = not outcome.accepted and await asyncio.to_thread(self.repository.has_unverified_write, call_id)
                await asyncio.to_thread(self.repository.update, call_id, status="COMPLETED" if outcome.accepted else "WRITE_OUTCOME_UNKNOWN" if unknown else "FAILED", result=result, error_code=None if outcome.accepted else outcome.code, error_summary=None if outcome.accepted else outcome.message)
            await drain_future(asyncio.create_task(finish()), preserve_result=True)
        except BaseException as exc:
            timer.next("failure_cleanup")
            cancelled = isinstance(exc, asyncio.CancelledError)
            def settle_failure(error=exc):
                unknown = self.repository.has_started_write(call_id)
                details = progress.attach({}) if progress is not None else None
                self.repository.update(call_id, result=details, status="WRITE_OUTCOME_UNKNOWN" if unknown else "CANCELLED" if cancelled else "FAILED", error_code="WRITE_OUTCOME_UNKNOWN" if unknown else "CANCELLED" if cancelled else getattr(error, "code", type(error).__name__.upper()), error_summary="执行已停止，已发出的写入结果尚未确认" if unknown else "本次执行已取消" if cancelled else redact_text(error))
            # A waiter can observe cancel_requested before cancel() delivers
            # Task.cancel(). Drain its entire settlement before releasing it.
            await _preflight_thread(settle_failure)
        finally:
            if progress_token is not None:
                PICKUP_PROGRESS.reset(progress_token)
            EXECUTION_ACTION_SCOPES.reset(action_token)
            EXECUTION_RESOURCE_KEYS.reset(resource_token)
            with self._lock:
                self._active.pop(call_id, None)
            self._wake_waiters()
            timer.finish()

    async def wait(self, invocation_id: str, *, timeout_seconds: float | None = None) -> dict:
        with self._lock:
            active = self._active.get(invocation_id)
        if active:
            if self._loop is not asyncio.get_running_loop():
                if self._loop is None or not self._loop.is_running():
                    raise OrchestrationError("INVOCATION_RUNTIME_UNAVAILABLE", "执行服务尚未启动")
                # A scheduler/tool adapter may have its own event loop. Only
                # the owner loop can await its task; cancelling this bridge
                # cancels the waiter, while the task stays shielded below.
                future = asyncio.run_coroutine_threadsafe(self.wait(invocation_id, timeout_seconds=timeout_seconds), self._loop)
                return await asyncio.wrap_future(future)
            # The launch callback runs immediately on this loop, not a worker
            # polling persisted records. Yield once for cross-thread callers.
            if active["task"] is None:
                await asyncio.sleep(0)
            task = active["task"]
            if task is not None:
                if timeout_seconds is None:
                    await asyncio.shield(task)
                else:
                    try:
                        await asyncio.wait_for(asyncio.shield(task), timeout_seconds)
                    except asyncio.TimeoutError:
                        return await asyncio.to_thread(self.get, invocation_id)
        return await asyncio.to_thread(self.get, invocation_id)

    def wait_sync(self, invocation_id: str, *, timeout_seconds: float | None = None) -> dict:
        """For synchronous tool adapters already executing in another thread."""
        if self._loop is None or not self._loop.is_running():
            raise OrchestrationError("INVOCATION_RUNTIME_UNAVAILABLE", "执行服务尚未启动")
        try:
            caller_loop = asyncio.get_running_loop()
        except RuntimeError:
            caller_loop = None
        if caller_loop is self._loop:
            raise RuntimeError("wait_sync cannot block the invocation event loop")
        future = asyncio.run_coroutine_threadsafe(self.wait(invocation_id, timeout_seconds=timeout_seconds), self._loop)
        return future.result()

    async def cancel(self, invocation_id: str) -> dict:
        with self._lock:
            active = self._active.get(invocation_id)
        if not active:
            return await asyncio.to_thread(self.get, invocation_id)
        if self._loop is not asyncio.get_running_loop():
            if self._loop is None or not self._loop.is_running():
                raise OrchestrationError("INVOCATION_RUNTIME_UNAVAILABLE", "执行服务尚未启动")
            # Public callers may own another loop; only the execution loop
            # can cancel and await the live task and its finalizers.
            future = asyncio.run_coroutine_threadsafe(self.cancel(invocation_id), self._loop)
            return await asyncio.wrap_future(future)
        with self._lock:
            first_cancel = not active.get("cancel_requested")
            active["cancel_requested"] = True
        if active["task"] is None:
            await asyncio.sleep(0)
        task = active["task"]
        if task is not None and not task.done():
            if first_cancel and isinstance(task, asyncio.Task):
                task.cancel()
            self._operation_changed.set()
        # Deliver cancellation before waiting for database I/O. Otherwise a
        # host read can finish while the CANCELLING update waits, and enter
        # successful verification before Task.cancel() reaches the executor.
        # Repository updates cannot overwrite an already settled terminal row.
        await asyncio.to_thread(self.repository.update, invocation_id, status="CANCELLING")
        if task is not None and not task.done():
            await asyncio.gather(asyncio.shield(task), return_exceptions=True)
        # The owner callback, independent of this caller, settles pre-start
        # cancellation even if CANCELLING failed or the caller disconnected.
        settlement = active["task"]
        if settlement is not None and settlement is not task:
            await asyncio.shield(settlement)
        return await asyncio.to_thread(self.get, invocation_id)

    async def stop(self) -> None:
        with self._lock:
            self._closed = True
            reads = [item["drained"] for item in self._active_reads.values()]
        # Live plugin tasks must be awaited on the loop that owns them.
        loop = self._loop
        if loop is not None and loop.is_running() and loop is not asyncio.get_running_loop():
            future = asyncio.run_coroutine_threadsafe(self._drain(reads), loop)
            await drain_future(asyncio.wrap_future(future))
        else:
            await drain_future(asyncio.create_task(self._drain(reads)))

    async def _drain(self, reads: list[Future]) -> None:
        def drain_admission():
            with self._admission_lock:
                pass
        await asyncio.to_thread(drain_admission)
        with self._lock:
            active = dict(self._active)
        results = await asyncio.gather(*(self.cancel(call_id) for call_id in active), return_exceptions=True)
        # A failed CANCELLING update must not let shutdown close the broker
        # underneath a worker that is still settling its result.
        draining = [item["task"] for item in active.values() if item["task"] is not None]
        await asyncio.gather(*draining, *(asyncio.wrap_future(read) for read in reads), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result

    async def call_business(self, *, operation: str, request_id: str, actor_id: str, source: str, arguments: Mapping, handler, verify=None, write: bool = True, resource_keys: tuple = (), account_ids: tuple[str, ...] = ()) -> dict:
        with self._lock:
            if self._loop is None:
                self._loop = asyncio.get_running_loop()
        row = self._row(operation=operation, source=source, actor_id=actor_id, request_id=request_id, request_key=request_id, arguments=arguments)
        async def run():
            started = False
            try:
                await self._wait_for_admission(row["invocation_id"])
                await self._mark_running(row["invocation_id"])
                started = True
                result = await drain_future(asyncio.create_task(handler()))
                async def finish():
                    accepted = result.get("success") is not False and result.get("ok") is not False and str(result.get("status", "SUCCESS")).upper() not in {"ERROR", "FAILED"}
                    if verify is not None:
                        verified = verify(result)
                        if inspect.isawaitable(verified):
                            verified = await verified
                        accepted = accepted and (verified is True or getattr(verified, "accepted", False))
                    await asyncio.to_thread(self.repository.update, row["invocation_id"], status="COMPLETED" if accepted else "WRITE_OUTCOME_UNKNOWN" if write else "FAILED", result=result, error_code=None if accepted else "BUSINESS_VERIFICATION_FAILED")
                await drain_future(asyncio.create_task(finish()), preserve_result=True)
            except BaseException as exc:
                cancelled = isinstance(exc, asyncio.CancelledError)
                await _preflight_thread(self.repository.update, row["invocation_id"], status="WRITE_OUTCOME_UNKNOWN" if write and started else "CANCELLED" if cancelled else "FAILED", error_code="WRITE_OUTCOME_UNKNOWN" if write and started else "CANCELLED" if cancelled else getattr(exc, "code", type(exc).__name__.upper()), error_summary=redact_text(exc))
            finally:
                with self._lock:
                    self._active.pop(row["invocation_id"], None)
                self._wake_waiters()
        accepted = await _preflight_thread(self._reserve, row=row, keys=resource_keys,
                                          account_ids=frozenset(account_ids), coroutine_factory=run)
        return await self.wait(accepted["invocation_id"])
