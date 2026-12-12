"""Concurrent refresh and mutation races use the production Console cache."""
from concurrent.futures import ThreadPoolExecutor
import threading
from threading import Event
from types import SimpleNamespace

from console.services.automation_projects import AutomationProjectsServiceMixin


def make_service(reader):
    service = AutomationProjectsServiceMixin.__new__(AutomationProjectsServiceMixin)
    service._mysql_console_principal = lambda user: {"actor_id": user["id"], "roles": [user["role"]]}
    service._load_automation_plugin_catalog_uncached = reader
    return service


def result(name):
    return ([{"name": name}], [], [], frozenset(), "", True)


def test_same_actor_module_refresh_joins_and_different_actor_does_not_share():
    started, release = Event(), Event()
    calls = []
    def read(handler, **scope):
        calls.append((handler.current_admin_user["id"], scope))
        started.set()
        assert release.wait(3)
        return result(handler.current_admin_user["id"])
    service = make_service(read)
    actor = SimpleNamespace(current_admin_user={"id": "one", "role": "super_admin"})
    with ThreadPoolExecutor(max_workers=4) as pool:
        first = pool.submit(service._load_automation_plugin_catalog, actor, module="finance", summary=True)
        assert started.wait(3)
        second = pool.submit(service._load_automation_plugin_catalog, actor, module="finance", summary=True)
        release.set()
        assert first.result() == second.result() == result("one")
    assert len(calls) == 1
    actor.current_admin_user = {"id": "two", "role": "viewer"}
    assert service._load_automation_plugin_catalog(actor, module="finance", summary=True) == result("two")
    assert len(calls) == 2


def test_inflight_response_cannot_repopulate_cache_after_uninstall_invalidation():
    started, release = Event(), Event()
    calls = []
    def read(handler, **scope):
        calls.append(scope)
        if len(calls) == 1:
            started.set()
            assert release.wait(3)
            return result("removed")
        return result("current")
    service = make_service(read)
    actor = SimpleNamespace(current_admin_user={"id": "one", "role": "super_admin"})
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(service._load_automation_plugin_catalog, actor, module="automation", summary=True)
        assert started.wait(3)
        service._clear_automation_plugin_catalog_cache()
        assert service._load_automation_plugin_catalog(actor, module="automation", summary=True) == result("current")
        release.set()
        stale = first.result()
        assert stale[0] == stale[1] == []
        assert stale[4] == "插件目录已变化，请刷新后继续。"
    assert service._load_automation_plugin_catalog(actor, module="automation", summary=True) == result("current")
    assert len(calls) == 2


def test_first_unavailable_catalog_does_not_invent_or_cache_runnable_projects():
    calls = []
    def read(_handler, **scope):
        calls.append(scope)
        if len(calls) == 1:
            return ([], [], [], frozenset(), "isolated Agent unavailable", False)
        return result("verified-current")
    service = make_service(read)
    actor = SimpleNamespace(current_admin_user={"id": "one", "role": "super_admin"})
    unavailable = service._load_automation_plugin_catalog(actor, module="finance", summary=True)
    assert unavailable[0] == [] and unavailable[4] == "isolated Agent unavailable" and unavailable[5] is False
    assert service._load_automation_plugin_catalog(actor, module="finance", summary=True) == result("verified-current")
    assert len(calls) == 2


def test_cache_scope_changes_when_the_same_actor_loses_permissions():
    calls = []
    def read(handler, **_scope):
        calls.append(handler.current_admin_user["role"])
        return result(handler.current_admin_user["role"])
    service = make_service(read)
    actor = SimpleNamespace(current_admin_user={"id": "one", "role": "super_admin"})
    assert service._load_automation_plugin_catalog(actor, module="finance", summary=True) == result("super_admin")
    actor.current_admin_user["role"] = "viewer"
    assert service._load_automation_plugin_catalog(actor, module="finance", summary=True) == result("viewer")
    assert calls == ["super_admin", "viewer"]


def test_stale_partial_navigation_returns_snapshot_and_refreshes_once_in_background(monkeypatch):
    import console.services.automation_projects as module

    clock = [1000.0]
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    started, release, done = Event(), Event(), Event()
    calls = []

    def read(handler, **scope):
        calls.append(dict(handler.current_admin_user))
        if len(calls) == 1:
            return result("old")
        started.set()
        assert release.wait(3)
        try:
            return result("new")
        finally:
            done.set()

    service = make_service(read)
    actor = SimpleNamespace(current_admin_user={"id": "one", "role": "super_admin"})
    assert service._load_automation_plugin_catalog(actor, module="automation", summary=True) == result("old")
    clock[0] += 3 * 3600.0  # past the 60s fresh period, inside the snapshot window
    assert service._load_automation_plugin_catalog(
        actor, module="automation", summary=True, prefer_stale=True) == result("old")
    assert actor.automation_catalog_snapshot_age_seconds == 3 * 3600.0
    assert started.wait(3)
    # The background read keeps the identity captured by the triggering request.
    actor.current_admin_user["id"] = "changed-after-request"
    actor = SimpleNamespace(current_admin_user={"id": "one", "role": "super_admin"})
    assert service._load_automation_plugin_catalog(
        actor, module="automation", summary=True, prefer_stale=True) == result("old")
    release.set()
    assert done.wait(3)
    for _ in range(100):
        if not service._automation_catalog_inflight:
            break
        threading.Event().wait(0.01)
    assert calls == [{"id": "one", "role": "super_admin"}] * 2
    assert service._load_automation_plugin_catalog(actor, module="automation", summary=True) == result("new")
    assert len(calls) == 2


def test_without_snapshot_preference_and_after_window_reads_synchronously(monkeypatch):
    import console.services.automation_projects as module

    clock = [1000.0]
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    calls = []

    def read(_handler, **_scope):
        calls.append(len(calls))
        return result(f"read-{len(calls)}")

    service = make_service(read)
    actor = SimpleNamespace(current_admin_user={"id": "one", "role": "super_admin"})
    assert service._load_automation_plugin_catalog(actor, module="automation", summary=True) == result("read-1")
    clock[0] += 120.0
    assert service._load_automation_plugin_catalog(actor, module="automation", summary=True) == result("read-2")
    clock[0] += module.AUTOMATION_CATALOG_SNAPSHOT_MAX_AGE_SECONDS + 1.0  # beyond the snapshot window
    assert service._load_automation_plugin_catalog(
        actor, module="automation", summary=True, prefer_stale=True) == result("read-3")
    assert len(calls) == 3


def test_catalog_with_a_switching_instance_is_cached_only_briefly(monkeypatch):
    from console.services import automation_projects

    clock = [1000.0]
    monkeypatch.setattr(automation_projects.time, "monotonic", lambda: clock[0])
    states = ["DRAINING", "STABLE"]
    calls = []

    def read(handler, **scope):
        calls.append(scope)
        state = states[min(len(calls), len(states)) - 1]
        return ([], [{"automation_id": "a", "reconcile_state": state}], [], frozenset(), "", True)

    service = make_service(read)
    actor = SimpleNamespace(current_admin_user={"id": "one", "role": "super_admin"})
    load = lambda: service._load_automation_plugin_catalog(actor, module="automation", summary=True)  # noqa: E731

    assert load()[1][0]["reconcile_state"] == "DRAINING"
    clock[0] += automation_projects.AUTOMATION_CATALOG_TRANSITION_FRESH_SECONDS - 1
    load()
    assert len(calls) == 1
    # A transient "synchronizing" snapshot expires within seconds, not a minute.
    clock[0] += 2
    assert load()[1][0]["reconcile_state"] == "STABLE"
    assert len(calls) == 2
    # A settled catalog keeps the normal freshness window.
    clock[0] += automation_projects.AUTOMATION_CATALOG_FRESH_SECONDS - 1
    load()
    assert len(calls) == 2


def test_live_list_bypasses_even_fresh_catalog_and_keeps_same_role_actors_separate():
    calls = []

    def read(handler, **scope):
        calls.append(handler.current_admin_user["id"])
        if len(calls) == 3:
            handler.catalog_http_status = 403
            return ([], [], [], frozenset(), "没有查看权限", False)
        return result(str(len(calls)))

    service = make_service(read)
    first = SimpleNamespace(current_admin_user={"id": "one", "role": "admin"})
    second = SimpleNamespace(current_admin_user={"id": "two", "role": "admin"})
    read_catalog = service._load_automation_plugin_catalog
    scope = {"module": "automation", "summary": True}
    assert read_catalog(first, **scope) == result("1")
    assert read_catalog(second, **scope) == result("2")
    assert read_catalog(first, live=True, **scope)[4] == "没有查看权限"
    assert first.catalog_http_status == 403
    assert read_catalog(first, live=True, **scope) == result("4")
    assert calls == ["one", "two", "one", "one"]
    assert not service._automation_catalog_inflight
    assert read_catalog(first, **scope) == result("5")
