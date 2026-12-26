"""Resolve signed V2 Console mounts against the active process generation."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from functools import partial
import json
from urllib.parse import urlencode

from agent.identity_access import require_project_access
from agent.orchestration.models import Actor, ActorType, OrchestrationError
from shared.automation_project_authorization import AutomationEntrypoint, canonical_sha256
from shared.page_extensions import HANDLE, PAGE_PATHS, checked_inputs

_LIST_SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}
_OPEN_SCHEMA = {
    "type": "object", "required": ["handle", "inputs"], "additionalProperties": False,
    "properties": {
        "handle": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
        "inputs": {"type": "object", "maxProperties": 2,
                   "additionalProperties": {"type": "string", "maxLength": 32}},
    },
}


def _success(data):
    return {"ok": True, "data": data, "error": None}


def _failure(code, message):
    return {"ok": False, "data": None, "error": {"code": code, "message": message}}


def _project(policy, registry, actor, page):
    """Re-resolve on every read/open. No process-lifetime mount or permission cache."""
    policy._require_console_admin(actor)
    for record in registry.active_snapshot(contribution_kind="console"):
        mount = record.get("mount")
        if not isinstance(mount, Mapping) or mount.get("page") != page:
            continue
        instance = record["automation_id"]
        try:
            require_project_access(policy, actor, instance, entrypoint="console")
            entry = policy._plugin_catalog.require(instance)
        except OrchestrationError as exc:
            if exc.code == "IDENTITY_PERMISSION_DENIED":
                continue
            raise
        if (not entry.enabled or not entry.configured or entry.committed_generation != record["generation"]
                or record["contribution_id"] not in entry.current_enabled_entrypoints):
            continue
        declaration = next((item for item in entry.contributions.get("console", ())
                            if item["id"] == record["contribution_id"]), None)
        if (declaration is None or declaration.get("mount") != mount
                or declaration.get("operation") != record["operation"]
                or declaration.get("service") != record["service"]):
            continue
        handle = canonical_sha256({
            "page": page, "instance": instance, "generation": record["generation"],
            "entry": record["contribution_id"], "configuration": entry.project_config_version,
            "package": entry.package_sha256,
        })
        public = {"handle": handle, "title": str(record["title"])[:120],
                  "kind": mount["kind"], "view": mount["view"]}
        yield public, record, entry.project_config_version


class PageExtensionHost:
    def __init__(self, *, policy, registry, status_reader=None):
        self.policy = policy
        self.registry = registry
        self.status_reader = status_reader

    def register(self, business):
        for page in PAGE_PATHS:
            for action, schema in (("list", _LIST_SCHEMA), ("open", _OPEN_SCHEMA)):
                business.register_call(
                    f"page-{action}-{page}", partial(self.dispatch, page, action), schema=schema, read_only=True,
                )

    async def dispatch(self, page, action, params, principal, request_id, timeout_sec):
        # Middleware authenticates the signed page-specific path. The project
        # and exact active generation are checked independently below.
        actor = Actor(ActorType.CONSOLE_ADMIN, principal["actor_id"], roles=tuple(principal["roles"]),
                      authenticated_by=principal.get("authenticated_by", ""))
        try:
            rows = await asyncio.to_thread(lambda: list(_project(self.policy, self.registry, actor, page)))
            if action == "list":
                result = {"items": [public for public, _, _ in rows]}
                if self.status_reader and any(item["view"] == "warehouse" for item in result["items"]):
                    try:
                        result["sync"] = await asyncio.to_thread(self.status_reader)
                    except Exception:
                        result["sync"] = None  # Never mask a missing table or an offline store as zero events.
                return _success(result)
            matches = [row for row in rows if row[0]["handle"] == params.get("handle")]
            if len(matches) != 1 or not HANDLE.fullmatch(params["handle"]):
                return _failure("PAGE_EXTENSION_STALE", "插件已停用、更新或无权执行，请刷新页面。")
            public, record, config_version = matches[0]
            inputs = checked_inputs(public["view"], params["inputs"])
            if public["view"] == "automation":
                # Write/preflight and parameter forms use their existing
                # authenticated preview, confirmation and readback flow.
                return _success({"view": "automation", "location": "/automations?" + urlencode({
                    "open_task": record["automation_id"],
                })})
            completed = await self.policy.invoke_trusted_and_wait(
                record["automation_id"], actor=actor, request_id=request_id, entrypoint=AutomationEntrypoint.CONSOLE,
                contribution_id=record["contribution_id"], expected_automation_generation=record["generation"],
                expected_project_configuration_version=config_version,
                trusted_context={"dynamic_inputs": inputs},
                idempotency_key=canonical_sha256([public["handle"], actor.actor_id, request_id]),
                timeout_seconds=min(timeout_sec, 45),
            )
            if completed.get("running"):
                await self.policy.direct_invocations.cancel(completed["invocation_id"])
                return _failure("PAGE_EXTENSION_TIMEOUT", "插件查询超时，请稍后重新查看。")
            summary = completed.get("result")
            if (completed.get("status") != "COMPLETED" or not isinstance(summary, Mapping)
                    or summary.get("status") != "SUCCESS" or summary.get("error") is not None
                    or not isinstance(summary.get("data"), Mapping)):
                return _failure("PAGE_EXTENSION_FAILED", "插件执行失败，请在自动化中查看运行记录。")
            data = dict(summary["data"])
            if len(json.dumps(data, ensure_ascii=False, allow_nan=False).encode()) > 512 * 1024:
                return _failure("PAGE_EXTENSION_LIMIT", "本次结果过大，请缩小查询范围。")
            return _success({"view": public["view"], "data": data})
        except (TypeError, KeyError, ValueError):
            return _failure("PAGE_EXTENSION_INPUT", "插件输入无效，请核对查询条件。")
        except OrchestrationError as exc:
            return _failure(exc.code, "插件权限、版本或配置已变化，请刷新页面。")
