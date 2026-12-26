"""A private client can invoke only a pinned, reviewed V2 operation.

Use an existing contribution contract, never a Console session. The audit
subject, idempotency namespace and live permission gates are MCP-specific.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import re
from uuid import uuid4
from zoneinfo import ZoneInfo

from agent.boyi_mcp import ToolProblem
from agent.orchestration.models import Actor, ActorType, OrchestrationError
from agent.tms_runtime.direct_execution import call_blocking
from shared.automation_project_authorization import AutomationEntrypoint, canonical_sha256
from shared.identity_permissions import AGENT, CONSOLE

QUOTE = "quote_prices_v2"
SCAN = "sync_scan_codes_v2"
DESK = "transport_desk_v2"


@dataclass(frozen=True)
class Route:
    plugin: str
    contribution: str
    service: str
    operation: str
    effect: str

    @property
    def write(self):
        return self.effect == "external_write"


# No general tool name, effect or plugin supplied by an MCP argument.
QUOTING = Route(QUOTE, "quote", "quote", "quote", "read")
PREVIEW = Route(SCAN, "execute_console", "scan_codes", "preview", "read")
DISPATCH = Route(SCAN, "execute_console", "scan_codes", "execute", "external_write")
PLANNING = Route(DESK, "review", "desk", "review", "read")
_ROUTES = (QUOTING, PREVIEW, DISPATCH, PLANNING)


@dataclass(frozen=True)
class Binding:
    plugin: str
    instance: str
    packages: frozenset[str]


def parse_bindings(raw):
    if not isinstance(raw, list) or len(raw) > len(_ROUTES):
        raise ValueError
    result = []
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"plugin", "instance", "packages"}:
            raise ValueError
        plugin, instance, packages = (item[k] for k in ("plugin", "instance", "packages"))
        if (not isinstance(plugin, str) or not isinstance(instance, str)
                or plugin not in {route.plugin for route in _ROUTES}
                or not re.fullmatch(r"[a-zA-Z0-9_.:@-]{1,128}", instance)
                or any(b.instance == instance or b.plugin == plugin for b in result)
                or not isinstance(packages, list) or not 1 <= len(packages) <= 4
                or not all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in packages)
                or len(set(packages)) != len(packages)):
            raise ValueError
        result.append(Binding(plugin, instance, frozenset(packages)))
    return tuple(result)


def allowed(access, route):
    if not access or not access.active or not access.person_id or route not in _ROUTES:
        return False
    operator, admin = access.for_channel(AGENT), access.for_channel(CONSOLE)
    return bool(operator.allows("business.query") and operator.allows("plugins.execute")
                and admin.allows("plugins.execute")
                and (not route.write or operator.agent_level("plugins.execute") == "direct"))


def _check(value):
    if not value:
        raise OrchestrationError("MCP_PROJECT_DENIED", "当前私网授权不允许调用此插件或插件配置已变化。")


def subject(grant):
    return "mcp:" + canonical_sha256([grant.client_id, grant.account_id, grant.person_id])


@dataclass(frozen=True, kw_only=True)
class PluginActor(Actor):
    grant: object
    route: Route
    binding: Binding
    controls: object = field(default=None, repr=False, compare=False)

    def check_call(self, source, instance, contribution, preview, selection):
        from agent.boyi_mcp.extended import PLUGIN_ROUTES
        _check(any(PLUGIN_ROUTES.get(tool) == self.route for tool in self.grant.tools)
               and self.actor_type is ActorType.MCP_CLIENT and self.authenticated_by == "mcp_client"
               and self.channel == AGENT and self.roles == ("admin",) and self.actor_id == subject(self.grant)
               and source is AutomationEntrypoint.CONSOLE and self.route in _ROUTES
               and self.binding in self.grant.projects and self.binding.instance == instance
               and self.route.plugin == self.binding.plugin and self.route.contribution == contribution
               and (preview is not None) == (self.route == DISPATCH) and selection is None)

    def check_identity(self, service):
        gate = self.grant
        _check(gate.expires > datetime.now(timezone.utc)
               and (self.controls is None or self.controls.permits(gate.client_id)))
        access = service.identity_access.account(gate.account_id)
        _check(allowed(access, self.route) and access.person_id == gate.person_id)

    def check_access(self, service, entry):
        _check(binding_state(self.binding, entry) == "matched")
        self.check_identity(service)

    def check_reservation(self, uow, arguments):
        """Called within the project admission lock, before consuming a new preview."""
        if self.route != DISPATCH:
            return
        binding = arguments["_scan_preview_binding"]
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        _check(binding["target_date"] == now.date().isoformat()
               and datetime.fromisoformat(binding["observed_at"]) <= now < datetime.fromisoformat(binding["expires_at"])
               and binding["selection_count"] > 0)
        # A new preview cannot undo an uncertain submission. A day with known,
        # verified outcomes may gain new candidates. The native connector then
        # checks every item against already-sent scans before sending anything.
        with uow.automation_plugins.cursor() as cursor:
            cursor.execute("""
                SELECT invocation_id FROM automation_plugin_invocations
                 WHERE automation_id=%s AND plugin_id=%s AND preview_invocation_id IS NOT NULL
                   AND JSON_UNQUOTE(JSON_EXTRACT(arguments_json,'$._scan_preview_binding.target_date'))=%s
                   AND (status IN ('STARTING','RUNNING','CANCELLING','WRITE_OUTCOME_UNKNOWN')
                     OR (status='COMPLETED' AND (
                          COALESCE(JSON_UNQUOTE(JSON_EXTRACT(result_json,'$.meta.write_outcome')),'')<>'WRITE_VERIFIED'
                          OR JSON_UNQUOTE(JSON_EXTRACT(arguments_json,'$._scan_preview_binding.selection_sha256'))=%s))
                     OR (status IN ('FAILED','CANCELLED') AND
                         COALESCE(JSON_UNQUOTE(JSON_EXTRACT(result_json,'$.meta.write_outcome')),'')<>'NOT_APPLIED'))
                 LIMIT 1 FOR UPDATE
            """, (self.binding.instance, SCAN, binding["target_date"], binding["selection_sha256"]))
            _check(not cursor.fetchone())

    def check_effect(self, capability, arguments):
        route = self.route
        _check(capability.get("operation_type") == route.effect
               and capability.get("operation") == route.operation
               and capability.get("service") == f"plugin.{route.plugin}.{route.service}@1"
               and capability.get("_service_contribution_id") == route.contribution)
        if route.plugin == SCAN:
            _check(arguments.get("dry_run") is (route == PREVIEW)
                   and ("_scan_preview_binding" in arguments) == route.write)


def binding_state(binding, entry):
    """The same test governs live discovery, admission and the administrator's view."""
    if entry is None:
        return "missing"
    if entry.automation_id != binding.instance or entry.plugin_id != binding.plugin:
        return "mismatch"
    if entry.runtime_model != "SERVICE_V2":
        return "unsupported"
    if not entry.enabled:
        return "disabled"
    if not entry.configured:
        return "unconfigured"
    if entry.package_sha256 not in binding.packages:
        return "package_changed"
    # The catalog's desired package can differ from the executable generation
    # while a hot upgrade is preparing. Never authorize one using the other.
    current = entry.committed_snapshot
    if (current is None or entry.state != "ENABLED" or entry.reconcile_state != "STABLE"
            or type(entry.committed_generation) is not int or entry.committed_generation < 1
            or current.generation != entry.committed_generation or entry.target_generation != current.generation
            or current.automation_id != binding.instance or current.plugin_id != binding.plugin
            or current.runtime_model != "SERVICE_V2" or current.plugin_version != entry.installed_version
            or current.package_sha256 != entry.package_sha256
            or current.project_config_sha256 != entry.project_config_sha256
            or current.account_bindings_sha256 != entry.account_bindings_sha256
            or current.resource_bindings_sha256 != entry.resource_bindings_sha256):
        return "switching"
    # For Service V2 the stored IDs are contributions (e.g. execute_console),
    # not the channel "console". Require both configured and committed routes.
    required = {route.contribution for route in _ROUTES if route.plugin == binding.plugin}
    if not required or not required.issubset(current.enabled_entrypoints) or not required.issubset(
            entry.current_enabled_entrypoints):
        return "entrypoint_disabled"
    return "matched"


def project_checks(policy, bindings, *, entries=None):
    """Per-request lookup only. Do not expose package material, grant digests or platform accounts."""
    if entries is None:
        entries = {}
    for binding in bindings:
        instance = binding.instance
        try:
            if instance not in entries:
                entries[instance] = policy._plugin_catalog.get(instance)
            state = binding_state(binding, entries[instance])
        except Exception:
            # Only the affected binding is unavailable. Discovery never executes a plugin.
            state = "unavailable"
        yield {"plugin": binding.plugin, "instance": instance, "state": state}


@dataclass(frozen=True)
class Bridge:
    policy: object
    grant: object
    controls: object = field(default=None, repr=False, compare=False)

    def visible_tools(self):
        """One live lookup per configured plugin on each stateless private request."""
        from agent.boyi_mcp import dispatch_scan, extended, order_watch, service_ack, service_pickup
        history = {dispatch_scan.STATUS, order_watch.LIST, order_watch.STATUS, order_watch.CANCEL,
                   service_ack.STATUS, service_pickup.STATUS}
        active = {item["plugin"] for item in project_checks(self.policy, self.grant.projects)
                  if item["state"] == "matched"}
        return frozenset(name for name in self.grant.tools
                         if name in history or name not in extended.PLUGIN_ROUTES
                         or extended.PLUGIN_ROUTES[name].plugin in active)

    def binding(self, route):
        return next((p for p in self.grant.projects if p.plugin == route.plugin), None)

    def _actor(self, route):
        binding = self.binding(route)
        _check(binding)
        # Same minimum verified admin_users role as the query adapter. This is
        # not a signed Console actor and cannot authorize an interactive override.
        return PluginActor(ActorType.MCP_CLIENT, subject(self.grant), roles=("admin",), authenticated_by="mcp_client",
                           channel=AGENT, grant=self.grant, binding=binding, route=route, controls=self.controls)

    def _resolve(self, actor):
        entry = self.policy._plugin_catalog.require(actor.binding.instance)
        actor.check_access(self.policy, entry)
        return entry.committed_generation, entry.project_config_version

    async def invoke(self, route, *, inputs=None, preview=None, request_id=None, timeout=90):
        try:
            actor = self._actor(route)
            generation, version = await call_blocking(self._resolve, actor, timeout_sec=10)
            return await self.policy.invoke_trusted_and_wait(
                actor.binding.instance, actor=actor, entrypoint=AutomationEntrypoint.CONSOLE,
                contribution_id=route.contribution, request_id=request_id or str(uuid4()),
                trusted_context={"dynamic_inputs": inputs or {}},
                expected_automation_generation=generation,
                expected_project_configuration_version=version, preview_invocation_id=preview,
                require_full_auto=route.write, timeout_seconds=timeout,
            )
        except OrchestrationError as exc:
            if exc.code in {"MCP_PROJECT_DENIED", "PROJECT_PERMISSION_REQUIRED", "IDENTITY_PERMISSION_DENIED",
                            "PROJECT_INVOCATION_STALE", "PROJECT_ENTRYPOINT_DISABLED", "PREVIEW_STALE",
                            "PREVIEW_EXPIRED", "PREVIEW_INVALID", "OPERATION_DISABLED", "RELEASE_HELD"}:
                raise ToolProblem("插件授权、有效版本、预览或执行条件已变化，请重新核对，未发起新操作。") from None
            raise

    async def record(self, route, invocation_id):
        """Read an invocation belonging to this exact identity and instance only."""
        actor = self._actor(route)
        actor.check_call(AutomationEntrypoint.CONSOLE, actor.binding.instance, route.contribution,
                         invocation_id if route == DISPATCH else None, None)
        # History remains readable if the live ZIP is removed after submission.
        # A new write still must pass _resolve and the admission transaction.
        if route == PREVIEW:
            await call_blocking(actor.check_identity, self.policy, timeout_sec=10)
        else:
            await call_blocking(self._resolve, actor, timeout_sec=10)
        row = await call_blocking(self.policy.direct_invocations.repository.get, invocation_id, timeout_sec=10)
        if (not row or row.get("source") != "mcp" or row.get("actor_id") != actor.actor_id
                or row.get("plugin_id") != route.plugin or row.get("automation_id") != actor.binding.instance
                or row.get("invocation_id") != invocation_id
                or row.get("operation") != f"automation.{actor.binding.instance}.run"
                or row.get("invocation_json", {}).get("contract_id") != route.contribution):
            raise ToolProblem("未找到当前客户端在指定实例的执行记录。")
        return row
