"""Automation projects, plugin lifecycle and business-account routes."""

from __future__ import annotations

import re
from typing import Any

from console.services.page_tools import Get, Post

_FLOW_ROUTE = re.compile(r"/automations/([^/]+)/flow(|/data|/ai-edit|/dry-run|/save)")


def _automation_open_task_id(app: Any, query: dict[str, list[str]]) -> str | None:
    """Accept one canonical project deep-link, never a task-id fallback."""

    values = query.get("open_task")
    if not isinstance(values, list) or len(values) != 1:
        return None
    value = values[0]
    return app._automation_project_id(value) or None


def _automation_project_route(path: str) -> tuple[str, str] | None:
    prefix = "/automations/projects/"
    if not path.startswith(prefix):
        return None
    automation_id, separator, suffix = path[len(prefix) :].partition("/")
    if not separator or not automation_id or not suffix:
        return None
    return automation_id, f"/{suffix}"


def _automation_plugin_route(path: str) -> tuple[str, str] | None:
    prefix = "/automations/plugins/"
    if not path.startswith(prefix):
        return None
    remainder = path[len(prefix) :]
    if remainder == "install":
        return "", "install"
    automation_id, separator, action = remainder.partition("/")
    if not separator or not automation_id or not action or "/" in action:
        return None
    return automation_id, action


def _automation_extension_route(path: str) -> str | None:
    prefix = "/automations/extensions/"
    if not path.startswith(prefix):
        return None
    action = path[len(prefix) :]
    return action if action in {"inspect", "install"} else None


def _automation_plugin_settings_asset_route(path: str) -> tuple[str, str] | None:
    prefix = "/automations/"
    marker = "/settings/assets/"
    if not path.startswith(prefix) or marker not in path:
        return None
    automation_id, separator, asset_path = path[len(prefix) :].partition(marker)
    if not separator or not automation_id or "/" in automation_id or not asset_path:
        return None
    return automation_id, asset_path


def handle_get(app: Any, handler: Any, path: str, _raw_path: str, query: dict[str, list[str]]) -> bool:
    if path in {"/automations", "/workspaces/automations"}:
        Get.render_automations(app,
            handler,
            query,
            open_task_id=_automation_open_task_id(app, query),
        )
        return True
    if path.startswith("/automation-accounts/") and path.endswith("/status"):
        Get.automation_account_status_get(app, handler, path, query)
        return True
    if path == "/automation-accounts/statuses":
        Get.automation_accounts_statuses_get(app, handler, query)
        return True
    if path == "/automation-accounts":
        Get.render_automation_accounts(app, handler, query)
        return True
    if path == "/automations/tasks/output":
        Get.automation_task_output(app, handler, query)
        return True
    settings_asset_route = _automation_plugin_settings_asset_route(path)
    if settings_asset_route:
        Get.automation_plugin_settings_asset(app,
            handler,
            settings_asset_route[0],
            settings_asset_route[1],
        )
        return True
    flow_match = _FLOW_ROUTE.fullmatch(path)
    if flow_match:
        if flow_match.group(2) == "":
            Get.render_automation_plugin_flow(app, handler, flow_match.group(1))
            return True
        if flow_match.group(2) == "/data":
            Get.automation_plugin_flow_data(app, handler, flow_match.group(1))
            return True
    if path.startswith("/automations/") and path.endswith("/settings"):
        automation_id = path[len("/automations/") : -len("/settings")].strip("/")
        if automation_id and "/" not in automation_id:
            Get.render_automation_plugin_settings(app, handler, automation_id, query)
            return True
    project_route = _automation_project_route(path)
    if project_route and project_route[1] == "/invocations":
        Get.automation_invocations_get(app, handler, project_route[0])
        return True
    return False


def handle_post(app: Any, handler: Any, path: str, _raw_path: str, _query: dict[str, list[str]]) -> bool:
    flow_match = _FLOW_ROUTE.fullmatch(path)
    if flow_match and flow_match.group(2) in {"/ai-edit", "/dry-run", "/save"}:
        Post.automation_plugin_flow_action(app, handler, flow_match.group(1), flow_match.group(2)[1:])
        return True
    extension_action = _automation_extension_route(path)
    if extension_action == "inspect":
        Post.automation_plugin_package_upload(app, handler, inspect_only=True, module=(_query.get("module") or [None])[0])
        return True
    if extension_action == "install":
        Post.automation_plugin_package_upload(app, handler, module=(_query.get("module") or [None])[0])
        return True
    if path.startswith("/automation-accounts/") and Post.automation_account_post(app, handler, path):
        return True
    if path == "/automations/tasks/run-now":
        Post.automation_task_run_now(app, handler)
        return True
    if path == "/automations/tasks/confirm-scan-preview":
        Post.scan_preview_confirmation(app, handler)
        return True
    if path == "/automations/tasks/selection-preview":
        Post.selection_preview_start(app, handler)
        return True
    if path == "/automations/tasks/confirm-selection-preview":
        Post.selection_preview_confirmation(app, handler)
        return True
    if path == "/automations/tasks/cancel":
        Post.automation_task_cancel(app, handler)
        return True
    plugin_route = _automation_plugin_route(path)
    if plugin_route and plugin_route[1] == "install":
        Post.automation_plugin_package_upload(app, handler)
        return True
    if plugin_route and plugin_route[1] == "upgrade":
        Post.automation_plugin_package_upload(app,
            handler,
            automation_id=plugin_route[0],
        )
        return True
    if plugin_route and plugin_route[1] in {"enable", "disable", "uninstall"}:
        Post.automation_plugin_instance_action(app,
            handler,
            plugin_route[0],
            plugin_route[1],
        )
        return True
    if plugin_route and plugin_route[1] == "configuration":
        Post.automation_plugin_configuration_save(app, handler, plugin_route[0])
        return True
    if plugin_route and plugin_route[1] == "schedule":
        Post.automation_plugin_schedule_save(app, handler, plugin_route[0])
        return True
    if path.startswith("/automations/") and path.endswith("/settings/bridge"):
        automation_id = path[len("/automations/") : -len("/settings/bridge")].strip("/")
        if automation_id and "/" not in automation_id:
            Post.automation_plugin_settings_bridge(app, handler, automation_id)
            return True
    return False
