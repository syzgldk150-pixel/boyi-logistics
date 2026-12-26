"""Private access stops at the next request even when two clients share an account."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import secrets
from uuid import uuid4

import pytest

from agent.boyi_mcp.client_controls import Controls
from agent.boyi_mcp.http import parse_grants
from agent.driver_worker import transaction
from agent.orchestration.models import OrchestrationError
from tests.direct_invocation_fixture import direct_repository  # noqa: F401
from tests.test_boyi_mcp_batch import _session
from tests.test_boyi_mcp_server import _app, _client, _grant


def test_live_independent_suspension_revision_and_reactivation(direct_repository):  # noqa: F811
    controls = Controls(direct_repository._connection_factory)
    key, other = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    name = "desk_" + uuid4().hex
    first = {**_grant(key), "client_id": name}
    second = {**_grant(other), "client_id": "other_" + uuid4().hex}
    app = _app(key, client_controls=controls, binding=first)
    endpoint = app.state.boyi_mcp
    endpoint.grants.update(parse_grants(json.dumps([second])))

    def current():
        data = controls.overview(endpoint)
        assert data["configured"] and len(data["clients"]) == 2
        dump = json.dumps(data)
        for grant in (first, second):
            assert grant["sha256"] not in dump and grant["peer"] not in dump
        return next(c for c in data["clients"] if c["client_id"] == name)

    async def available(client_key):
        async with _session(app, client_key) as session:
            assert {"query_tracking", "prepare_waybill_draft"} == {t.name for t in (await session.list_tools()).tools}

    async def denied():
        async with _client(app, key) as client:
            response = await client.post("/mcp", json={})
            assert response.status_code == 403 and not response.content

    original = current()
    assert original["eligible"] and original["revision"] == 0 and not original["suspended"]
    asyncio.run(available(key))
    stop = {"client_id": name, "action": "suspend", "version": original["version"]}

    def suspend(actor_id):
        try:
            return controls.change(endpoint, actor_id, stop)
        except OrchestrationError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        changes = list(pool.map(suspend, [12, 13]))
    assert sum(bool(d) for d in changes) == 1
    actor = 12 if changes[0] else 13
    stopped = current()
    assert stopped["revision"] == 1 and stopped["suspended"]
    asyncio.run(denied())
    asyncio.run(available(other))
    resume = {**stop, "action": "resume", "version": stopped["version"]}
    for stale in (stop, {**stop, "action": "resume"}, {**resume, "client_id": second["client_id"]},
                  {**resume, "account_id": 7}, {**resume, "client_id": [name]}, {**resume, "action": "enable"}):
        with pytest.raises(OrchestrationError):
            controls.change(endpoint, 14, stale)
    rotated = Controls(controls.factory)
    assert not rotated.permits(name)
    with pytest.raises(OrchestrationError):
        rotated.change(endpoint, 14, resume)
    access = app.state.access
    app.state.access = replace(access, person_id=str(uuid4()))
    with pytest.raises(OrchestrationError):
        controls.change(endpoint, 14, resume)
    app.state.access = access
    assert controls.change(endpoint, 14, resume) == {"client_id": name, "revision": 2, "suspended": False}
    assert current()["revision"] == 2 and not current()["suspended"]
    asyncio.run(available(key))
    with transaction(controls.factory) as cur:
        cur.execute("""SELECT revision,suspended,changed_by FROM mcp_client_control_events
                        WHERE client_id=%s ORDER BY revision""", (name,))
        assert [tuple(r.values()) for r in cur.fetchall()] == [(1, 1, actor), (2, 0, 14)]

def test_lookup_failure_only_disables_that_client_and_never_blocks_suspension(direct_repository):  # noqa: F811
    from types import SimpleNamespace

    controls = Controls(direct_repository._connection_factory)
    key = secrets.token_urlsafe(32)
    app = _app(key, binding={**_grant(key), "client_id": "good-" + uuid4().hex})
    endpoint = app.state.boyi_mcp
    missing = {**_grant(secrets.token_urlsafe(32)), "account_id": 8, "client_id": "lost-" + uuid4().hex}
    endpoint.grants.update(parse_grants(json.dumps([missing])))

    def lookup(identifier):
        if identifier == 8:
            raise OSError("forbidden diagnostic")
        return app.state.access

    test_endpoint = replace(endpoint, identities=SimpleNamespace(account=lookup))
    data = controls.overview(test_endpoint)
    valid, failed = data["clients"]
    assert valid["eligible"] and not valid["identity_error"] and valid["write_tools"] == []
    assert failed["identity_error"] and not failed["eligible"] and "diagnostic" not in str(data)
    controls.change(test_endpoint, 18, {"client_id": failed["client_id"], "version": failed["version"], "action": "suspend"})
    refreshed = controls.overview(test_endpoint)["clients"][1]
    assert refreshed["suspended"] and refreshed["changed_at"] and not controls.permits(failed["client_id"])
