"""Exercise station settings, the signed management route and durable request identity offline."""

import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent import driver_printer_admin as printer
from agent import driver_printer_settings as store
from agent.automation_plugins.direct_invocation import DirectPluginInvocationService
from agent.orchestration.models import OrchestrationError
from console.services import driver_delivery as desk
from console.services.agent_api import AgentApiServiceMixin
from console.services.auth import AuthServiceMixin
from shared.driver_dispatch import DriverError
from shared.driver_printer import PRINTER_ACTIONS, validate_request
from shared.identity_permissions import SUPER_ADMIN
from shared.identity_routes import agent_permission, console_permission

HOST = "100.80.1.7"
NAME = r"\\office\大标签打印机"
TARGET = {"host": HOST, "printer": NAME}


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "SETTINGS", tmp_path / "runtime" / "driver-printer.json")
    monkeypatch.delenv("BOYI_DRIVER_PRINT_HOST", raising=False)
    monkeypatch.setattr(printer.delivery, "printer_names", Mock(return_value=["办公用", NAME]))
    monkeypatch.setattr(printer.delivery, "test_printer", Mock(return_value=dict(state="queued", reason="已接收")))


def test_only_absent_file_uses_legacy_and_invalid_data_never_reroute(monkeypatch):
    assert store.read_settings()["host"] == ""
    monkeypatch.setenv("BOYI_DRIVER_PRINT_HOST", HOST)
    default = store.read_settings()
    assert (default["source"], default["host"], default["printer"]) == ("default", HOST, "大标签打印机")
    saved = store.save_settings(**TARGET, revision=default["revision"])
    monkeypatch.setenv("BOYI_DRIVER_PRINT_HOST", "100.64.0.1")
    assert store.read_settings() == saved and saved["source"] == "saved"
    assert store.SETTINGS.stat().st_mode & 0o777 == 0o600
    with pytest.raises(DriverError, match="已被修改"):
        store.save_settings(**TARGET, revision=default["revision"])
    for bad in (b"broken", b"{}", b'{"printer":"test","host":"127.0.0.1","revision":"x"}'):
        store.SETTINGS.write_bytes(bad)
        with pytest.raises(DriverError, match="无法读取"):
            store.read_settings()
    store.SETTINGS.unlink()
    store.SETTINGS.symlink_to("absent")
    with pytest.raises(DriverError):
        store.read_settings()


def test_interrupted_switch_preserves_old_destination(monkeypatch):
    saved = store.save_settings(**TARGET, revision=store.read_settings()["revision"])
    monkeypatch.setattr(store.os, "replace", Mock(side_effect=OSError("interrupted")))
    with pytest.raises(DriverError):
        store.save_settings(HOST, "其他", saved["revision"])
    assert store.read_settings() == saved


@pytest.mark.parametrize("change", [
    {"host": "100.64.0.1:8000"}, {"host": "100.128.0.1"}, {"host": 100}, {"host": "//office"},
    {"host": "169.254.169.254"}, {"host": "100.64.1.1/path"}, {"printer": " "}, {"printer": "name\nnext"},
    {"url": "http://example.invalid"}, {"commands": []}, {"actor": "admin"}, {"requestId": "not-a-uuid"},
])
def test_no_browser_supplied_commands_or_untrusted_destination(change):
    with pytest.raises(DriverError):
        validate_request("printer-test", {**TARGET, "requestId": str(uuid.uuid4()), **change})


class Journal:
    """The real Direct service owns admission, locking and retries. No production DB."""
    def __init__(self):
        self.rows = {}

    def by_request(self, key):
        return next((r for r in self.rows.values() if r["request_key_sha256"] == key), None)

    def create(self, row, **kwargs):
        self.rows[row["invocation_id"]] = dict(row)
        return dict(row)

    def update(self, key, *, status, result=None, **fields):
        self.rows[key].update(status=status, result_json=result, **fields)
        return self.rows[key]


def lifecycle():
    repo = Journal()
    service = DirectPluginInvocationService(repo, SimpleNamespace(), None, release_hold_provider=lambda: False)
    service.get = lambda key: service._public(repo.rows[key])
    return service


def test_agent_deduplicates_both_writes_and_rejects_drift():
    async def run():
        runtime = lifecycle()

        async def request(action, payload):
            return await printer.manage(runtime, "7", "printer-" + action, payload)

        current = await request("read", {})
        assert await request("detect", {"host": HOST}) == {"printers": ["办公用", NAME]}
        payload = dict(TARGET, revision=current["revision"], requestId=str(uuid.uuid4()))
        saved = await request("save", payload)
        assert await request("save", payload) == saved == store.read_settings()
        assert printer.delivery.printer_names.call_count == 2
        printer.delivery.test_printer.assert_not_called()
        test = dict(TARGET, requestId=str(uuid.uuid4()))
        first, duplicate = await asyncio.gather(request("test", test), request("test", test))
        assert first == duplicate and first["state"] == "queued"
        with pytest.raises(OrchestrationError):
            await request("test", dict(test, printer="办公用"))
        printer.delivery.test_printer.assert_called_once_with(HOST, NAME, uuid.UUID(test["requestId"]).hex)
        assert not runtime.release_counts()
        assert len(runtime.repository.rows) == 2
        assert {row["actor_id"] for row in runtime.repository.rows.values()} == {"7"}

    asyncio.run(run())


def test_unknown_print_is_not_replayed_or_saved():
    async def run():
        runtime = lifecycle()
        test = dict(TARGET, requestId=str(uuid.uuid4()))
        printer.delivery.test_printer.side_effect = TimeoutError()
        for _ in range(2):
            assert (await printer.manage(runtime, "7", "printer-test", test))["state"] == "unknown"
        assert not store.SETTINGS.exists()
        printer.delivery.test_printer.assert_called_once()
        assert next(iter(runtime.repository.rows.values()))["status"] == "WRITE_OUTCOME_UNKNOWN"

    asyncio.run(run())


@pytest.mark.parametrize("names", [[], ["大标签打印机"], [NAME, NAME]])
def test_queue_disappearing_between_detect_and_save(names):
    printer.delivery.printer_names.return_value = names
    data = dict(TARGET, requestId=str(uuid.uuid4()), revision=store.read_settings()["revision"])
    with pytest.raises(DriverError, match="唯一"):
        asyncio.run(printer.manage(lifecycle(), "7", "printer-save", data))
    assert not store.SETTINGS.exists()


def test_station_probes_are_bounded_and_expired_print_never_starts():
    with printer._admin_lock:
        with pytest.raises(DriverError, match="正在进行"):
            asyncio.run(printer.manage(lifecycle(), "7", "printer-detect", {"host": HOST}))
    printer.delivery.printer_names.assert_not_called()
    result = printer._write("printer-test", TARGET, latest_start=0)
    assert "未执行" in result["error"]
    printer.delivery.test_printer.assert_not_called()


def test_agent_requires_signed_super_admin(monkeypatch):
    import main

    principal = dict(actor_type="console_admin", actor_id="7", roles=["admin"],
                     display_name="测试管理员", authenticated_by="mysql_admin_session")
    request = SimpleNamespace(state=SimpleNamespace(console_principal=principal), json=AsyncMock(return_value={}))
    monkeypatch.setattr(main, "automation_project_policy_service", SimpleNamespace(direct_invocations=lifecycle()))
    with pytest.raises(OrchestrationError):
        asyncio.run(main.internal_driver_printer("printer-read", request))
    principal["roles"] = ["super_admin"]
    result = asyncio.run(main.internal_driver_printer("printer-read", request))
    assert result["data"] == store.read_settings()
    bad = asyncio.run(main.internal_driver_printer("printer-invented", request))
    assert bad.status_code == 409


def test_console_boundary_and_mobile_isolation(monkeypatch):
    user = dict(id=7, username="office", role="super_admin", control_plane_role="super_admin",
                access_permissions=["driver.delivery:operate"])
    monkeypatch.setattr(desk, "current_admin_user", lambda: user)
    app = Mock()
    app._is_super_admin_user = AuthServiceMixin._is_super_admin_user
    app._mysql_console_principal = AgentApiServiceMixin._mysql_console_principal
    app._require_same_origin_write.return_value = True
    app._send_json.side_effect = lambda _, status, result: (status, result)
    app._agent_request.return_value = {"ok": True, "data": store.read_settings()}
    request_id = str(uuid.uuid4())

    def post(action, body, public=False):
        headers = {"Content-Length": str(len(json.dumps(body))), "Content-Type": "application/json",
                   "X-Browser-Request-UUID": request_id}
        handler = SimpleNamespace(command="POST", headers=headers)
        app._parse_json_body.return_value = body
        app._send_json.reset_mock()
        desk.handle(app, handler, (desk.PUBLIC if public else desk.DESK + "/") + action, public=public)
        return app._send_json.call_args.args[1] if app._send_json.called else None

    for action in PRINTER_ACTIONS:
        assert console_permission("POST", desk.DESK + "/" + action) == SUPER_ADMIN
        assert agent_permission("POST", "/internal/v1/admin/driver-printer/" + action) == SUPER_ADMIN
        assert post(action, {}, public=True) != 200
    assert post("printer-save", dict(TARGET, revision=store.read_settings()["revision"])) == 200
    call = app._agent_request.call_args
    assert call.args == ("POST", "/internal/v1/admin/driver-printer/printer-save")
    assert call.kwargs["console_principal"]["roles"] == ["super_admin"]
    assert call.kwargs["payload"]["requestId"] == request_id
    app._agent_request.reset_mock()
    assert post("printer-test", dict(TARGET, requestId=str(uuid.uuid4()))) == 409
    assert post("printer-read", {"roles": ["super_admin"]}) == 409
    user["role"] = "admin"
    assert post("printer-read", {}) == 403
    user["role"] = "super_admin"
    user["is_legacy_basic_auth"] = True
    assert post("printer-read", {}) == 403
    user.pop("is_legacy_basic_auth")
    app._require_same_origin_write.return_value = False
    assert post("printer-read", {}) is None
    app._agent_request.assert_not_called()
    app.repository.connect.assert_not_called()
