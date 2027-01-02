"""Exercise quote connection ownership with the real Broker and a loopback-only HTTP/1.1 peer."""

import asyncio
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest

from agent.automation_plugins import account_http
from agent.automation_plugins.broker import LocalBrokerCapabilityIssuer
from agent.automation_plugins.core_adapter import AccountManagerSessionResolver, RegisteredCoreAutomationBrokerAdapter
from agent.automation_plugins.errors import PluginExecutionError
from agent.automation_plugins.manifest_v2 import AutomationPluginManifestV2
from agent.automation_plugins.service_v2_contract import ServiceV2ProjectContract
from agent.tms_runtime import session_broker


@pytest.fixture
def peer(tmp_path, monkeypatch, request):
    system = getattr(request, "param", "yunda")
    role = system + "_quote"
    operation = "yunda_price" if system == "yunda" else role
    calls, adapters, callbacks = [], [], []
    broker = session_broker.build_session_broker(system + "_fixture", state_dir_override=tmp_path)
    broker._state_store.write_dict(broker._storage_state_path, {"cookies": [], "origins": []})
    fixture = SimpleNamespace(broker=broker, calls=calls, adapters=adapters, abort=False, rotate=False)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            calls.append((self.client_address, self.headers.get("Cookie") == "fixture=ready"))
            if fixture.abort:
                self.connection.shutdown(socket.SHUT_RDWR)
                self.connection.close()
                self.close_connection = True
                return
            if fixture.rotate:
                with broker._lock:
                    broker._bump_state_epoch_locked()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.send_header("Set-Cookie", "fixture=ready; Path=/")
            self.end_headers()
            self.wfile.write(b"{}")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"https://127.0.0.1:{server.server_port}"

    class LoopbackAdapter(session_broker._RonghuiTLSAdapter):
        closed = False

        def send(self, request, **kwargs):
            # Use the HTTPS mount, with a plaintext peer only on this test's loopback port.
            assert request.url.startswith(origin + "/")
            request.url = request.url.replace("https:", "http:", 1)
            adapters.append(self)
            return super().send(request, **kwargs)

        def close(self):
            self.closed = True
            super().close()

    monkeypatch.setattr(session_broker, "_RonghuiTLSAdapter", LoopbackAdapter)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setitem(account_http._COOKIE_ORIGINS, system, origin)
    monkeypatch.setattr(account_http, "get_session_broker", lambda name: broker)
    manager = SimpleNamespace(require_active_binding_descriptor=lambda account_id: {
        "system": system, "account_id": account_id, "session_profile": broker.profile_name,
    })
    monkeypatch.setattr(account_http, "get_account_manager", lambda: manager)
    source = Path(__file__).parents[1] / "service_v2_plugins/quote_prices_v2/manifest.json"
    raw = json.loads(source.read_text())
    manifest = AutomationPluginManifestV2.from_mapping(raw)
    contract = ServiceV2ProjectContract.from_manifest(manifest)
    issuer = LocalBrokerCapabilityIssuer(tmp_path / "unused.sock")
    adapter = RegisteredCoreAutomationBrokerAdapter(
        handlers={("http.request", "*"): lambda ctx, params: account_http.account_http_request(ctx, params, manifest)},
        account_resolver=AccountManagerSessionResolver(manager),
    )

    def grant(*, plugin="quote_prices_v2", ceiling="read"):
        capability = issuer.issue(
            automation_id="example", plugin_version=manifest.version, tool_name="quote", ttl_seconds=60,
            runtime_permissions={**contract.runtime_permissions, "_service_effect_ceiling": ceiling},
            account_roles=raw["account_roles"], resource_roles=(), resource_bindings={},
            account_bindings={role: "chosen"},
            write_attempt_context={"invocation_id": str(uuid4()), "lease_id": str(uuid4()), "plugin_id": plugin},
        )

        def finish():
            issuer.revoke(capability)

        callbacks.append(finish)
        return capability, finish

    def send(capability, *, account="chosen"):
        params = dict(operation="http.request", action="read_json", role=role,
                      arguments={"request": operation, "body": {}})
        issued, _ = issuer.consume(capability, request_id=str(uuid4()), **params)
        current = replace(issued, account_bindings={role: account})
        return asyncio.run(adapter.invoke(grant=current, binding=account, **params))

    fixture.grant, fixture.send = grant, send
    try:
        yield fixture
    finally:
        for close in callbacks:
            close()
        server.shutdown()
        server.server_close()
        thread.join(3)


@pytest.mark.parametrize("peer", ["ronghui", "yunda", "best"], indirect=True)
def test_quote_reuses_one_connection_but_restores_each_cookie_jar_and_releases_pool(peer):
    grant, finish = peer.grant()
    peer.send(grant)
    peer.send(grant)
    peer.broker._state_store.write_dict(peer.broker._storage_state_path, {"cookies": [], "origins": []})
    peer.send(grant)
    assert [ready for _, ready in peer.calls] == [False, True, False]
    assert len({address for address, _ in peer.calls}) == len(set(peer.adapters)) == 1
    assert not peer.adapters[0].closed
    finish()
    assert peer.adapters[0].closed and not peer.broker._read_adapters


def test_disjoint_accounts_grants_and_login_epochs_never_borrow_each_others_pool(peer):
    first, finish_first = peer.grant()
    second, finish_second = peer.grant()
    peer.send(first)
    peer.send(second)
    peer.send(first, account="other")
    with peer.broker._lock:
        peer.broker._bump_state_epoch_locked()
    peer.send(first)
    assert len({address for address, _ in peer.calls}) == len(set(peer.adapters)) == 4
    finish_first()
    assert [a.closed for a in peer.adapters] == [True, False, True, True]
    finish_second()
    assert all(a.closed for a in peer.adapters)


@pytest.mark.parametrize("options", [{"plugin": "other_v2"}, {"ceiling": "external_write"}])
def test_other_invocations_do_not_share_connections(peer, options):
    grant, _ = peer.grant(**options)
    peer.send(grant)
    peer.send(grant)
    assert len(set(peer.adapters)) == 2 and all(a.closed for a in peer.adapters)
    assert not peer.broker._read_adapters


@pytest.mark.parametrize("mode,code", [("abort", "HTTP_REQUEST_FAILED"), ("rotate", "BLOCKED_LOGIN")])
def test_failed_request_or_login_change_is_not_replayed(peer, mode, code):
    grant, finish = peer.grant()
    peer.send(grant)
    setattr(peer, mode, True)
    with pytest.raises(PluginExecutionError) as error:
        peer.send(grant)
    assert error.value.code == code
    assert len(peer.calls) == 2
    finish()
    assert all(a.closed for a in peer.adapters) and not peer.broker._read_adapters
