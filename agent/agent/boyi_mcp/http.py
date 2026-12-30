"""Private, opt-in MCP ingress. No credentials from this channel reach Direct."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from starlette.datastructures import Headers
from starlette.responses import Response

from shared.async_work import drain_thread
from agent.boyi_mcp.client_controls import eligible

_PRIVATE = ipaddress.ip_network("100.64.0.0/10")
_OPERATIONS = frozenset({"tracking_query", "receipts-query", "waybill-photos", "platform-waybill-print"})


@dataclass(frozen=True)
class Grant:
    client_id: str
    peer: str
    account_id: int
    person_id: str
    tools: frozenset[str]
    platforms: frozenset[str]
    expires: datetime
    projects: tuple = ()


def _selection(items, choices):
    if not isinstance(items, list) or not items or not set(items) <= choices or len(set(items)) != len(items):
        raise ValueError
    return frozenset(items)


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError
    return dict(pairs)


def parse_grants(raw: str) -> dict[str, Grant]:
    """Consume only injected digests and scope data, never plaintext client secrets."""
    from agent.boyi_mcp import batch, extended, plugin_gate
    from agent.boyi_mcp.server import LIVE, OFFLINE, PLATFORMS, STATION

    try:
        clients = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(clients, list) or not clients:
            raise ValueError
        result = {}
        names = set()
        for item in clients:
            if set(item) - {"projects"} != {"client_id", "peer", "account_id", "person_id", "tools", "platforms",
                             "expires", "sha256"}:
                raise ValueError
            name, digest, user, person = (item[k] for k in ("client_id", "sha256", "account_id", "person_id"))
            expires = datetime.fromisoformat(item["expires"].removesuffix("Z") +
                                             ("+00:00" if item["expires"].endswith("Z") else ""))
            peer = ipaddress.ip_address(item["peer"])
            if (not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", name) or name in names
                    or not re.fullmatch(r"[a-f0-9]{64}", digest) or digest in result
                    or type(user) is not int or user < 1 or str(UUID(person)) != person
                    or expires.tzinfo is None or peer not in _PRIVATE or str(peer) != item["peer"]):
                raise ValueError
            chosen = _selection(item["tools"], OFFLINE | LIVE | STATION | batch.NAMES | extended.NAMES)
            platforms = _selection(item["platforms"], PLATFORMS)
            projects = plugin_gate.parse_bindings(item.get("projects", []))
            extended.validate_grant(chosen, platforms, projects)
            if chosen & STATION and "ronghui" not in platforms:
                raise ValueError
            if any(not batch.requires(name) <= chosen for name in chosen & batch.NAMES):
                raise ValueError
            for write, read in batch.WRITE_STATUS.items():
                if write in chosen and read not in chosen:
                    raise ValueError
            names.add(name)
            result[digest] = Grant(name, str(peer), user, person, chosen, platforms, expires, projects)
        return result
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        raise ValueError("博益 MCP 客户端授权配置无效。") from None


@dataclass(frozen=True)
class ReadOnlyBusiness:
    """Last server-side boundary, even if the protocol adapter changes later."""
    service: Any
    service_queries: bool = False

    async def invoke(self, operation, params, **kwargs):
        permitted = _OPERATIONS
        if self.service_queries:
            from agent.boyi_mcp import after_sales, site_lookup
            permitted = after_sales.OPERATIONS
            if operation == site_lookup.OPERATION and site_lookup.permitted(params):
                permitted = {site_lookup.OPERATION}
        if operation not in permitted:
            raise PermissionError("MCP 只允许指定的运输查询。")
        return await self.service.invoke(operation, params, **kwargs)


@dataclass(frozen=True)
class ReportReads:
    """Project approved reports only. The client never supplies a Direct operation or session."""
    service: Any
    grant: Grant

    async def invoke(self, operation, params, **kwargs):
        from agent.boyi_mcp import prepayment, reports

        valid = ((operation == prepayment.OPERATION and prepayment.NAME in self.grant.tools
                  and prepayment.permitted(params))
                 or (operation == reports.OPERATION and reports.permitted(params, self.grant.tools)))
        if not valid or params["platform"] not in self.grant.platforms:
            raise PermissionError("该客户端未获本次报表授权。")
        return await self.service.invoke(operation, params, **kwargs)


@dataclass(frozen=True)
class PrivateEndpoint:
    host: str
    grants: dict[str, Grant] = field(repr=False)
    identities: Any
    business: ReadOnlyBusiness
    waybill_connection: Any
    invocations: Any = None
    connection_factory: Any = None
    label_printer_revision: str = ""
    label_source_account: str = ""
    receipt_archive_store: Any = field(default=None, repr=False)
    plugin_policy: Any = field(default=None, repr=False)
    day_sources: Any = field(default=None, repr=False)
    client_controls: Any = field(default=None, repr=False)

    async def __call__(self, scope, receive, send):
        from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
        from mcp.server.transport_security import TransportSecuritySettings
        from agent.boyi_mcp.server import LiveReads, Station, build_server
        from agent.boyi_mcp import after_sales, order_draft, plugin_gate, prepayment, reports as page_reports, site_lookup

        headers = Headers(scope=scope)
        peer = (scope.get("client") or ("",))[0]
        if (scope["method"] != "POST" or scope.get("query_string") or "origin" in headers
                or headers.getlist("host") != [self.host] or scope.get("scheme") != "https"):
            return await Response(status_code=405 if scope["method"] != "POST" else 403)(scope, receive, send)
        supplied = headers.getlist("authorization")
        auth = re.fullmatch(r"Bearer ([A-Za-z0-9._~-]{43,256})", supplied[0]) if len(supplied) == 1 else None
        grant = self.grants.get(hashlib.sha256(auth[1].encode("ascii")).hexdigest()) if auth else None
        if (not grant or peer != grant.peer or grant.expires <= datetime.now(timezone.utc)):
            return await Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})(scope, receive, send)

        async def refresh_access():
            if self.client_controls is not None and not await drain_thread(self.client_controls.permits, grant.client_id):
                return None
            access = await drain_thread(self.identities.account, grant.account_id)
            return access if eligible(grant, access) else None

        try:
            access = await refresh_access()
        except Exception:
            return await Response(status_code=503)(scope, receive, send)
        if not access:
            return await Response(status_code=403)(scope, receive, send)

        # No Console session or admin signing authority. Delegate only the
        # minimum reader role of the verified admin_users account, never super_admin.
        principal = {"actor_id": str(grant.account_id), "roles": ["admin"],
                     "authenticated_by": "mcp_client", "actor_type": "mcp"}
        case_business = (ReadOnlyBusiness(self.business.service, service_queries=True)
                         if grant.tools & (after_sales.NAMES | {site_lookup.NAME}) else None)
        plugins, tools = None, grant.tools
        if self.plugin_policy and grant.projects:
            plugins = plugin_gate.Bridge(self.plugin_policy, grant, self.client_controls)
            tools = await drain_thread(plugins.visible_tools)
        inbox = None
        if tools & order_draft.NAMES and callable(getattr(self.identities, "cursor", None)):
            from agent.waybill_order.store import Orders

            inbox = order_draft.Inbox(Orders(self.identities.cursor), grant.client_id, grant.account_id, grant.person_id)
        reports = ReportReads(self.business.service, grant) if tools & (page_reports.NAMES | {prepayment.NAME}) else None
        server = build_server(client_id=grant.client_id, tools=tools, platforms=grant.platforms,
                              live=LiveReads(self.business, principal, self.waybill_connection, refresh_access, case_business, reports),
                              station=Station(access, self.invocations, self.connection_factory,
                                              self.label_printer_revision, self.label_source_account,
                                              self.receipt_archive_store, plugins, self.day_sources, inbox))
        manager = StreamableHTTPSessionManager(
            server, stateless=True, json_response=True, max_request_body_size=128 * 1024,
            security_settings=TransportSecuritySettings(allowed_hosts=[self.host]),
        )
        clean = {**scope, "headers": [(k, v) for k, v in scope["headers"] if k.lower() in {
            b"host", b"accept", b"content-type", b"content-length", b"mcp-protocol-version",
        }]}
        async with manager.run():
            await manager.handle_request(clean, receive, send)


def configure(*, host: str, clients: str, identities, business, waybill_connection,
              invocations=None, connection_factory=None, label_printer_revision="", label_source_account="",
              receipt_archive_store=None, plugin_policy=None, day_sources=None, client_controls=None):
    if not host and not clients:
        return None
    try:
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,251}[a-z0-9](?::[0-9]{1,5})?", host):
            raise ValueError
        return PrivateEndpoint(host, parse_grants(clients), identities, ReadOnlyBusiness(business), waybill_connection,
                               invocations, connection_factory, label_printer_revision, label_source_account,
                               receipt_archive_store, plugin_policy, day_sources, client_controls)
    except (ImportError, ValueError):
        logging.getLogger(__name__).error("博益 MCP 授权配置或依赖无效，私网入口已关闭。")
        return None



class PrivateMCP:
    """Only the exact /mcp route is owned here. Slot admission wraps this layer."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] != "/mcp":
            return await self.app(scope, receive, send)
        endpoint = getattr(scope["app"].state, "boyi_mcp", None)
        if endpoint is None:
            return await Response(status_code=404)(scope, receive, send)
        return await endpoint(scope, receive, send)
