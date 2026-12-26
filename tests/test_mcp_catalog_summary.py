"""Only a closed, pre-authorized display snapshot may serve concurrent readers."""

import asyncio
from collections import Counter
from threading import Event

from fastapi import FastAPI
import httpx
import pytest

from agent.automation_plugins.catalog_summary import CatalogSummaryBatch
from agent.automation_plugins.management import AutomationPluginManagementService
from agent.automation_plugins.management_api import create_automation_plugin_management_router
from agent.orchestration.models import Actor, ActorType

CATALOG = "/internal/v1/automation/plugins/catalog"


class _Catalog:
    def __init__(self):
        self.calls = Counter()

    def safe_projection(self, *, module=None):
        self.calls[module] += 1
        return {"plugins": [], "instances": [], "module": module, "read": self.calls[module]}


class _Policies:
    def __init__(self):
        self.calls = 0

    def list_policies(self, *, automation_ids):
        assert not automation_ids
        self.calls += 1
        return {"items": []}


def _app(catalog, policies, accesses):
    service = AutomationPluginManagementService(
        catalog=catalog, lifecycle=None, configuration=None, target_service=None,
        package_repository=None, storage=None,
        resource_catalog_provider=lambda: pytest.fail("summary may not read the resource directory"),
    )

    def actor(request):
        principal = request.headers["x-fixture-admin"]
        accesses.append(principal)
        role = "admin" if principal == "limited" else "super_admin"
        return Actor(
            ActorType.CONSOLE_ADMIN, principal, roles=(role,),
            authenticated_by="service" if principal == "forged" else "mysql_admin_session",
            channel="agent" if principal == "assistant" else "console",
        )

    app = FastAPI()
    app.include_router(create_automation_plugin_management_router(
        service_provider=lambda: service,
        policy_service_provider=lambda: policies,
        actor_provider=actor,
    ))
    return app


def test_catalog_checks_each_admin_and_separates_modules_roles_and_channels():
    async def scenario():
        catalog, policies, accesses = _Catalog(), _Policies(), []
        transport = httpx.ASGITransport(app=_app(catalog, policies, accesses))
        async with httpx.AsyncClient(transport=transport, base_url="http://isolated.test") as client:
            def read(admin, module="automation"):
                return client.get(CATALOG, params={"module": module, "summary": "1"},
                                  headers={"x-fixture-admin": admin})

            first, second, forbidden, limited, other, assistant = await asyncio.gather(
                read("first"), read("second"), read("forged"), read("limited"),
                read("first", "finance"), read("assistant"),
            )
            assert Counter(accesses) == Counter(["first", "second", "forged", "limited", "first", "assistant"])
            assert forbidden.status_code == 403
            assert forbidden.json()["error"]["code"] == "PLUGIN_MANAGEMENT_FORBIDDEN"
            assert first.status_code == second.status_code == 200
            assert first.json() == second.json()
            assert "first" not in second.text and "second" not in first.text
            assert first.json()["data"]["resources_deferred"] is True
            assert other.json()["data"]["module"] == "finance"
            assert len({r.json()["data"]["read"] for r in (first, limited, assistant)}) == 3
            assert catalog.calls == {"automation": 3, "finance": 1} and policies.calls == 4
            fresh = await read("first")
            assert fresh.json()["data"]["read"] == 4
            assert policies.calls == 5

    asyncio.run(scenario())


def test_late_reader_never_joins_a_snapshot_in_progress_and_cancellation_is_local():
    async def scenario():
        batch = CatalogSummaryBatch(window_seconds=0.01)
        started, release = Event(), Event()

        def before_uninstall():
            started.set()
            assert release.wait(3)
            return b"before"

        scope = ("automation",)
        owner = asyncio.create_task(batch.read(scope, before_uninstall))
        follower = asyncio.create_task(batch.read(scope, lambda: pytest.fail("unexpected second read")))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            owner.cancel()
            with pytest.raises(asyncio.CancelledError):
                await owner
            assert await asyncio.wait_for(batch.read(scope, lambda: b"after"), timeout=1) == b"after"
        finally:
            release.set()
        assert await follower == b"before"

    asyncio.run(scenario())


def test_batch_failure_is_not_reused_on_recovery():
    async def scenario():
        batch = CatalogSummaryBatch(window_seconds=0)
        calls = []

        def unavailable():
            calls.append(1)
            raise RuntimeError("isolated outage")

        readers = [batch.read(("finance",), unavailable) for _ in range(3)]
        failures = await asyncio.gather(*readers, return_exceptions=True)
        assert all(isinstance(exc, RuntimeError) for exc in failures)
        assert len(calls) == 1
        assert await batch.read(("finance",), lambda: b"recovered") == b"recovered"

    asyncio.run(scenario())
