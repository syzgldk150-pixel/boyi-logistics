"""Production plugin and Direct invocation lifetimes."""
from __future__ import annotations

import logging
import os
from contextlib import AsyncExitStack

from agent.release_timing import release_phase
from agent.automation_plugins.direct_invocation import DirectPluginInvocationService
from agent.automation_plugins.production import build_production_automation_plugin_runtime, production_cursor_secret
from agent.automation_plugins.reviewed_primitives import REVIEWED_HOST_PRIMITIVES
from agent.direct_tool_router import is_reserved_feishu_command_text
from agent.orchestration.result_verifier import ResultVerifier
from agent.phase7_resource_import import repair_missing_fixed_automation_routes
from agent.scheduler import scheduler_release_hold_requested
from agent.tms_runtime.account_manager import get_account_manager
from agent.tool_executor import ToolExecutor
from agent.workflow_resource_store import get_saved_workflow_resource
from plugin_core_adapters import build_production_host_primitive_handler_map
from shared.async_work import drain_thread
from shared.plugin_invocation_repository import PluginInvocationRepository

logger = logging.getLogger("agent.plugins")


async def start_plugins(stack: AsyncExitStack, runtime, repository, release_sha, *, notify_wechat=None, release=None,
                        connection_factory=None):
    with release_phase("fixed_routes"):
        repaired_routes = () if release and release.standby else await drain_thread(
            repair_missing_fixed_automation_routes
        )
    if repaired_routes:
        logger.warning(
            "Missing fixed automation routes repaired count=%d routes=%s",
            len(repaired_routes),
            ",".join(sorted(repaired_routes)),
        )

    tool_executor = ToolExecutor()
    core_catalog = runtime.registry
    account_manager = get_account_manager()
    cursor_secret = production_cursor_secret(os.environ)
    plugin_handlers = build_production_host_primitive_handler_map(
        account_manager=account_manager,
        cursor_secret=cursor_secret,
        allowed_action_keys=REVIEWED_HOST_PRIMITIVES,
        connection_factory=connection_factory,
        notify_wechat=notify_wechat,
    )
    with release_phase("build_plugins"):
        plugin_runtime = await drain_thread(
            build_production_automation_plugin_runtime,
            orchestration_repository=repository,
            core_catalog=core_catalog,
            core_executor=tool_executor,
            account_manager=account_manager,
            broker_handlers=plugin_handlers,
            runtime_release_sha=release_sha,
            candidate_preflight=bool(release and release.standby),
            environ=os.environ,
            release_hold_provider=scheduler_release_hold_requested,
            reserved_feishu_command=is_reserved_feishu_command_text,
            **({"resource_provider": release.workflow_resource} if release else {}),
        )
    # A sandbox check can fail after the broker has already started.
    stack.push_async_callback(plugin_runtime.stop)
    with release_phase("broker_sandbox"):
        await plugin_runtime.start()
    if release and release.standby:
        plugin_runtime.runtime_repository.verify_scheduler_only = True
    runtime.configure_tool_catalog(plugin_runtime.composite_catalog)
    return plugin_runtime, account_manager


async def start_direct(stack: AsyncExitStack, calls: AsyncExitStack, repository, plugin_runtime, account_manager, lease, *, recover=True):
    direct_invocations = DirectPluginInvocationService(
        PluginInvocationRepository(repository),
        plugin_runtime.execution_router,
        ResultVerifier(plugin_runtime.runtime_repository),
        release_hold_provider=scheduler_release_hold_requested,
        saved_resource_provider=get_saved_workflow_resource,
        account_validator=account_manager.require_active_binding_descriptor,
    )
    calls.push_async_callback(direct_invocations.stop)
    if recover:
        await drain_thread(lease.check)
        await direct_invocations.startup()
    else:
        direct_invocations.set_release_frozen(True)
    account_manager.set_credentials_change_guard(direct_invocations.begin_credentials_change)
    stack.callback(account_manager.set_credentials_change_guard, None)
    return direct_invocations
