"""Every returned page belongs to one completed, authorized live aggregate."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock, patch

import pytest

from agent.tms_runtime import monitoring, monitoring_ronghui as rh, monitoring_yunda as yd
from agent.tms_runtime.scripts import customer_service_problem as problems
from shared import read_performance as metrics


def test_one_menu_per_account_per_read_never_reused_after_exception():
    menu = [
        {"text": name, "url": f"/widget/home?pageId={i}&authenticationKey=sample"}
        for i, name in enumerate(("one", "two"), 1)
    ]
    session = Mock()
    other = Mock()
    with patch.object(problems, "_load_ronghui_menu", return_value=menu) as read:
        with pytest.raises(problems.CustomerServiceProblemError), problems.menu_read_scope(session):
            assert problems._resolve_ronghui_page_context(session, "one")["page_id"] == "1"
            assert problems._resolve_ronghui_page_context(session, "two")["page_id"] == "2"
            problems._resolve_ronghui_page_context(session, "one")
            assert read.call_count == 1 and session.get.call_count == 2
            problems._resolve_ronghui_page_context(other, "two")
            problems._resolve_ronghui_page_context(session, "missing")
        problems._resolve_ronghui_page_context(session, "one")
        assert read.call_count == 3 and other.get.call_count == 1
    with patch.object(problems, "_load_ronghui_menu", return_value=menu + [
        {"text": "one", "url": "/widget/home?pageId=other&authenticationKey=sample"}
    ]), problems.menu_read_scope(session), pytest.raises(problems.CustomerServiceProblemError) as exc:
        problems._resolve_ronghui_page_context(session, "one")
    assert exc.value.code == "AMBIGUOUS_PAGE_CONTEXT"


def test_summary_waits_for_both_sources_embeds_only_current_pages(monkeypatch):
    monkeypatch.setattr(monitoring, "_SNAPSHOT_CACHE", {})
    fast_done, release_slow = Event(), Event()

    def source(system, *, updated_at, first_pages):
        category_id = system + ":problems"
        if system == "ronghui":
            assert release_slow.wait(timeout=5)
        else:
            fast_done.set()
        first_pages[category_id] = {"status": "ok", "total": 1, "items": [{"id": system}]}
        return {"system": system, "total_count": 1, "exception_count": 0, "updated_at": updated_at,
                "categories": [{"category_id": category_id, "count": 1}]}

    monkeypatch.setattr(monitoring, "_source_snapshot", source)
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(monitoring.build_monitoring_snapshot, force=True, first_pages=True)
        try:
            assert fast_done.wait(timeout=2) and not result.done()
            assert not monitoring._SNAPSHOT_CACHE
        finally:
            release_slow.set()
        snapshot = result.result(timeout=5)
    assert snapshot["totals"]["total_pending"] == 2
    assert set(snapshot["first_pages"]) == {"ronghui:problems", "yunda:problems"}
    cached = monitoring.build_monitoring_snapshot()
    assert cached["cached"] and "first_pages" not in cached
    assert all("items" not in cat for row in cached["systems"] for cat in row["categories"])


@pytest.mark.parametrize("slow", ["ronghui", "yunda"])
def test_slow_source_cannot_hide_fast_pages_overlap_or_publish_late(monkeypatch, slow):
    fast = "yunda" if slow == "ronghui" else "ronghui"
    monkeypatch.setattr(monitoring, "_SNAPSHOT_CACHE", {})
    started, fast_done, release = Event(), Event(), Event()
    calls = []
    real_wait = monitoring.wait

    def source(system, *, updated_at, first_pages):
        calls.append(system)
        key = system + ":problems"
        first_pages[key] = {"total": 1, "items": [{"id": system}]}
        if system == slow:
            started.set()
            assert release.wait(5)
        else:
            fast_done.set()
        return {"system": system, "status": "ok", "total_count": 1, "exception_count": 0,
                "categories": [{"category_id": key, "count": 1}]}

    def force_deadline(futures, *, timeout):
        assert 0 < timeout < metrics.BUDGETS["summary"][0]
        assert started.wait(2) and fast_done.wait(2)
        # Trigger the deadline deterministically after the fast worker returns.
        ordered = dict(zip(("yunda", "ronghui"), futures, strict=True))
        assert ordered[fast].result(timeout=2)[0]["system"] == fast
        return real_wait(futures, timeout=0)

    monkeypatch.setattr(monitoring, "_source_snapshot", source)
    monkeypatch.setattr(monitoring, "wait", force_deadline)
    try:
        first = monitoring.build_monitoring_snapshot(force=True, first_pages=True)
        assert [row["system"] for row in first["systems"]] == ["yunda", "ronghui"]
        failed = next(row for row in first["systems"] if row["system"] == slow)
        assert failed["status"] == "error" and "超时" in failed["message"]
        assert failed["categories"] == [] and failed["total_count"] is None
        assert first["totals"]["total_pending"] is None and first["totals"][fast + "_pending"] == 1
        assert set(first["first_pages"]) == {fast + ":problems"}
        retry = monitoring.build_monitoring_snapshot(force=True, first_pages=True)
        assert calls.count(slow) == 1 and calls.count(fast) == 2
        assert set(retry["first_pages"]) == {fast + ":problems"}
    finally:
        release.set()
        lock = monitoring._SUMMARY_SOURCE_LOCKS[slow]
        assert lock.acquire(timeout=2)
        lock.release()
    assert set(first["first_pages"]) == {fast + ":problems"}
    assert monitoring.build_monitoring_snapshot()["totals"]["total_pending"] is None
    monkeypatch.setattr(monitoring, "wait", real_wait)
    recovered = monitoring.build_monitoring_snapshot(force=True, first_pages=True)
    assert recovered["totals"]["total_pending"] == 2
    assert calls.count(slow) == 2


def test_first_page_byte_limit_rejects_oversize_and_count_mismatch():
    snapshot = {"updated_at": "t", "systems": [{"system": "yunda", "categories": [
        {"category_id": key, "count": 1} for key in ["huge", "wrong", "valid"]]}]}
    response = monitoring._attach_pages(snapshot, {"yunda": {
        "huge": {"total": 1, "items": [{"id": "文" * 200000}]},
        "wrong": {"total": 2, "items": []}, "valid": {"total": 1, "items": [{"id": "ok"}]},
    }})
    assert list(response["first_pages"]) == ["valid"]


def test_ronghui_projects_the_same_page_and_skips_partial(monkeypatch):
    key = "ronghui:work_response"
    entries = [{"id": str(i), "occurred_at": str(40-i), "partial": False} for i in range(22)]
    rows = {category: entries if category == key else [] for category in rh.SOURCES}
    failed = {category: [] for category in rh.SOURCES}
    gather = Mock(return_value=(rows, failed))
    monkeypatch.setattr(rh, "_gather", gather)
    pages = {}
    rh.collect_categories(Mock(), first_pages=pages)
    gather.assert_called_once()
    assert len(pages[key]["items"]) == 20 and pages[key]["has_more"]
    assert pages[key] == rh.collect_items(Mock(), key, 1)
    failed[key].append(("one", RuntimeError()))
    pages = {}
    rh.collect_categories(Mock(), first_pages=pages)
    assert key not in pages


def test_yunda_reuses_exact_rows_without_fetching_cssp_detail(monkeypatch):
    key = "yunda:problems"
    fetch = Mock(return_value=[{"id": "one", "occurred_at": "2026-12-11 08:00:00"}])
    monkeypatch.setattr(yd, "_READERS", {**{k: lambda _: [] for k in yd._READERS}, key: fetch})
    monkeypatch.setitem(yd._ITEMS, key, lambda row: row)
    monkeypatch.setattr(yd, "_cssp_user_id", lambda session: "sample")
    monkeypatch.setattr(yd, "_recent_cssp_rows", lambda *a, **kw: [{"complaintId": "sample"}])
    monkeypatch.setattr(yd, "_cssp_permissions", lambda session: None)
    monkeypatch.setattr(yd, "_work_order_item", lambda *a: pytest.fail("unexpected extra upstream read"))
    pages = {}
    yd.collect_categories(Mock(), first_pages=pages)
    fetch.assert_called_once()
    assert list(pages) == [key]
    assert pages[key] == yd.collect_items(Mock(), key, 1)


def test_timing_uses_numeric_stages_only(monkeypatch):
    events = []
    monkeypatch.setattr(metrics, "emit", events.append)
    with metrics.trace("summary", None):
        with ThreadPoolExecutor() as pool:
            assert pool.submit(metrics.measured_worker("ronghui_ms", lambda: 7)).result() == 7
    assert events[0]["ronghui_ms"] >= 0
    assert metrics.request_id() is None


def test_four_account_menu_projection_reduces_reads_without_cross_account_sharing(monkeypatch):
    """Identical synthetic accounts, 4 distinct menus each, no prewarmed state."""
    from contextlib import nullcontext

    menu = [
        {"text": f"menu-{i}", "url": f"/widget/home?pageId={i}&authenticationKey=sample"}
        for i in range(4)
    ]
    monkeypatch.setattr(problems, "_menu_nodes", lambda _: menu)
    monkeypatch.setattr(problems, "_response_json", lambda *a, **k: {})
    events = []
    monkeypatch.setattr(metrics, "emit", events.append)

    def run(reuse):
        session = Mock()
        with problems.menu_read_scope(session) if reuse else nullcontext():
            pages = [problems._resolve_ronghui_page_context(session, row["text"]) for row in menu]
        return [p["page_id"] for p in pages]

    results = []
    for reuse in (False, True):
        with metrics.trace("summary", None), ThreadPoolExecutor(max_workers=4) as pool:
            jobs = [pool.submit(metrics.measured_worker(f"ronghui_account_{i}_ms", run, reuse)) for i in range(4)]
            results.append([job.result() for job in jobs])
    assert results[0] == results[1] == [["0", "1", "2", "3"]] * 4
    assert [sum(v for k, v in e.items() if k.endswith("_requests")) for e in events] == [32, 20]
    assert "menu-" not in str(events) and "sample" not in str(events)
    assert all(e[f"ronghui_account_{i}_http_ms"] >= 0 for e in events for i in range(4))


def test_live_summary_and_list_request_budget_for_four_active_categories(monkeypatch):
    """Exercise the actual merge and renderer with an in-memory provider."""
    from contextlib import nullcontext
    from threading import Lock

    categories = ["ronghui:work_response", "ronghui:work_processing", "ronghui:problems", "ronghui:announcements"]
    accounts = tuple((f"p{i}", f"site{i}", f"account{i}") for i in range(4))
    menu = [{"text": name, "url": f"/widget/home?pageId={i}&authenticationKey=sample"}
            for i, name in enumerate(categories)]
    monkeypatch.setattr(problems, "_menu_nodes", lambda _: menu)
    monkeypatch.setattr(problems, "_response_json", lambda *a, **k: {})
    monkeypatch.setattr(rh, "_read_user_info_cookie", lambda _: {"loginSiteName": "site", "loginSiteCode": "t"})
    calls, guard = [], Lock()

    class Session:
        def request(self, *args, **kwargs):
            with guard:
                calls.append("read")
            return Mock(text="")

        get = post = request

        def close(self):
            pass

    def read_rows(account, ids, query):
        results = {}
        for key in ids:
            if key in categories:
                rh._account_context(account, key)
                account.session.post("synthetic grid")
                # The same item read by multiple accounts is counted once.
                results[key] = [{"id": key, "occurred_at": "2026-01-01", "title": key}]
            else:
                results[key] = []
        return results

    monkeypatch.setattr(rh, "_account_items", read_rows)
    def open_session(_):
        return Session()
    with monkeypatch.context() as baseline:
        baseline.setattr(rh, "menu_read_scope", lambda _: nullcontext())
        original = rh.collect_categories(open_session, accounts=accounts)
        details = {k: rh.collect_items(open_session, k, 1, accounts=accounts) for k in categories}
    assert len(calls) == 96
    calls.clear()
    pages = {}
    assert rh.collect_categories(open_session, first_pages=pages, accounts=accounts) == original
    assert pages == details
    assert len(calls) == 36
