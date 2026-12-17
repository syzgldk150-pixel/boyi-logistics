"""Bind scheduler projection hooks before reconciling a committed generation."""
from __future__ import annotations

import logging
from contextlib import AsyncExitStack

from agent.release_timing import release_phase
from agent.scheduler import (
    emergency_withdraw_automation_project_jobs, init_scheduler, reload_scheduler,
    scheduler_release_hold_requested, shutdown_scheduler, sync_project_jobs,
)
from shared.async_work import drain_thread

logger = logging.getLogger("agent.scheduler")


async def prepare_scheduler(stack: AsyncExitStack, runtime, project_policy_service, plugin_runtime, *, prewarm=False):
    stack.callback(shutdown_scheduler)
    # Construct a stopped Scheduler and bind its strict projection callbacks
    # before runtime generation recovery. A PENDING_PROJECTION generation may
    # only be acknowledged after the exact Console/Scheduler contribution set
    # has been refreshed; BLOCKED recovery must install its project tombstone
    # before any physical trigger can run.
    release_hold = scheduler_release_hold_requested()
    with release_phase("scheduler_initial"):
        scheduler = init_scheduler(
            runtime,
            automation_project_invoker=project_policy_service,
            include_startup_catchup=False,
        )
    plugin_runtime.service_effect_driver.bind_scheduler_projection_refresher(
        lambda: reload_scheduler(
            runtime,
            automation_project_invoker=project_policy_service,
            strict=True,
        )
    )
    plugin_runtime.service_effect_driver.bind_scheduler_project_emergency_withdrawer(
        emergency_withdraw_automation_project_jobs,
    )
    plugin_runtime.service_effect_driver.bind_scheduler_project_syncer(
        lambda automation_id: sync_project_jobs(
            runtime,
            automation_id,
            automation_project_invoker=project_policy_service,
        )
    )
    with release_phase("startup_reconcile"):
        await drain_thread(plugin_runtime.reconcile)
    with release_phase("startup_health"):
        await drain_thread(plugin_runtime.health)
    default_full_auto = {"changed": 0}
    if not prewarm and scheduler_release_hold_requested():
        with release_phase("default_policies"):
            default_full_auto = await drain_thread(
                project_policy_service.ensure_default_full_auto_policies
            )
    logger.info(
        "Automation project durable full-auto defaults changed=%d",
        default_full_auto.get("changed", 0),
    )
    return scheduler, release_hold
