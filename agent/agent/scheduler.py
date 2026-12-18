"""APScheduler trigger adapter; installed plugins execute one direct invocation."""

from __future__ import annotations

import asyncio
import copy
import logging
import json
import os
import stat
from datetime import datetime, timedelta
from pathlib import Path
from threading import RLock
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.schedulers.base import STATE_PAUSED, STATE_RUNNING, STATE_STOPPED
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from agent.orchestration.models import Actor, ActorType
from shared.redaction import redact_text


logger = logging.getLogger("agent")
_scheduler: AsyncIOScheduler | None = None
_automation_project_invoker: Any | None = None
_include_startup_catchup_for_process = False
_scheduler_reload_lock = RLock()
_automation_project_job_tombstones: set[str] = set()
_FIXED_JOBS = frozenset({
    "finance.daily-check", "driver.print", "driver.sign", "driver.detail",
    "driver.prices", "driver.maps", "driver.problem", "voice.pickup-preview",
})
FIRE_TIME_LOOKBACK_SECONDS = 3600
EXTERNAL_WRITE_MISFIRE_GRACE_SECONDS = 60
AUTOMATION_JOB_OWNER_MARKER = "_boyi_automation_owner_v1"
SCHEDULER_RELEASE_HOLD_ENV = "BOYI_SCHEDULER_RELEASE_HOLD_FILE"
SCHEDULER_RELEASE_HOLD_NAME = "scheduler-release.pause"


class ScheduledTaskIdentityConflictError(RuntimeError):
    """Two enabled rows claim the same global scheduler identity."""


class ScheduledTaskReloadError(RuntimeError):
    """A strict scheduler refresh could not apply its complete job set."""

    def __init__(self, invalid_tasks: list[dict[str, str]]):
        self.invalid_tasks = [dict(issue) for issue in invalid_tasks]
        task_ids = ", ".join(issue["task_id"] for issue in self.invalid_tasks)
        super().__init__(f"Strict scheduler reload rejected scheduled tasks: {task_ids}")


def _task_automation_owner(task: Mapping[str, Any]) -> str | None:
    owner = str(task.get("automation_id") or "").strip()
    return owner or None


def _automation_project_job_is_tombstoned(automation_id: str) -> bool:
    with _scheduler_reload_lock:
        return automation_id in _automation_project_job_tombstones


def _validate_automation_job_owner_marker(
    *,
    expected_owner: str | None,
    actual_owner: Any,
) -> None:
    """Reject a scheduler invocation whose private owner binding was altered."""

    if expected_owner is None:
        if actual_owner is not None:
            raise RuntimeError("Fixed scheduler job received an automation owner marker")
        return
    if type(actual_owner) is not str or actual_owner != expected_owner:
        raise RuntimeError("Scheduler automation owner marker does not match its job binding")


def _scheduler_job_owner_marker(job: Any) -> tuple[str, str | None]:
    """Classify one APScheduler job without inferring ownership from its id."""

    sentinel = object()
    kwargs = getattr(job, "kwargs", sentinel)
    if kwargs is sentinel:
        return "fixed", None
    if not isinstance(kwargs, Mapping):
        return "malformed", None
    if AUTOMATION_JOB_OWNER_MARKER not in kwargs:
        return "fixed", None
    owner = kwargs[AUTOMATION_JOB_OWNER_MARKER]
    if type(owner) is not str or not owner or owner != owner.strip():
        return "malformed", None
    return "automation", owner


def emergency_withdraw_automation_project_jobs(automation_id: str) -> dict[str, Any]:
    """Tombstone one project and remove only jobs with explicit owner evidence.

    This process-local path deliberately avoids database reads. Jobs carrying a
    malformed owner marker are also removed because their ownership cannot be
    established safely; the returned evidence reports every such removal.
    Already-running job instances are not cancelled.
    """

    if (
        type(automation_id) is not str
        or not automation_id
        or automation_id != automation_id.strip()
    ):
        raise ValueError("automation_id must be a non-empty normalized string")

    with _scheduler_reload_lock:
        _automation_project_job_tombstones.add(automation_id)
        evidence: dict[str, Any] = {
            "automation_id": automation_id,
            "initialized": _scheduler is not None,
            "tombstoned": True,
            "complete": True,
            "removed_job_ids": [],
            "malformed_marker_job_ids": [],
            "remaining_target_job_ids": [],
            "remaining_malformed_marker_job_ids": [],
            "removal_failure_job_ids": [],
        }
        if _scheduler is None:
            return evidence

        candidate_job_ids: set[str] = set()
        malformed_job_ids: set[str] = set()
        for job in list(_scheduler.get_jobs()):
            marker_state, owner = _scheduler_job_owner_marker(job)
            job_id = str(job.id)
            if marker_state == "malformed":
                candidate_job_ids.add(job_id)
                malformed_job_ids.add(job_id)
            elif marker_state == "automation" and owner == automation_id:
                candidate_job_ids.add(job_id)

        removed_job_ids: list[str] = []
        removal_failure_job_ids: list[str] = []
        for job_id in sorted(candidate_job_ids):
            current = _scheduler.get_job(job_id)
            if current is None:
                continue
            marker_state, owner = _scheduler_job_owner_marker(current)
            if marker_state == "malformed":
                malformed_job_ids.add(job_id)
            elif marker_state != "automation" or owner != automation_id:
                continue
            try:
                _scheduler.remove_job(job_id)
            except Exception:  # APScheduler can race a concurrent one-shot removal.
                current_after_failure = _scheduler.get_job(job_id)
                if current_after_failure is None:
                    continue
                marker_state, owner = _scheduler_job_owner_marker(
                    current_after_failure
                )
                if marker_state == "malformed" or (
                    marker_state == "automation" and owner == automation_id
                ):
                    removal_failure_job_ids.append(job_id)
                continue
            removed_job_ids.append(job_id)

        remaining_target_job_ids: list[str] = []
        remaining_malformed_job_ids: list[str] = []
        for job in list(_scheduler.get_jobs()):
            marker_state, owner = _scheduler_job_owner_marker(job)
            if marker_state == "malformed":
                remaining_malformed_job_ids.append(str(job.id))
            elif marker_state == "automation" and owner == automation_id:
                remaining_target_job_ids.append(str(job.id))

        evidence.update(
            {
                "complete": not (
                    remaining_target_job_ids
                    or remaining_malformed_job_ids
                ),
                "removed_job_ids": sorted(removed_job_ids),
                "malformed_marker_job_ids": sorted(malformed_job_ids),
                "remaining_target_job_ids": sorted(remaining_target_job_ids),
                "remaining_malformed_marker_job_ids": sorted(
                    remaining_malformed_job_ids
                ),
                "removal_failure_job_ids": sorted(removal_failure_job_ids),
            }
        )
        return evidence


def _latest_scheduled_fire_time(trigger: CronTrigger, now: datetime) -> datetime | None:
    """Return the latest fire time still inside the configured misfire window."""

    cursor = now - timedelta(seconds=FIRE_TIME_LOOKBACK_SECONDS + 1)
    candidate = trigger.get_next_fire_time(None, cursor)
    latest = None
    for _ in range(10_000):
        if candidate is None or candidate > now:
            break
        latest = candidate
        candidate = trigger.get_next_fire_time(candidate, candidate + timedelta(microseconds=1))
    return latest


def init_scheduler(
    agent_core,
    *,
    automation_project_invoker: Any | None = None,
    include_startup_catchup: bool = False,
) -> AsyncIOScheduler:
    global _automation_project_invoker, _include_startup_catchup_for_process, _scheduler
    _automation_project_invoker = automation_project_invoker
    _include_startup_catchup_for_process = include_startup_catchup
    _scheduler = AsyncIOScheduler(timezone="Asia/Shanghai")
    try:
        _load_tasks_from_db(
            agent_core,
            automation_project_invoker=automation_project_invoker,
        )
    except ScheduledTaskIdentityConflictError:
        raise
    except Exception as exc:
        logger.warning("Scheduled task loading failed: %s", exc)
    if not _include_startup_catchup_for_process:
        logger.info("Startup tasks disabled; only future explicit schedule occurrences run")
    return _scheduler


def shutdown_scheduler() -> None:
    """Discard the stopped projection too if initialization failed before start."""
    global _scheduler, _automation_project_invoker, _include_startup_catchup_for_process
    scheduler, _scheduler = _scheduler, None
    _automation_project_invoker = None
    _include_startup_catchup_for_process = False
    if scheduler is not None and scheduler.running:
        scheduler.shutdown(wait=False)


def _load_tasks_from_db(
    agent_core,
    *,
    automation_project_invoker: Any | None = None,
    include_startup_tasks: bool | None = None,
) -> None:
    """Validate and register every enabled plugin schedule task.

    ``@startup`` rows are normal, project-bound scheduled occurrences and are
    registered here when this process is allowed to run startup work.
    """
    if include_startup_tasks is None:
        include_startup_tasks = _include_startup_catchup_for_process
    registration_plan = _scheduled_task_registration_plan(
        agent_core,
        include_startup_tasks=include_startup_tasks,
    )
    plan, retired_task_ids, invalid_tasks = registration_plan
    _log_retired_scheduled_tasks(retired_task_ids)
    _log_invalid_scheduled_tasks(invalid_tasks)

    for task, is_startup in plan:
        try:
            _register_scheduled_task(
                task,
                is_startup=is_startup,
                agent_core=agent_core,
                automation_project_invoker=automation_project_invoker,
            )
        except Exception as exc:
            _log_invalid_scheduled_tasks([_scheduled_task_issue(task, exc)])


def _task_configuration_version(task: Mapping[str, Any]) -> int:
    """Use the historic daily default, but never accept an ambiguous value."""

    raw_version = task.get("configuration_version")
    if raw_version in (None, ""):
        return 1
    if type(raw_version) is not int or raw_version < 1:
        raise ValueError("Scheduled task has an invalid configuration_version")
    return raw_version


def _scheduled_task_registration_plan(
    agent_core,
    *,
    include_startup_tasks: bool,
) -> tuple[
    list[tuple[dict[str, Any], bool]],
    list[str],
    list[dict[str, str]],
]:
    """Validate rows independently while preserving global task identities.

    Only plugin project rows (``automation.<automation_id>.run``) are current
    schedules; a row naming a bare tool is a retired V1 schedule and is never
    registered. A malformed project row is quarantined from the in-memory
    scheduler without preventing unrelated valid rows from running. Duplicate
    non-empty task IDs remain a global conflict because no row can safely own
    that scheduler ID.
    """

    tasks = list(agent_core.memory.list_enabled_scheduled_tasks())
    registered_ids: set[str] = set()
    for task in tasks:
        if not isinstance(task, dict):
            continue
        automation_owner = _task_automation_owner(task)
        if (
            automation_owner is not None
            and _automation_project_job_is_tombstoned(automation_owner)
        ):
            continue
        task_id = str(task.get("id") or "").strip()
        if not task_id:
            continue
        if task_id in registered_ids:
            raise ScheduledTaskIdentityConflictError(
                f"Duplicate enabled scheduled task id: {task_id}"
            )
        registered_ids.add(task_id)

    retired_task_ids: list[str] = []
    plan: list[tuple[dict[str, Any], bool]] = []
    invalid_tasks: list[dict[str, str]] = []
    for index, task in enumerate(tasks):
        if not isinstance(task, dict):
            invalid_tasks.append(
                {
                    "task_id": f"row:{index}",
                    "error_code": "VALUEERROR",
                    "error_summary": "Enabled scheduled task is not an object",
                }
            )
            continue
        automation_owner = _task_automation_owner(task)
        if (
            automation_owner is not None
            and _automation_project_job_is_tombstoned(automation_owner)
        ):
            continue
        try:
            if not str(task.get("tool_name") or "").strip().startswith("automation."):
                retired_task_ids.append(str(task.get("id") or ""))
                continue
            task_id = str(task.get("id") or "").strip()
            if not task_id:
                raise ValueError("Enabled scheduled task has no id")
            cron_expression = str(task.get("cron_expression") or "").strip()
            if cron_expression == "@startup":
                _validate_startup_project_task(task)
                if include_startup_tasks:
                    plan.append((task, True))
                continue
            _validate_cron_task(task)
            plan.append((task, False))
        except Exception as exc:
            invalid_tasks.append(_scheduled_task_issue(task, exc))
    return plan, retired_task_ids, invalid_tasks


def _scheduled_task_issue(
    task: Mapping[str, Any],
    exc: Exception,
) -> dict[str, str]:
    task_id = str(task.get("id") or "").strip() or "<missing>"
    return {
        "task_id": task_id,
        "error_code": type(exc).__name__.upper()[:64],
        "error_summary": redact_text(exc)[:200],
    }


def _log_retired_scheduled_tasks(task_ids: list[str]) -> None:
    if task_ids:
        logger.warning(
            "Retired V1 scheduled tasks were not registered: %s",
            ", ".join(sorted(task_ids)),
        )


def _log_invalid_scheduled_tasks(issues: list[dict[str, str]]) -> None:
    for issue in issues:
        logger.error(
            "Scheduled task quarantined: %s code=%s reason=%s",
            issue["task_id"],
            issue["error_code"],
            issue["error_summary"],
        )


def _register_scheduled_task(
    task: Mapping[str, Any],
    *,
    is_startup: bool,
    agent_core,
    automation_project_invoker: Any | None,
) -> None:
    automation_owner = _task_automation_owner(task)
    with _scheduler_reload_lock:
        if (
            automation_owner is not None
            and _automation_project_job_is_tombstoned(automation_owner)
        ):
            return
        if is_startup:
            _add_startup_project_job(
                task,
                agent_core=agent_core,
                automation_project_invoker=automation_project_invoker,
            )
        else:
            _add_job(
                task_id=str(task["id"]),
                cron_expr=str(task["cron_expression"]),
                tool_name=str(task["tool_name"]),
                tool_params=dict(task.get("tool_params") or {}),
                configuration_version=_task_configuration_version(task),
                automation_id=task.get("automation_id"),
                automation_generation=task.get("automation_generation"),
                automation_project_invoker=automation_project_invoker,
                agent_core=agent_core,
            )
    logger.info(
        "Loaded scheduled task: %s (%s) -> %s",
        task.get("name") or task["id"],
        task["cron_expression"],
        task["tool_name"],
    )


def _validate_cron_task(task: Mapping[str, Any]) -> None:
    task_id = str(task.get("id") or "").strip()
    cron_expression = str(task.get("cron_expression") or "").strip()
    if len(cron_expression.split()) != 5:
        raise ValueError(f"Invalid cron expression for task {task_id}: {cron_expression}")
    _task_configuration_version(task)
    _validate_project_task_identity(task)
    minute, hour, day, month, day_of_week = cron_expression.split()
    # Parse before mutating the live scheduler so invalid ranges fail closed.
    CronTrigger(
        minute=minute,
        hour=hour,
        day=day,
        month=month,
        day_of_week=day_of_week,
        timezone="Asia/Shanghai",
    )


def _validate_startup_project_task(task: Mapping[str, Any]) -> None:
    if str(task.get("cron_expression") or "").strip() != "@startup":
        raise ValueError("Startup project task must use @startup")
    _task_configuration_version(task)
    _validate_project_task_identity(task)


def _validate_project_task_identity(task: Mapping[str, Any]) -> None:
    automation_id = str(task.get("automation_id") or "").strip()
    tool_name = str(task.get("tool_name") or "").strip()
    if not isinstance(task.get("tool_params") or {}, Mapping):
        raise ValueError("Scheduled task parameters must be an object")
    if not automation_id:
        raise ValueError("Scheduled automation task is missing an explicit project identity")
    if tool_name != f"automation.{automation_id}.run":
        raise ValueError("Scheduled automation tool identity does not match its project")
    generation = task.get("automation_generation")
    if type(generation) is not int or generation <= 0:
        raise ValueError("Scheduled automation project has no committed generation")


def _startup_daily_occurrence() -> datetime:
    """Return one stable, timezone-aware occurrence for this Shanghai day."""

    return datetime.now(ZoneInfo("Asia/Shanghai")).replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )


def _add_startup_project_job(
    task: Mapping[str, Any],
    *,
    agent_core,
    automation_project_invoker: Any | None = None,
) -> None:
    """Register one generic project startup occurrence through CommandGateway."""

    _validate_startup_project_task(task)
    task_id = str(task["id"])
    tool_name = str(task["tool_name"])
    configuration_version = _task_configuration_version(task)
    automation_id = str(task["automation_id"])
    automation_generation = task["automation_generation"]
    tool_params = copy.deepcopy(task.get("tool_params") or {})

    async def startup_job(
        _boyi_automation_owner_v1: str | None = None,
    ) -> None:
        _validate_automation_job_owner_marker(
            expected_owner=automation_id,
            actual_owner=_boyi_automation_owner_v1,
        )
        try:
            result = await _execute_scheduled_tool(
                agent_core,
                task_id=task_id,
                tool_name=tool_name,
                arguments=copy.deepcopy(tool_params),
                scheduled_for=_startup_daily_occurrence(),
                cron_expression="@startup",
                configuration_version=configuration_version,
                automation_id=automation_id,
                automation_generation=automation_generation,
                automation_project_invoker=automation_project_invoker,
            )
            if not isinstance(result, dict) or not result.get("success"):
                logger.error("Startup project task did not complete: %s", _result_error(result))
        except Exception as exc:
            logger.error("Startup project task failed: %s -> %s", task_id, str(exc)[:200])

    if _scheduler is None:
        raise RuntimeError("scheduler is not initialized")
    _scheduler.add_job(
        startup_job,
        DateTrigger(
            run_date=datetime.now(ZoneInfo("Asia/Shanghai")) + timedelta(seconds=15),
            timezone="Asia/Shanghai",
        ),
        id=task_id,
        kwargs={AUTOMATION_JOB_OWNER_MARKER: automation_id},
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
    )


def _add_job(
    task_id: str,
    cron_expr: str,
    tool_name: str,
    tool_params: dict,
    agent_core,
    *,
    configuration_version: int = 1,
    automation_id: str | None = None,
    automation_generation: int | None = None,
    automation_project_invoker: Any | None = None,
) -> None:
    automation_owner = (
        str(automation_id).strip()
        if automation_id is not None and str(automation_id).strip()
        else None
    )
    parts = str(cron_expr or "").split()
    if len(parts) != 5:
        raise ValueError(f"Invalid cron expression for task {task_id}: {cron_expr}")
    minute, hour, day, month, day_of_week = parts
    trigger = CronTrigger(
        minute=minute,
        hour=hour,
        day=day,
        month=month,
        day_of_week=day_of_week,
        timezone="Asia/Shanghai",
    )

    async def job_func(
        tn: str = tool_name,
        tp: dict = tool_params,
        tid: str = task_id,
        cron: str = cron_expr,
        config_version: int = configuration_version,
        project_id: str | None = automation_owner,
        project_generation: int | None = automation_generation,
        _boyi_automation_owner_v1: str | None = None,
    ) -> None:
        _validate_automation_job_owner_marker(
            expected_owner=project_id,
            actual_owner=_boyi_automation_owner_v1,
        )
        logger.info("Scheduled task fired: %s -> %s", tid, tn)
        try:
            scheduled_for = _latest_scheduled_fire_time(trigger, datetime.now(trigger.timezone))
            if scheduled_for is None:
                raise RuntimeError("Unable to determine a stable scheduled fire time")
            arguments = copy.deepcopy(tp or {})
            result = await _execute_scheduled_tool(
                agent_core,
                task_id=tid,
                tool_name=tn,
                arguments=arguments,
                scheduled_for=scheduled_for,
                cron_expression=cron,
                configuration_version=config_version,
                automation_id=project_id,
                automation_generation=project_generation,
                automation_project_invoker=automation_project_invoker,
            )
            status = "success" if isinstance(result, dict) and result.get("success") else "error"
            if status != "success":
                logger.error("Scheduled task did not complete: %s -> %s", tid, _result_error(result))
            await asyncio.to_thread(_update_task_status, agent_core, tid, status, result)
        except Exception as exc:
            logger.error("Scheduled task failed: %s -> %s", tid, str(exc)[:200])
            await asyncio.to_thread(_update_task_status, agent_core, tid, "error", {"error": str(exc)})

    # Plugin occurrences are never replayed concurrently. A missed in-memory
    # occurrence gets only a short grace window; the Invocation idempotency
    # key still protects duplicate submissions for the same scheduled instant.
    options: dict[str, Any] = {
        "max_instances": 1,
        "coalesce": True,
        "misfire_grace_time": EXTERNAL_WRITE_MISFIRE_GRACE_SECONDS,
    }
    if _scheduler is None:
        raise RuntimeError("scheduler is not initialized")
    owner_kwargs = (
        {AUTOMATION_JOB_OWNER_MARKER: automation_owner}
        if automation_owner is not None
        else {}
    )
    # APScheduler keeps this function object while a job is pending or paused.
    # Retain the binding only on that job, never in a separate scheduler cache.
    job_func.release_binding = (agent_core, automation_project_invoker, trigger, repr(trigger))
    _scheduler.add_job(
        job_func,
        trigger,
        id=task_id,
        kwargs=owner_kwargs,
        replace_existing=True,
        **options,
    )


async def _execute_scheduled_tool(
    agent_core,
    *,
    task_id: str,
    tool_name: str,
    arguments: dict,
    scheduled_for: datetime,
    cron_expression: str,
    configuration_version: int | None = None,
    automation_id: str | None = None,
    automation_generation: int | None = None,
    automation_project_invoker: Any | None = None,
):
    """Submit one deterministic scheduler occurrence."""

    if scheduled_for.tzinfo is None:
        raise ValueError("scheduled_for must be timezone-aware")
    scheduled_iso = scheduled_for.isoformat()
    execution_context = {
        "task_id": task_id,
        "scheduled_for": scheduled_iso,
        "cron_expression": cron_expression,
    }
    if configuration_version is not None:
        execution_context["configuration_version"] = configuration_version
    idempotency_key = f"scheduler:{task_id}:{scheduled_iso}"
    if cron_expression == "@startup":
        if type(configuration_version) is not int or configuration_version < 1:
            raise ValueError("@startup tasks require a positive configuration_version")
        # A startup occurrence is stable for one task contract version.  Older
        # production builds used the same daily timestamp without a contract
        # version; retaining that key after the task contract changes would
        # collide with an immutable legacy Command instead of submitting the
        # newly governed occurrence.
        startup_identity = f"v{configuration_version}"
        if type(automation_generation) is int and automation_generation > 0:
            startup_identity += f":g{automation_generation}"
        idempotency_key = f"scheduler:{task_id}:{startup_identity}:{scheduled_iso}"
    project_id = str(automation_id or "").strip()
    if not project_id:
        raise RuntimeError(
            "Scheduled automation command is missing an explicit project identity"
        )
    expected_tool = f"automation.{project_id}.run"
    if tool_name != expected_tool:
        raise RuntimeError(
            "Scheduled automation tool identity does not match its project"
        )
    if type(automation_generation) is not int or automation_generation <= 0:
        raise RuntimeError(
            "Scheduled automation project has no committed generation"
        )
    invoker = automation_project_invoker or _automation_project_invoker
    if invoker is None or not hasattr(invoker, "invoke_trusted_and_wait"):
        raise RuntimeError("Scheduled automation project invoker is unavailable")
    # A failed occurrence ends here. No delayed business submission exists.
    return await invoker.invoke_trusted_and_wait(
        project_id,
        entrypoint="scheduler",
        request_id=idempotency_key,
        actor=Actor(
            ActorType.SCHEDULER,
            task_id,
            roles=("system",),
            authenticated_by="apscheduler",
        ),
        trusted_context=execution_context,
        idempotency_key=idempotency_key,
        expected_automation_generation=automation_generation,
        expected_project_configuration_version=configuration_version,
    )


def _update_task_status(agent_core, task_id: str, status: str, result: Any) -> None:
    try:
        duration_ms = None
        last_message = None
        if isinstance(result, dict):
            duration_s = result.get("duration_s")
            if duration_s not in (None, ""):
                try:
                    duration_ms = int(float(duration_s) * 1000)
                except (TypeError, ValueError):
                    duration_ms = None
            if not result.get("success"):
                last_message = _result_error(result) or None
        agent_core.memory.update_scheduled_task_runtime(
            task_id,
            last_status=status,
            last_duration_ms=duration_ms,
            last_message=last_message,
        )
    except Exception as exc:
        logger.error("Failed to update scheduled task status: %s", exc)


def _result_error(result: Any) -> str:
    if not isinstance(result, dict):
        return redact_text(result)[:1000]
    parts = [
        str(result.get("error_code") or "").strip(),
        str(result.get("error_summary") or "").strip(),
        str(result.get("error") or "").strip(),
    ]
    error = result.get("error")
    if isinstance(error, dict):
        parts.extend(
            str(error.get(key) or "").strip()
            for key in ("code", "summary", "message")
        )
    data = result.get("data")
    if isinstance(data, dict):
        parts.extend(
            str(data.get(key) or "").strip()
            for key in ("error_code", "error_summary", "error")
        )
    return redact_text(
        " | ".join(dict.fromkeys(part for part in parts if part))
    )[:1000]


def get_scheduler() -> AsyncIOScheduler | None:
    return _scheduler


def scheduler_release_hold_path() -> Path:
    """Return the fixed release hold path without reading deployment secrets."""

    configured = str(os.getenv(SCHEDULER_RELEASE_HOLD_ENV, "") or "").strip()
    path = (
        Path(configured)
        if configured
        else Path.home() / ".boyi-deploy" / SCHEDULER_RELEASE_HOLD_NAME
    )
    if not path.is_absolute():
        raise RuntimeError("Scheduler release hold path must be absolute")
    return path


def _scheduler_release_hold_value() -> str | None:
    path = scheduler_release_hold_path()
    try:
        metadata = path.stat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise RuntimeError("Scheduler release hold cannot be inspected") from exc
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > 128:
        raise RuntimeError("Scheduler release hold is not a bounded regular file")
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise RuntimeError("Scheduler release hold cannot be read") from exc


_slot_held = False


def hold_scheduler_for_slot(held: bool) -> None:
    """Per-process only. A candidate must never pause the other running slot."""
    global _slot_held
    _slot_held = held


def scheduler_release_hold_requested() -> bool:
    """Fail closed when the deployment-owned hold marker is present."""

    return _slot_held or _scheduler_release_hold_value() is not None


def scheduler_runtime_status() -> dict[str, Any]:
    scheduler = _scheduler
    state = STATE_STOPPED if scheduler is None else scheduler.state
    state_name = {
        STATE_STOPPED: "stopped",
        STATE_RUNNING: "running",
        STATE_PAUSED: "paused",
    }.get(state, "unknown")
    return {
        "state": state_name,
        "release_hold": scheduler_release_hold_requested(),
        "jobs": len(scheduler.get_jobs()) if scheduler is not None else 0,
    }


def _validated_release_hold(expected_release_sha: str) -> tuple[str, str | None]:
    release_sha = str(expected_release_sha or "").strip().lower()
    if len(release_sha) != 40 or any(char not in "0123456789abcdef" for char in release_sha):
        raise RuntimeError("A canonical release SHA is required to activate the scheduler")
    hold_value = _scheduler_release_hold_value()
    if hold_value is not None and hold_value != release_sha:
        raise RuntimeError("Scheduler release hold does not match the active release")
    return release_sha, hold_value


def begin_scheduler_release_activation(expected_release_sha: str) -> dict[str, Any]:
    """Resume the validated scheduler without consuming its crash-safe marker.

    Marker deletion is deliberately a separate final step.  The caller must
    first confirm both APScheduler and WorkflowRunner are runnable, otherwise
    a process failure between unlink and resume could bypass the release gate
    on the next service start.
    """

    _release_sha, hold_value = _validated_release_hold(expected_release_sha)
    scheduler = _scheduler
    if scheduler is None or scheduler.state == STATE_STOPPED:
        raise RuntimeError("Scheduler is not available for release activation")
    if hold_value is None and scheduler.state == STATE_PAUSED:
        raise RuntimeError("Scheduler is paused without the active release hold")

    if scheduler.state == STATE_PAUSED:
        scheduler.resume()
    if scheduler.state != STATE_RUNNING:
        raise RuntimeError("Scheduler did not enter the running state")
    return scheduler_runtime_status()


def pause_scheduler_for_release() -> dict[str, Any]:
    """Best-effort re-hold used when activation fails before marker commit."""

    scheduler = _scheduler
    if scheduler is None or scheduler.state == STATE_STOPPED:
        raise RuntimeError("Scheduler is not available for release hold")
    if _scheduler_release_hold_value() is None:
        raise RuntimeError("Scheduler release hold is missing")
    if scheduler.state == STATE_RUNNING:
        scheduler.pause()
    if scheduler.state != STATE_PAUSED:
        raise RuntimeError("Scheduler did not enter the paused state")
    return scheduler_runtime_status()


def consume_scheduler_release_hold(expected_release_sha: str) -> dict[str, Any]:
    """Remove the matching marker only after every runtime reports runnable."""

    _release_sha, hold_value = _validated_release_hold(expected_release_sha)
    scheduler = _scheduler
    if scheduler is None or scheduler.state != STATE_RUNNING:
        raise RuntimeError("Scheduler must be running before release hold commit")
    if hold_value is None:
        return scheduler_runtime_status()
    try:
        scheduler_release_hold_path().unlink()
    except OSError as exc:
        raise RuntimeError("Scheduler release hold could not be consumed") from exc
    return scheduler_runtime_status()


def reload_scheduler(
    agent_core,
    *,
    automation_project_invoker: Any | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Serialize every whole-job-set refresh in this Agent process."""

    with _scheduler_reload_lock:
        return _reload_scheduler_locked(
            agent_core,
            automation_project_invoker=automation_project_invoker,
            strict=strict,
        )


def _same_held_jobs(jobs, plan, agent_core, invoker) -> bool:
    """Compare freshly validated rows to the actual callbacks before reusing them."""
    by_id = {job.id: job for job in jobs if job.id not in _FIXED_JOBS}
    if len(by_id) != len(plan) or len({job.id for job in jobs}) != len(jobs):
        return False
    for task, is_startup in plan:
        job = by_id.get(str(task["id"]))
        if is_startup or job is None:
            return False
        binding = getattr(job.func, "release_binding", None)
        owner = _task_automation_owner(task)
        if (not binding or binding[0] is not agent_core or binding[1] is not invoker
                or binding[2] is not job.trigger or binding[3] != repr(job.trigger)
                or job.args or job.kwargs != {AUTOMATION_JOB_OWNER_MARKER: owner}
                or job.executor != "default" or job.max_instances != 1 or job.coalesce is not True
                or job.misfire_grace_time != EXTERNAL_WRITE_MISFIRE_GRACE_SECONDS
                or (not job.pending and job.next_run_time is None)):
            return False
        # Compare the live callback's arguments (including JSON number/boolean types).
        expected = (str(task["tool_name"]), task.get("tool_params") or {}, job.id,
                    str(task["cron_expression"]), _task_configuration_version(task),
                    owner, task["automation_generation"], None)
        if json.dumps(job.func.__defaults__, sort_keys=True) != json.dumps(expected, sort_keys=True):
            return False
    return True


def _reload_scheduler_locked(
    agent_core,
    *,
    automation_project_invoker: Any | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Atomically replace the live registration plan from persisted schedules.

    The read-only plan validation happens before touching the active scheduler.
    If APScheduler rejects any new registration, every prior job is rebuilt with
    its original trigger, options and next run time. The default refresh keeps
    the existing row-by-row quarantine behavior. ``strict=True`` rejects any
    invalid row or registration failure and leaves the complete prior job set
    active.
    """
    global _automation_project_invoker
    if automation_project_invoker is not None:
        _automation_project_invoker = automation_project_invoker
    if _scheduler is None:
        return {"initialized": False, "jobs": 0, "job_ids": []}

    # Validate all rows before touching the live scheduler.
    registration_plan = _scheduled_task_registration_plan(
        agent_core,
        include_startup_tasks=_include_startup_catchup_for_process,
    )
    plan, retired_task_ids, invalid_tasks = registration_plan
    if strict and invalid_tasks:
        _log_invalid_scheduled_tasks(invalid_tasks)
        raise ScheduledTaskReloadError(invalid_tasks)
    jobs = _scheduler.get_jobs()
    if (strict and scheduler_release_hold_requested() and _scheduler.state in (STATE_STOPPED, STATE_PAUSED)
            and _same_held_jobs(jobs, plan, agent_core, _automation_project_invoker)):
        _log_retired_scheduled_tasks(retired_task_ids)
        logger.info("Release scheduler verified unchanged jobs=%d", len(plan))
        return {"initialized": True, "jobs": len(jobs), "job_ids": [job.id for job in jobs],
                "invalid_tasks": []}
    previous_jobs = [_snapshot_scheduler_job(job) for job in jobs]
    desired_job_ids: set[str] = set()
    registration_failures: list[dict[str, str]] = []
    try:
        for task, is_startup in plan:
            task_id = str(task["id"])
            # APScheduler does not apply ``replace_existing`` to a pending job
            # until the scheduler starts. Remove the old id explicitly so a
            # stopped scheduler cannot accumulate duplicate pending jobs.
            existing_job = _scheduler.get_job(task_id)
            if existing_job is not None:
                _scheduler.remove_job(existing_job.id)
            try:
                _register_scheduled_task(
                    task,
                    is_startup=is_startup,
                    agent_core=agent_core,
                    automation_project_invoker=_automation_project_invoker,
                )
            except Exception as exc:
                failed_job = _scheduler.get_job(task_id)
                if failed_job is not None:
                    _scheduler.remove_job(task_id)
                issue = _scheduled_task_issue(task, exc)
                if strict:
                    _log_invalid_scheduled_tasks([issue])
                    raise ScheduledTaskReloadError([issue]) from exc
                registration_failures.append(issue)
                continue
            desired_job_ids.add(task_id)

        for job in list(_scheduler.get_jobs()):
            if job.id not in _FIXED_JOBS and job.id not in desired_job_ids:
                _scheduler.remove_job(job.id)
    except Exception:
        _restore_scheduler_jobs(previous_jobs)
        raise

    _log_retired_scheduled_tasks(retired_task_ids)
    all_invalid_tasks = [*invalid_tasks, *registration_failures]
    _log_invalid_scheduled_tasks(all_invalid_tasks)
    jobs = _scheduler.get_jobs()
    return {
        "initialized": True,
        "jobs": len(jobs),
        "job_ids": [job.id for job in jobs],
        "invalid_tasks": all_invalid_tasks,
        "retired_task_ids": retired_task_ids,
    }


def sync_project_jobs(
    agent_core,
    automation_id: str,
    *,
    automation_project_invoker: Any | None = None,
) -> dict[str, Any]:
    """Align one project's daily jobs with its persisted timer rows.

    Used after a times-only schedule save, where the committed generation and
    configuration version are unchanged: kept times keep their live job (no
    re-registration that could skip an occurrence firing right now), removed
    times lose theirs and new times are registered.  Other projects, fixed
    jobs and startup one-shots are untouched.  Any invalid row fails before a
    change; a registration failure restores this project's previous jobs.
    """

    if (
        type(automation_id) is not str
        or not automation_id
        or automation_id != automation_id.strip()
    ):
        raise ValueError("automation_id must be a non-empty normalized string")
    global _automation_project_invoker
    with _scheduler_reload_lock:
        if automation_project_invoker is not None:
            _automation_project_invoker = automation_project_invoker
        if _scheduler is None:
            return {"initialized": False, "jobs": 0, "job_ids": []}
        if _automation_project_job_is_tombstoned(automation_id):
            return {
                "initialized": True,
                "jobs": 0,
                "job_ids": [],
                "invalid_tasks": [
                    {
                        "task_id": automation_id,
                        "error_code": "PROJECT_SCHEDULER_WITHDRAWN",
                        "error_summary": "automation project scheduler is withdrawn",
                    }
                ],
            }
        plan: dict[str, dict[str, Any]] = {}
        for task in agent_core.memory.list_enabled_scheduled_tasks(
            automation_id=automation_id
        ):
            try:
                if not isinstance(task, dict) or _task_automation_owner(task) != automation_id:
                    raise ValueError("scheduled task does not belong to the project")
                if str(task.get("cron_expression") or "").strip() == "@startup":
                    continue
                _validate_cron_task(task)
            except Exception as exc:
                issue = _scheduled_task_issue(task if isinstance(task, Mapping) else {}, exc)
                _log_invalid_scheduled_tasks([issue])
                raise ScheduledTaskReloadError([issue]) from exc
            plan[str(task["id"])] = task
        owned_cron_jobs = {
            str(job.id): job
            for job in _scheduler.get_jobs()
            if _scheduler_job_owner_marker(job) == ("automation", automation_id)
            and isinstance(job.trigger, CronTrigger)
        }
        stale = [
            _snapshot_scheduler_job(job)
            for job_id, job in sorted(owned_cron_jobs.items())
            if job_id not in plan
        ]
        added: list[str] = []
        try:
            for job in stale:
                _scheduler.remove_job(job["id"])
            for task_id, task in sorted(plan.items()):
                if task_id in owned_cron_jobs:
                    continue
                _register_scheduled_task(
                    task,
                    is_startup=False,
                    agent_core=agent_core,
                    automation_project_invoker=_automation_project_invoker,
                )
                added.append(task_id)
        except Exception:
            for task_id in added:
                if _scheduler.get_job(task_id) is not None:
                    _scheduler.remove_job(task_id)
            for job in stale:
                if _scheduler.get_job(job["id"]) is None:
                    _restore_scheduler_job(job)
            raise
        job_ids = sorted(
            str(job.id)
            for job in _scheduler.get_jobs()
            if _scheduler_job_owner_marker(job) == ("automation", automation_id)
        )
    return {
        "initialized": True,
        "jobs": len(job_ids),
        "job_ids": job_ids,
        "added_job_ids": added,
        "removed_job_ids": [job["id"] for job in stale],
        "invalid_tasks": [],
    }


def _snapshot_scheduler_job(job: Any) -> dict[str, Any]:
    """Capture every APScheduler property required for an exact rollback."""

    return {
        "id": job.id,
        "func": job.func,
        "trigger": job.trigger,
        "args": tuple(job.args),
        "kwargs": dict(job.kwargs),
        "name": job.name,
        "executor": job.executor,
        "misfire_grace_time": job.misfire_grace_time,
        "coalesce": job.coalesce,
        "max_instances": job.max_instances,
        # Pending jobs have not yet had APScheduler compute a next fire time.
        # Preserve that distinction instead of converting it into a paused job.
        "pending": job.pending,
        "next_run_time": getattr(job, "next_run_time", None),
    }


def _restore_scheduler_jobs(jobs: list[dict[str, Any]]) -> None:
    """Restore the pre-reload scheduler state after a failed registration."""

    if _scheduler is None:
        raise RuntimeError("scheduler is not initialized")
    for job in list(_scheduler.get_jobs()):
        _scheduler.remove_job(job.id)
    for job in jobs:
        _restore_scheduler_job(job)


def _restore_scheduler_job(job: Mapping[str, Any]) -> None:
    """Re-add one snapshotted job with its original options and next run."""

    if _scheduler is None:
        raise RuntimeError("scheduler is not initialized")
    restore_options = {
        "args": job["args"],
        "kwargs": job["kwargs"],
        "id": job["id"],
        "name": job["name"],
        "executor": job["executor"],
        "misfire_grace_time": job["misfire_grace_time"],
        "coalesce": job["coalesce"],
        "max_instances": job["max_instances"],
        "replace_existing": True,
    }
    if not job["pending"]:
        restore_options["next_run_time"] = job["next_run_time"]
    _scheduler.add_job(
        job["func"],
        job["trigger"],
        **restore_options,
    )
