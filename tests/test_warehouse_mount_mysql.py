"""Console MCP → installed ZIP → broker → real scan and signed observation tables."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from agent.automation_plugins.capability_proxy_v2 import (
    UNAVAILABLE_SERVICE_V2_HANDLER_KEYS, build_service_v2_capability_handler_map,
)
from agent.automation_plugins.connector_registry import ConnectorRegistry
from agent.automation_plugins.developer_v2 import build_service_v2_package
from agent.automation_plugins.warehouse_connectors_v2 import build_warehouse_connectors
from agent.identity_access import require_project_access
from agent.orchestration.models import OrchestrationError
from agent.orchestration.page_extensions import PageExtensionHost
from business_composition import build_business_service
from plugin_core_adapters import warehouse
from shared.warehouse_contract import LOCAL, stamp
from shared.warehouse_tools import WAREHOUSE_SERVICE
from tests.direct_invocation_fixture import DirectFixture, direct_repository  # noqa: F401
from tests.test_direct_plugin_invocation_mysql import ACTOR, _install
from tests.test_warehouse_ingest import observation, send
from tests.v32_acceptance.management_fixture import ManagementFixture

ROOT = Path(__file__).resolve().parents[1]


def test_warehouse_mount_tracks_updates_and_closes_without_losing_scan_lookup(direct_repository, monkeypatch):  # noqa: F811
    root = ROOT / ".t" / ("wm-" + uuid4().hex[:6])
    root.mkdir(parents=True)
    build_service_v2_package(ROOT / "agent/service_v2_plugins/warehouse_tracking_v2", root / "plugin.zip")
    connectors = ConnectorRegistry(build_warehouse_connectors(warehouse.warehouse_handlers()))
    handlers = build_service_v2_capability_handler_map(direct_repository, connector_registry=connectors)
    handlers = {key: value for key, value in handlers.items() if key not in UNAVAILABLE_SERVICE_V2_HANDLER_KEYS}

    @contextmanager
    def connect():
        with direct_repository.unit_of_work() as uow:
            yield uow.connection
            uow.commit()

    repository = SimpleNamespace(connect=connect)
    at = datetime.now(LOCAL) - timedelta(minutes=4)
    day = at.date().isoformat()
    with connect() as connection, connection.cursor() as cursor:
        cursor.execute("""INSERT INTO scan_codes(snapshot_date,raw_code,code_type,main_tracking,destination,scanned_at,last_seen_at)
                          VALUES (%s,'DEMO0001','main','DEMO0001','隆回',%s,%s)""",
                       (day, at.replace(tzinfo=None), at.replace(tzinfo=None)))
    first = observation(1, observed_at=stamp(at + timedelta(seconds=10)))
    assert send([first], repository)[0] == 200

    with ManagementFixture(
        connection_factory=direct_repository._connection_factory, runtime_root=root / "runtime",
        broker_handlers=handlers, connector_registry=connectors, enable_directory_faults=False,
    ) as management, DirectFixture(management, directory=root / "ipc") as runtime:
        service = build_business_service(catalog=None, plugin_catalog=management.catalog, invocations=runtime.service)
        host = PageExtensionHost(policy=management.policy, registry=management.contribution_registry,
                                 status_reader=warehouse.warehouse_status)
        host.register(service)
        principal = dict(actor_id=ACTOR.actor_id, roles=list(ACTOR.roles), authenticated_by=ACTOR.authenticated_by)

        def call(operation, **arguments):
            pending = service.invoke(operation, arguments, principal=principal, request_id=str(uuid4()), timeout_sec=30)
            return asyncio.run_coroutine_threadsafe(pending, runtime.loop).result(timeout=45)

        def mounts():
            return call("page-list-warehouse_monitor")["data"]

        def inspect(*, by_day=False):
            inputs = {"code": "" if by_day else "DEMO0001", "day": day if by_day else ""}
            return call("page-open-warehouse_monitor", handle=tab["handle"], inputs=inputs)

        def scan():
            response = call("warehouse-scan-times", code="DEMO0001")
            assert response["ok"] and response["data"]["rows"][0]["destination"] == "隆回"

        scan()
        assert not mounts()["items"]
        identity = _install(management, (root / "plugin.zip").read_bytes())
        assert WAREHOUSE_SERVICE in management.catalog.require(identity).required_services
        menu = mounts()
        (tab,) = menu["items"]
        assert tab["kind"] == "tab" and tab["view"] == "warehouse" and menu["sync"]["last_contact"]
        result = inspect()
        assert result["ok"], (result, runtime.broker_errors)
        (item,) = result["data"]["data"]["items"]
        assert item["alerts"] == ["疑似错放"]
        second = observation(2, observed_at=stamp(at + timedelta(minutes=1)), kind="relocate", zone_candidates=["隆回"])
        assert send([second], repository)[0] == 200
        for by_day in (True, False):
            updated = inspect(by_day=by_day)
            assert updated["ok"], (updated, runtime.broker_errors)
            (current,) = updated["data"]["data"]["items"]
            assert current["id"] == item["id"] and current["alerts"] == []
            assert [step["kind"] for step in current["path"]] == ["drop", "relocate"]

        def without_monitor(_actor, permission, **_options):
            return permission != "warehouse.monitor:view"

        with monkeypatch.context() as scoped:
            scoped.setattr(management.policy, "identity_access", SimpleNamespace(allows=without_monitor), raising=False)
            assert not mounts()["items"]
            assert inspect()["error"]["code"] == "PAGE_EXTENSION_STALE"
            for read in (True, False):
                with pytest.raises(OrchestrationError) as denied:
                    require_project_access(management.policy, ACTOR, identity, entrypoint="console", read=read)
                assert denied.value.code == "IDENTITY_PERMISSION_DENIED"

        management.management.set_enabled(identity, enabled=False, request_id=str(uuid4()), actor=ACTOR,
                                          expected_record_version=management.catalog.require(identity).record_version)
        assert not mounts()["items"]
        assert inspect()["error"]["code"] == "PAGE_EXTENSION_STALE"
        scan()
        assert runtime.thread.is_alive()
