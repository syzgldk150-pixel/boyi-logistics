"""Live problem reads (2026-12-04: problems have one source, the original platform). Fake platform, no network."""
from __future__ import annotations

import pytest

from agent.tms_runtime import problem_live
from agent.tms_runtime.errors import TMSAuthStateError
from agent.tms_runtime.problem_live import CACHE_TTL_SEC, LiveProblems, ProblemReadError
from agent.tms_runtime.scripts import customer_service_problem as problem_page

ACCOUNTS = {"rh": {"account_id": "rh", "system": "ronghui", "session_profile": "default"},
            "yd": {"account_id": "yd", "system": "yunda", "session_profile": "yunda"}}


def _row(external_id, *, account="rh", direction="received", reply="", notify_site="邵阳操作场", updated="2026-12-04 08:00"):
    return {"platform": "ronghui" if account == "rh" else "yunda", "account_id": account, "account_label": "",
            "source_direction": direction, "external_id": external_id, "waybill_no": f"W{external_id}",
            "status": "待处理", "problem_type": "催件", "problem_text": "t", "reply_text": reply,
            "registered_at": "2026-12-03 10:00", "updated_at": updated, "raw": {"SEND_SITE": notify_site}}


class Platform:
    def __init__(self, rows_by_account, *, total=None, fail=None):
        self.rows = rows_by_account
        self.total = total
        self.fail = fail
        self.queries = []
        self.sessions = []

    def query(self, system):
        def run(session, params):
            filters = params["filters"]
            self.queries.append((system, params["account_id"], dict(filters)))
            if self.fail:
                raise self.fail
            rows = [row for row in self.rows.get(params["account_id"], [])
                    if not filters.get("q") or row["waybill_no"] == filters["q"]]
            page, size = filters["page"], filters["page_size"]
            total = self.total if self.total is not None else len(rows)
            return {"rows": rows[(page - 1) * size:page * size], "stats": {"total": total}}
        return run

    def open_session(self, system, profile):
        platform = self

        class Session:
            def close(self):
                platform.sessions.append(("closed", system, profile))
        return Session()


@pytest.fixture
def platform(monkeypatch):
    def make(rows, **kwargs):
        fake = Platform(rows, **kwargs)
        monkeypatch.setattr(problem_page, "_ronghui_query", fake.query("ronghui"))
        monkeypatch.setattr(problem_page, "_yunda_query", fake.query("yunda"))
        monkeypatch.setattr(problem_page, "_read_user_info_cookie", lambda session: {"loginSiteName": "邵阳操作场"})
        return fake
    return make


def _live(fake, clock=None):
    now = {"t": 1000.0}
    live = LiveProblems(lambda account_id: ACCOUNTS[account_id], labels={"rh": "操作场账号", "yd": "韵达账号"},
                        open_session=fake.open_session, clock=clock or (lambda: now["t"]))
    return live, now


def test_published_to_me_uses_the_problem_page_queries_and_is_shared_for_55_seconds(platform):
    fake = platform({"rh": [_row("a")], "yd": [_row("b", account="yd", direction="query")]})
    live, now = _live(fake)
    first = live.open_problems(["rh", "yd"])
    assert {row["external_id"] for row in first["records"]} == {"a", "b"} and first["failures"] == []
    assert {(f["direction"], f.get("issuer_site"), f.get("prob_status")) for _, _, f in fake.queries} == {
        ("received", None, None), ("query", "1", "0"), ("query", "1", "1")}
    assert len(first["records"]) == 2  # the same Yunda problem under both statuses is counted once
    live.open_problems(["rh"])
    now["t"] += CACHE_TTL_SEC - 1
    assert live.read({"account_id": "rh", "external_id": "a", "source_direction": "received"})["waybill_no"] == "Wa"
    assert len(fake.queries) == 3
    live.open_problems(["rh"], True)  # automatic replies always read fresh
    now["t"] += CACHE_TTL_SEC + 1
    live.open_problems(["rh"])
    assert len(fake.queries) == 5
    assert all(event[0] == "closed" for event in fake.sessions)


def test_shared_cache_keeps_publishers_and_all_rows_across_pages(platform, monkeypatch):
    monkeypatch.setattr(problem_live, "PAGE_SIZE", 1)
    rows = problem_page.normalize_problem_rows("ronghui", [
        {"GUID": "sent", "REGISTER_SITE": "邵阳操作场", "SEND_SITE": "虚构站"},
        {"GUID": "received", "REGISTER_SITE": "虚构站", "SEND_SITE": "邵阳操作场"},
    ], account_id="rh", account_label="操作场账号", source_direction="received")
    fake = platform({"rh": rows})
    live, _ = _live(fake)
    result = live.open_problems(["rh"])
    assert result["failures"] == []
    assert [(row["external_id"], row["registered_site"], row["notify_site"]) for row in result["records"]] == [
        ("sent", "邵阳操作场", "虚构站"), ("received", "虚构站", "邵阳操作场")]
    cached = live.read({"account_id": "rh", "external_id": "sent", "source_direction": "received"})
    assert cached["registered_site"] == "邵阳操作场" and "raw" not in cached
    assert len(fake.queries) == 2


def test_live_problems_continue_past_a_page_hidden_by_the_center_site_filter(platform, monkeypatch):
    monkeypatch.setattr(problem_live, "PAGE_SIZE", 1)
    fake = platform({})
    pages = []

    def query(session, params):
        page = params["filters"]["page"]
        pages.append(page)
        rows = [] if page == 1 else [{**_row("incoming"), "registered_site": "虚构站"}]
        return {"rows": rows, "stats": {"total": 2, "site_hidden": 1 if page == 1 else 0}}

    monkeypatch.setattr(problem_page, "_ronghui_query", query)
    live, _ = _live(fake)
    result = live.open_problems(["rh"])
    assert pages == [1, 2] and result["failures"] == []
    assert [row["external_id"] for row in result["records"]] == ["incoming"]


def test_every_page_is_read_and_a_missing_total_fails_instead_of_guessing(platform, monkeypatch):
    monkeypatch.setattr(problem_live, "PAGE_SIZE", 2)
    fake = platform({"rh": [_row(str(i)) for i in range(5)]})
    live, _ = _live(fake)
    assert len(live.open_problems(["rh"])["records"]) == 5 and len(fake.queries) == 3

    class NoTotal(Platform):
        def query(self, system):
            return lambda session, params: {"rows": [], "stats": {}}

    monkeypatch.setattr(problem_page, "_ronghui_query", NoTotal({}).query("ronghui"))
    failed = LiveProblems(lambda account_id: ACCOUNTS[account_id], open_session=fake.open_session).open_problems(["rh"])
    assert failed["records"] == [] and "没有返回问题件总数" in failed["failures"][0]["message"]


def test_one_failing_account_is_reported_and_does_not_hide_the_others(platform, monkeypatch):
    fake = platform({"yd": [_row("b", account="yd", direction="query")]})

    def broken(session, params):
        raise TMSAuthStateError("AUTH_REQUIRED", "login page")

    monkeypatch.setattr(problem_page, "_ronghui_query", broken)
    live, _ = _live(fake)
    result = live.open_problems(["rh", "yd", "gone"])
    assert [row["external_id"] for row in result["records"]] == ["b"]
    messages = {item["account_id"]: item["message"] for item in result["failures"]}
    assert "登录已失效" in messages["rh"] and "gone" in messages


def test_one_problem_is_read_by_waybill_from_its_registration_day(platform):
    fake = platform({"rh": [_row("a"), _row("x")]})
    live, _ = _live(fake)
    row = live.read({"account_id": "rh", "external_id": "a", "source_direction": "received", "waybill_no": "Wa",
                     "registered_at": "2026-11-20 08:00"}, True)
    assert row["external_id"] == "a"
    assert (fake.queries[0][2]["q"], fake.queries[0][2]["date_from"]) == ("Wa", "2026-11-20")
    with pytest.raises(ProblemReadError, match="缺少运单号"):
        live.read({"account_id": "rh", "external_id": "a", "source_direction": "received"}, True)
    with pytest.raises(ProblemReadError, match="查不到"):
        live.read({"account_id": "rh", "external_id": "nope", "source_direction": "received", "waybill_no": "Wa"}, True)
    with pytest.raises(ProblemReadError, match="不是融辉或韵达"):
        LiveProblems(lambda account_id: {"account_id": account_id, "system": "r13"},
                     open_session=fake.open_session).read({"account_id": "r", "external_id": "a",
                                                           "source_direction": "received", "waybill_no": "Wa"})


def test_learning_scan_keeps_only_recent_ronghui_replies_from_our_site(platform, monkeypatch):
    monkeypatch.setattr(problem_live, "_today", lambda: __import__("datetime").date(2026, 12, 4))
    rows = {"rh": [_row("ours", reply="已安排派送", updated="2026-12-03 18:00"),
                   _row("other_site", reply="下属网点回的", notify_site="大祥站", updated="2026-12-03 18:00"),
                   _row("old", reply="很久以前", updated="2026-11-20 18:00"),
                   _row("open", reply="")],
            "yd": [_row("yunda", account="yd", direction="query", reply="韵达回复")]}
    fake = platform(rows)
    live, _ = _live(fake)
    result = live.own_replies(["rh", "yd"], 3)
    assert [row["external_id"] for row in result["records"]] == ["ours"]
    assert {system for system, _, _ in fake.queries} == {"ronghui"}  # 韵达 waits for a verified reply-author field
