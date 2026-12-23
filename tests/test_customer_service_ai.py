"""Customer-service AI phase 1: advice validation, the Agent service and the case repository (fake model, no database)."""
from __future__ import annotations

import threading

import asyncio
import json

import pytest

from agent.ai_tasks import AITaskGateway
from agent.customer_service_ai import CustomerServiceAIService, EvidenceProvider, ProblemSource
from shared.customer_service_ai import (
    ADVICE_CASE_THRESHOLD,
    CustomerServiceAIError,
    CustomerServiceAIRepository,
    mask_address,
    mask_phones,
    problem_key,
    problem_needs_reply,
    rank_similar_cases,
    validate_suggestion,
)
from shared.identity_routes import agent_permission

EVIDENCE = "单号 YD4312891203；轨迹 2026-11-08 21:05:00 到达大祥站"
KW = {"scenario_ids": ["urge", "undelivered", "damage"], "evidence_ids": ["E1", "E2"], "knowledge_ids": ["K1"],
      "evidence_text": EVIDENCE}


def _answer(**overrides):
    base = {"scenario": "undelivered", "confidence": 0.86, "evidence_refs": ["E2"], "knowledge_refs": [],
            "reply": "您好，该件 11-08 21:05 已到达大祥站，正在安排派送，请保持电话畅通。", "reason": "到站未派送"}
    return {**base, **overrides}


def test_validation_accepts_a_reply_built_from_the_evidence():
    result = validate_suggestion(_answer(), **KW)
    assert result["confidence"] == "0.86" and result["scenario"] == "undelivered"
    assert validate_suggestion(_answer(reply=None, evidence_refs=[]), **KW)["reply"] is None


@pytest.mark.parametrize("overrides", [
    {"scenario": "made_up"},
    {"confidence": 1.2},
    {"confidence": "high"},
    {"evidence_refs": ["E9"]},
    {"knowledge_refs": ["K2"]},
    {"reason": ""},
    {"reply": "您好，保证今天送到。"},
    {"reply": "您好，该件 11-09 08:30 已在派送。"},
    {"reply": "您好，单号 YD9999999999 已到站。"},
    {"reply": "您好，正在安排派送。", "evidence_refs": []},
    {"reply": "x" * 301},
])
def test_validation_refuses_open_or_unfounded_answers(overrides):
    with pytest.raises(ValueError):
        validate_suggestion(_answer(**overrides), **KW)
    with pytest.raises(ValueError):
        validate_suggestion(["not", "an", "object"], **KW)


def test_masking_and_problem_keys():
    assert mask_phones("电话 13912348826") == "电话 139****8826"
    assert mask_address("大祥区宝庆路12号3栋") == "大祥区宝庆路#号#栋"
    assert problem_key(" s1 ", "e1", "received") == ("s1", "e1", "received")
    with pytest.raises(CustomerServiceAIError):
        problem_key("", "e1", "received")


def test_customer_service_permission_covers_the_ai_routes():
    assert agent_permission("POST", "/internal/v1/admin/customer-service/ai/suggest") == "customer_service:view"
    assert agent_permission("POST", "/internal/v1/admin/customer-service/ai/cases") == "customer_service:operate"


SCENARIOS = [
    {"scenario_id": "urge", "name": "催件 / 查件", "hint": "h", "tier": "L1", "locked": False, "case_count": 5},
    {"scenario_id": "undelivered", "name": "未派送 / 滞留", "hint": "h", "tier": "L0", "locked": False, "case_count": 1},
    {"scenario_id": "damage", "name": "破损", "hint": "h", "tier": "L1", "locked": True, "case_count": 9},
]
PROBLEM = {"account_id": "s1", "external_id": "e1", "source_direction": "received", "platform": "yunda",
           "waybill_no": "YD4312891203", "status": "待处理", "resolved": False, "problem_type": "物流停滞",
           "problem_text": "两天没更新，电话 13912348826", "reply_text": "", "updated_at": ""}


class FakeRepo:
    def __init__(self, candidates=()):
        self.saved, self.cases, self.suggestions = [], [], {}
        self.candidates = list(candidates)
        self.lease = threading.Lock()
        self.runs = {}

    def suggestion_lease(self, identity):
        assert self.lease.acquire(timeout=3)
        return self.lease

    def latest_advice(self, identity):
        for row in reversed(self.saved):
            if tuple(row[k] for k in ("platform", "account_id", "external_id", "source_direction")) == identity:
                run = self.runs[row["suggestion_id"]]
                return {**row, **run, "result_json": run.get("result"), "reuse_json": row.get("reuse"),
                        "knowledge_json": row["knowledge"], "evidence_json": row["evidence"]}

    def save_reuse_metadata(self, suggestion_id, metadata):
        next(row for row in self.saved if row["suggestion_id"] == suggestion_id)["reuse"] = metadata

    def cases_by_ids(self, ids):
        return [row for row in self.candidates if row["case_id"] in ids]

    def similar_case_candidates(self, problem):
        return [dict(item) for item in self.candidates]

    def templates(self, statuses=()):
        return []

    def flag_knowledge_change(self, seen):
        return []

    def drafting_eligible(self, scenario_id):
        return False

    def scenario_stats(self):
        return [{"scenario_id": "urge", "name": "催件", "tier": "L1", "locked": False, "case_count": 5, "recent_cases": 4,
                 "adopted": 3, "edited": 1, "unused": 0, "adoption_rate": 0.75},
                {"scenario_id": "damage", "name": "破损", "tier": "L0", "locked": True, "case_count": 0, "recent_cases": 0,
                 "adopted": 0, "edited": 0, "unused": 0, "adoption_rate": None}]

    def scenarios(self):
        return [dict(row) for row in SCENARIOS]

    def save_suggestion(self, row):
        self.saved.append(row)
        self.suggestions[row["suggestion_id"]] = {**row, "evidence_json": json.dumps(row["evidence"])}

    def get_suggestion(self, suggestion_id):
        return self.suggestions.get(suggestion_id)

    def record_case(self, case):
        self.cases.append(case)
        return {"case_id": len(self.cases), "replayed": False}

    def latest_suggestions(self, keys):
        return {}


class FakeLLM:
    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def public_status(self):
        return {"configured": True, "provider": "deepseek", "model": "fake", "config_version_id": 1}

    async def chat(self, messages, **kwargs):
        self.calls.append(messages)
        return {"content": json.dumps(self.answer, ensure_ascii=False)}


class FakeAudit:
    def __init__(self):
        self.outcomes = []

    def record_run(self, run):
        if hasattr(self, "runs"):
            self.runs[run["run_id"]] = run

    def record_outcome(self, run_id, *, outcome, actor_id):
        self.outcomes.append((run_id, outcome, actor_id))
        return True


async def _tracking(problem):
    return [{"source": "物流轨迹", "text": "2026-11-08 21:05:00 到达大祥站，电话 13800001111"}]


async def _broken(problem):
    raise RuntimeError("Authorization: Bearer secret")


async def _slow(problem):
    await asyncio.sleep(5)
    return []


class FakeProblems:
    """The original platform, as the live reader would return it."""

    def __init__(self, records=(PROBLEM,), failures=(), own=()):
        self.records = [dict(row) for row in records]
        self.failures = list(failures)
        self.own = [dict(row) for row in own]
        self.reads = []

    async def read(self, ref, fresh):
        self.reads.append((dict(ref), fresh))
        for row in self.records:
            if (row["account_id"], row["external_id"], row["source_direction"]) == (
                    ref["account_id"], ref["external_id"], ref["source_direction"]):
                return dict(row)
        raise CustomerServiceAIError("PROBLEM_READ_FAILED", "原平台按运单号查不到这条问题件")

    async def open_problems(self, account_ids, fresh):
        self.opened = (list(account_ids), fresh)
        return {"records": [dict(row) for row in self.records if row["account_id"] in account_ids],
                "failures": list(self.failures)}

    async def own_replies(self, days):
        return {"records": [dict(row) for row in self.own], "failures": list(self.failures)}

    def source(self, default_accounts=("s1",)):
        return ProblemSource(read=self.read, open_problems=self.open_problems, own_replies=self.own_replies,
                             default_accounts=default_accounts)


def _service(answer, repo=None, audit=None, problems=None):
    repo = repo or FakeRepo()
    audit = audit or FakeAudit()
    audit.runs = repo.runs
    problems = problems or FakeProblems()
    service = CustomerServiceAIService(
        repo, AITaskGateway(FakeLLM(answer), audit),
        evidence_providers=(EvidenceProvider("物流轨迹", _tracking), EvidenceProvider("运单库", _broken),
                            EvidenceProvider("仓库扫描", _slow, timeout_seconds=0.05)),
        audit=audit, problems=problems.source(),
    )
    return service, repo, audit


def test_new_scenario_keeps_the_draft_on_record_but_withholds_it():
    service, repo, _ = _service(_answer())
    result = asyncio.run(service.suggest("s1", "e1", "received", actor_id="admin-1"))
    assert result["scenario"]["tier"] == "L0" and result["reply"] is None and result["draft_withheld"] is True
    assert repo.saved[0]["reply_text"] and repo.saved[0]["scenario_id"] == "undelivered"
    assert result["unavailable"] == ["运单库：暂时无法读取", "仓库扫描：查询超时"]
    assert "13800001111" not in json.dumps(result["evidence"], ensure_ascii=False)
    assert [item["id"] for item in result["evidence"]] == ["E1", "E2"] and result["evidence"][1]["cited"] is True


def test_mature_scenario_shows_the_draft_and_the_model_sees_masked_evidence():
    service, _, _ = _service(_answer(scenario="urge"))
    result = asyncio.run(service.suggest("s1", "e1", "received"))
    assert result["scenario"]["tier"] == "L1" and result["reply"].startswith("您好")
    sent = service._gateway._llm.calls[0][1]["content"]
    assert "13912348826" not in sent and "139****8826" in sent


def test_model_failure_is_mapped_without_saving_advice():
    service, repo, _ = _service({"scenario": "nope"})
    with pytest.raises(CustomerServiceAIError) as refused:
        asyncio.run(service.suggest("s1", "e1", "received"))
    assert refused.value.code == "CS_AI_INVALID" and repo.saved == []


def test_cases_record_how_the_advice_was_used():
    service, repo, audit = _service(_answer(scenario="urge"))
    advice = asyncio.run(service.suggest("s1", "e1", "received"))
    common = {"account_id": "s1", "external_id": "e1", "source_direction": "received", "prob_status": "已处理",
              "suggestion_id": advice["suggestion_id"], "actor_id": "admin-1"}
    adopted = asyncio.run(service.record_case(request_id="r1", reply_text=advice["reply"], **common))
    edited = asyncio.run(service.record_case(request_id="r2", reply_text="您好，已安排派送。", **common))
    manual = asyncio.run(service.record_case(request_id="r3", reply_text="人工回复", **{**common, "suggestion_id": None}))
    assert (adopted["suggestion_use"], edited["suggestion_use"], manual["suggestion_use"]) == ("adopted", "edited", "none")
    assert repo.cases[0]["scenario_id"] == "urge" and repo.cases[2]["scenario_id"] is None
    assert repo.cases[0]["evidence"][0]["id"] == "E1"
    assert [outcome for _, outcome, _ in audit.outcomes] == ["ADOPTED", "EDITED"]
    with pytest.raises(CustomerServiceAIError):
        asyncio.run(service.record_case(request_id="r4", reply_text=" ", **common))


def test_case_for_new_scenario_counts_without_marking_advice_used():
    service, repo, audit = _service(_answer())
    advice = asyncio.run(service.suggest("s1", "e1", "received"))
    result = asyncio.run(service.record_case(request_id="r1", account_id="s1", external_id="e1", source_direction="received",
                                             reply_text="人工回复", prob_status="已处理",
                                             suggestion_id=advice["suggestion_id"], actor_id="a"))
    assert result["suggestion_use"] == "none" and repo.cases[0]["scenario_id"] == "undelivered" and audit.outcomes == []


def test_case_with_a_foreign_suggestion_is_refused():
    service, repo, _ = _service(_answer(scenario="urge"))
    advice = asyncio.run(service.suggest("s1", "e1", "received"))
    repo.suggestions[advice["suggestion_id"]]["external_id"] = "other"
    with pytest.raises(CustomerServiceAIError) as refused:
        asyncio.run(service.record_case(request_id="r1", account_id="s1", external_id="e1", source_direction="received",
                                        reply_text="x", prob_status="", suggestion_id=advice["suggestion_id"], actor_id="a"))
    assert refused.value.code == "SUGGESTION_MISMATCH"


class _Cursor:
    def __init__(self, fetch_rows=()):
        self.executed = []
        self.fetch_rows = list(fetch_rows)
        self.description = [("case_id",), ("account_id",), ("external_id",), ("source_direction",)]
        self.lastrowid = 41

    def execute(self, sql, params=()):
        self.executed.append((sql, params))

    def fetchall(self):
        rows, self.fetch_rows = self.fetch_rows, []
        return rows

    def close(self):
        pass


class _Connection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.committed = False

    def cursor(self):
        return self._cursor

    def commit(self):
        self.committed = True

    def rollback(self):
        pass

    def close(self):
        pass


CASE = {"request_id": "r1", "account_id": "s1", "external_id": "e1", "source_direction": "received",
        "platform": "yunda", "waybill_no": "YD1", "problem_type": "催件", "problem_text": "t", "scenario_id": "urge",
        "suggestion_id": None, "suggestion_use": "none", "reply_text": "回复", "prob_status": "已处理",
        "evidence": None, "actor_id": "a"}


def test_repository_counts_a_new_case_and_promotes_the_scenario():
    cursor = _Cursor()
    result = CustomerServiceAIRepository(lambda: _Connection(cursor)).record_case(CASE)
    assert result == {"case_id": 41, "replayed": False}
    update_sql, update_params = cursor.executed[-1]
    assert update_sql.startswith("UPDATE cs_scenarios SET case_count=case_count+1")
    assert update_params == ("L0", ADVICE_CASE_THRESHOLD, "L1", "urge")


def test_repository_replays_the_same_request_and_refuses_reuse():
    cursor = _Cursor(fetch_rows=[(7, "s1", "e1", "received")])
    assert CustomerServiceAIRepository(lambda: _Connection(cursor)).record_case(CASE) == {"case_id": 7, "replayed": True}
    assert not any(sql.startswith("INSERT") for sql, _ in cursor.executed)
    cursor = _Cursor(fetch_rows=[(7, "s1", "e2", "received")])
    with pytest.raises(CustomerServiceAIError) as reused:
        CustomerServiceAIRepository(lambda: _Connection(cursor)).record_case(CASE)
    assert reused.value.code == "REQUEST_ID_REUSED"


# ---- Phase 2: similar cases, learning stats, pending rule ----

CANDIDATES = [
    {"case_id": 1, "account_id": "s9", "external_id": "x1", "source_direction": "received", "problem_type": "物流停滞",
     "problem_text": "两天没更新了，件是不是丢了", "reply_text": "您好，已联系分拨核实，今天内答复。", "suggestion_use": "edited",
     "scenario_name": "未派送 / 滞留", "created_at": "2026-11-08 10:00:00"},
    {"case_id": 2, "account_id": "s9", "external_id": "x2", "source_direction": "received", "problem_type": "改址",
     "problem_text": "客户要求改地址到另一个小区", "reply_text": "您好，已登记改址。", "suggestion_use": "none",
     "scenario_name": "改址", "created_at": "2026-11-07 10:00:00"},
    {"case_id": 3, "account_id": "s1", "external_id": "e1", "source_direction": "received", "problem_type": "物流停滞",
     "problem_text": "两天没更新", "reply_text": "同一件的旧回复", "suggestion_use": "none", "created_at": "2026-11-06"},
]


def test_similar_cases_rank_by_text_and_type_and_skip_the_same_problem():
    ranked = rank_similar_cases(PROBLEM, CANDIDATES)
    assert [case["case_id"] for case in ranked] == [1]
    assert ranked[0]["similarity"] >= 0.3


def test_validation_accepts_only_given_case_refs():
    assert validate_suggestion(_answer(case_refs=["C1"]), **{**KW, "case_ids": ["C1"]})["case_refs"] == ["C1"]
    with pytest.raises(ValueError):
        validate_suggestion(_answer(case_refs=["C2"]), **{**KW, "case_ids": ["C1"]})


def test_advice_shows_the_similar_cases_the_model_used_without_their_facts():
    answer = _answer(scenario="urge", case_refs=["C1"])
    service, _, _ = _service(answer, repo=FakeRepo(CANDIDATES))
    result = asyncio.run(service.suggest("s1", "e1", "received"))
    assert [(case["id"], case["cited"]) for case in result["cases"]] == [("C1", True)]
    sent = json.loads(service._gateway._llm.calls[0][1]["content"])
    assert sent["cases"][0]["reply"].startswith("您好，已联系分拨")
    assert "case_id" not in sent["cases"][0] and "别的件" in service._gateway._llm.calls[0][0]["content"]


def test_learning_stats_total_the_adoption_rate():
    service, _, _ = _service(_answer())
    stats = asyncio.run(service.stats())
    assert stats["totals"] == {"cases": 4, "adopted": 3, "edited": 1, "adoption_rate": 0.75}


@pytest.mark.parametrize(("row", "expected"), [
    ({"status": "待处理", "reply_text": "", "resolved": False}, True),
    ({"status": "未回复", "reply_text": "暂无回复", "resolved": False}, True),
    ({"status": "待处理", "reply_text": "已安排派送", "resolved": False}, False),
    ({"status": "已处理", "reply_text": "", "resolved": False}, False),
    ({"status": "待处理", "reply_text": "", "resolved": True}, False),
    ({"status": "", "reply_text": "", "resolved": False}, False),
])
def test_pending_rule_matches_the_page(row, expected):
    assert problem_needs_reply(row) is expected


class _StatsCursor(_Cursor):
    def __init__(self, rows):
        super().__init__(fetch_rows=rows)
        self.description = [(name,) for name in ("scenario_id", "name", "tier", "locked", "case_count", "adopted",
                                                 "edited", "unused", "platform", "recent_cases")]


def test_repository_stats_compute_rates_only_when_advice_was_shown():
    cursor = _StatsCursor([("urge", "催件", "L1", 0, 7, 3, 1, 2, 1, 6), ("damage", "破损", "L0", 1, 0, 0, 0, 0, 0, 0)])
    stats = CustomerServiceAIRepository(lambda: _Connection(cursor)).scenario_stats()
    assert stats[0]["adoption_rate"] == 0.75 and stats[0]["platform"] == 1 and stats[1]["adoption_rate"] is None and stats[1]["locked"] is True
    assert "INTERVAL %s DAY" in cursor.executed[0][0] and cursor.executed[0][1] == (30,)


def test_repository_candidate_query_is_bounded_to_the_platform():
    cursor = _Cursor()
    cursor.description = [("case_id",)]
    CustomerServiceAIRepository(lambda: _Connection(cursor)).similar_case_candidates(PROBLEM)
    sql, params = cursor.executed[0]
    assert "c.platform=%s" in sql and params[0] == "yunda" and params[-1] == 60


# ---- Phase 3: templates ----

from shared.customer_service_ai import (  # noqa: E402
    DISTILL_MIN_CASES,
    template_applied,
    validate_reply_template,
    validate_template_draft,
)

TEMPLATE_TEXT = "您好，该件 {到站时间} 已到达 {网点}，今天会安排派送，请保持电话畅通。"


def test_reply_templates_keep_facts_in_slots_and_make_no_promises():
    assert validate_reply_template(TEMPLATE_TEXT)[1] == ["到站时间", "网点"]
    for bad in ("您好，11-08 21:05 已到站。", "您好，保证今天到。", "您好，{网点", "", "x" * 301,
                "".join(f"{{槽{i}}}" for i in range(7))):
        with pytest.raises(ValueError):
            validate_reply_template(bad)


def test_template_applied_checks_the_fixed_wording_in_order():
    assert template_applied("您好，该件 11-08 21:05 已到达大祥站，今天会安排派送，请保持电话畅通。", TEMPLATE_TEXT)
    assert not template_applied("您好，大祥站今天会安排派送。", TEMPLATE_TEXT)


DRAFT = {"consistent": True, "name": "到站未派送", "conditions": ["已到达派送网点", "没有派件扫描"],
         "evidence_needed": ["物流轨迹"], "reply_template": TEMPLATE_TEXT, "action": "回复客户",
         "note": "C4 额外承诺了时间", "consistent_case_refs": ["C1", "C2", "C3"], "knowledge_refs": ["K1"]}
DRAFT_KW = {"case_ids": ["C1", "C2", "C3", "C4"], "knowledge_ids": ["K1"], "evidence_sources": ["问题件", "物流轨迹"]}


def test_template_drafts_need_three_agreeing_cases_and_known_sources():
    assert validate_template_draft(DRAFT, **DRAFT_KW)["slots"] == ["到站时间", "网点"]
    assert validate_template_draft({"consistent": False, "note": "各网点做法不同"}, **DRAFT_KW)["consistent"] is False
    for overrides in ({"consistent_case_refs": ["C1", "C2"]}, {"consistent_case_refs": ["C1", "C2", "C9"]},
                      {"evidence_needed": ["监控录像"]}, {"knowledge_refs": ["K2"]}, {"conditions": []},
                      {"reply_template": "您好，保证送到"}, {"consistent": "yes"}, {"name": ""}):
        with pytest.raises(ValueError):
            validate_template_draft({**DRAFT, **overrides}, **DRAFT_KW)
    with pytest.raises(ValueError):
        validate_template_draft({"consistent": False}, **DRAFT_KW)


ACTIVE = {"template_id": "t-1", "scenario_id": "urge", "version": 2, "status": "active", "name": "到站未派送",
          "conditions": ["已到达派送网点"], "reply_template": TEMPLATE_TEXT}


class TemplateRepo(FakeRepo):
    def __init__(self, templates=(), eligible=True, cases=()):
        super().__init__()
        self._templates = [dict(row) for row in templates]
        self.eligible = eligible
        self.flagged, self.drafts, self.reviews = [], [], []
        self._cases = list(cases)

    def templates(self, statuses=()):
        return [dict(row) for row in self._templates if not statuses or row["status"] in statuses]

    def flag_knowledge_change(self, seen):
        self.flagged.append(dict(seen))
        return []

    def drafting_eligible(self, scenario_id):
        return self.eligible

    def scenario_cases(self, scenario_id, limit=12):
        return [dict(row) for row in self._cases]

    def save_template_draft(self, draft):
        self.drafts.append(draft)

    def review_template(self, template_id, **kwargs):
        self.reviews.append((template_id, kwargs))
        return {"template_id": template_id}

    def cases_by_ids(self, ids):
        return []


def test_reply_following_an_approved_template_is_tier_l2():
    reply = "您好，该件 11-08 21:05 已到达大祥站，今天会安排派送，请保持电话畅通。"
    service, _, _ = _service(_answer(scenario="urge", reply=reply), repo=TemplateRepo([ACTIVE]))
    result = asyncio.run(service.suggest("s1", "e1", "received"))
    assert result["scenario"]["tier"] == "L2" and result["template"]["id"] == "t-1"
    sent = json.loads(service._gateway._llm.calls[0][1]["content"])
    assert sent["templates"][0]["reply_template"] == TEMPLATE_TEXT


def test_reply_ignoring_the_template_is_flagged_and_stays_advice():
    service, _, _ = _service(_answer(scenario="urge"), repo=TemplateRepo([ACTIVE]))
    result = asyncio.run(service.suggest("s1", "e1", "received"))
    assert result["scenario"]["tier"] == "L1" and result["template"] is None and result["template_not_followed"] is True


def test_templates_under_review_are_not_used():
    service, _, _ = _service(_answer(scenario="urge"), repo=TemplateRepo([{**ACTIVE, "status": "review"}]))
    result = asyncio.run(service.suggest("s1", "e1", "received"))
    assert result["template"] is None and result["template_not_followed"] is False
    assert json.loads(service._gateway._llm.calls[0][1]["content"])["templates"] == []


def test_knowledge_edit_times_are_checked_against_templates():
    async def knowledge(problem):
        return [{"source": "知识库 · 规定", "text": "到站 12 小时须说明原因", "document_id": "doc-1", "updated_at": "1731000000"}]

    repo = TemplateRepo()
    audit = FakeAudit()
    service = CustomerServiceAIService(repo, AITaskGateway(FakeLLM(_answer(scenario="urge", reply=None, evidence_refs=[])), audit),
                                       knowledge=EvidenceProvider("飞书知识库", knowledge), audit=audit,
                                       problems=FakeProblems().source())
    asyncio.run(service.suggest("s1", "e1", "received"))
    assert repo.flagged == [{"doc-1": "1731000000"}]


CASE_ROWS = [{"case_id": index, "problem_type": "催件", "problem_text": f"什么时候到 {index}",
              "reply_text": "您好，该件已到达大祥站，今天会安排派送。", "suggestion_use": "edited", "created_at": "2026-11-08",
              "knowledge": [{"source": "规定", "document_id": "doc-1", "updated_at": "1", "text": "条款"}]}
             for index in range(1, 6)]


def test_distill_stores_a_draft_from_agreeing_cases():
    answer = {**DRAFT, "consistent_case_refs": ["C1", "C2", "C3"], "evidence_needed": ["物流轨迹"], "knowledge_refs": ["K1"]}
    repo = TemplateRepo(cases=CASE_ROWS)
    service, _, _ = _service(answer, repo=repo)
    result = asyncio.run(service.distill("urge"))
    assert result["drafted"] is True
    draft = repo.drafts[0]
    assert draft["source_case_ids"] == [1, 2, 3] and draft["cases_total"] == 5 and draft["cases_consistent"] == 3
    assert draft["knowledge"] == [{"source": "规定", "url": None, "document_id": "doc-1", "updated_at": "1"}]


def test_distill_keeps_nothing_when_cases_disagree_or_scenario_is_locked():
    repo = TemplateRepo(cases=CASE_ROWS)
    service, _, _ = _service({"consistent": False, "note": "做法不同"}, repo=repo)
    assert asyncio.run(service.distill("urge"))["drafted"] is False and repo.drafts == []
    assert asyncio.run(service.distill("damage"))["reason"] == "scenario_locked_or_unknown"


def test_recording_a_case_schedules_distillation_in_the_background():
    answer = _answer(scenario="urge")
    repo = TemplateRepo(cases=CASE_ROWS)
    service, _, _ = _service(answer, repo=repo)

    async def flow():
        advice = await service.suggest("s1", "e1", "received")
        service._gateway._llm.answer = {**DRAFT, "consistent_case_refs": ["C1", "C2", "C3"], "evidence_needed": ["物流轨迹"],
                                        "knowledge_refs": []}
        await service.record_case(request_id="r1", account_id="s1", external_id="e1", source_direction="received",
                                  reply_text=advice["reply"], prob_status="已处理", suggestion_id=advice["suggestion_id"],
                                  actor_id="a")
        await asyncio.gather(*list(service._background))

    asyncio.run(flow())
    assert len(repo.drafts) == 1


def test_review_validates_edits_before_saving():
    repo = TemplateRepo()
    service, _, _ = _service(_answer(), repo=repo)
    with pytest.raises(CustomerServiceAIError):
        asyncio.run(service.review_template("t-1", action="approve", actor_id="a", reply_template="您好，保证送到"))
    with pytest.raises(CustomerServiceAIError):
        asyncio.run(service.review_template("t-1", action="approve", actor_id="a", conditions=[]))
    asyncio.run(service.review_template("t-1", action="approve", actor_id="a", reply_template=TEMPLATE_TEXT,
                                        conditions=[" 已到站 ", ""]))
    assert repo.reviews[0][1]["conditions"] == ["已到站"]


class _ScriptCursor(_Cursor):
    """Returns queued result sets, one per SELECT."""

    def __init__(self, results):
        super().__init__()
        self.results = list(results)

    def execute(self, sql, params=()):
        self.executed.append((sql, params))
        if sql.lstrip().startswith("SELECT"):
            names, rows = self.results.pop(0)
            self.description = [(name,) for name in names]
            self.fetch_rows = rows


def _repo(results):
    cursor = _ScriptCursor(results)
    return CustomerServiceAIRepository(lambda: _Connection(cursor)), cursor


@pytest.mark.parametrize(("scenario", "templates", "expected"), [
    ([(0, DISTILL_MIN_CASES)], [], True),
    ([(0, DISTILL_MIN_CASES - 1)], [], False),
    ([(1, 50)], [], False),
    ([(0, 9)], [("draft", None)], False),
    ([(0, 9)], [("rejected", 6)], False),
    ([(0, 11)], [("rejected", 6)], True),
])
def test_drafting_eligibility(scenario, templates, expected):
    repo, _ = _repo([(("locked", "case_count"), scenario), (("status", "rejected_case_count"), templates)])
    assert repo.drafting_eligible("urge") is expected


def test_review_transitions_respect_the_current_state():
    repo, cursor = _repo([(("template_id", "scenario_id", "status", "knowledge_json"), [("t-1", "urge", "active", "[]")])])
    with pytest.raises(CustomerServiceAIError) as changed:
        repo.review_template("t-1", action="approve", actor_id="a")
    assert changed.value.code == "TEMPLATE_STATE_CHANGED"
    with pytest.raises(CustomerServiceAIError):
        repo.review_template("t-1", action="delete", actor_id="a")


def test_flag_knowledge_change_moves_active_templates_to_review():
    knowledge = json.dumps([{"title": "派送规定", "document_id": "doc-1", "updated_at": "100"}])
    repo, cursor = _repo([(("template_id", "knowledge_json"), [("t-1", knowledge), ("t-2", "[]")])])
    assert repo.flag_knowledge_change({"doc-1": "200"}) == ["t-1"]
    update_sql, params = cursor.executed[-1]
    assert update_sql.startswith("UPDATE cs_templates SET status='review'") and "派送规定" in params[1]
    assert json.loads(params[0])[0]["changed_to"] == "200"


# ---- 2026-12-04: one source — problems are read live from the original platform ----

from datetime import datetime, timedelta, timezone  # noqa: E402

from agent.customer_service_ai import run_daily_learning, seconds_until  # noqa: E402


def test_advice_reads_the_problem_live_and_reports_a_platform_failure():
    problems = FakeProblems()
    service, _, _ = _service(_answer(scenario="urge"), problems=problems)
    asyncio.run(service.suggest("s1", "e1", "received", waybill_no=PROBLEM["waybill_no"], registered_at="2026-11-08 10:00"))
    assert problems.reads[0] == ({"account_id": "s1", "external_id": "e1", "source_direction": "received",
                                  "waybill_no": PROBLEM["waybill_no"], "registered_at": "2026-11-08 10:00"}, True)
    with pytest.raises(CustomerServiceAIError) as missing:
        asyncio.run(service.suggest("s1", "gone", "received", waybill_no="YD1"))
    assert missing.value.code == "PROBLEM_READ_FAILED" and "查不到" in missing.value.message


def test_a_read_returning_another_problem_is_refused():
    class Wrong(FakeProblems):
        async def read(self, ref, fresh):
            return {**PROBLEM, "external_id": "other"}

    service, _, _ = _service(_answer(), problems=Wrong())
    with pytest.raises(CustomerServiceAIError) as wrong:
        asyncio.run(service.suggest("s1", "e1", "received"))
    assert wrong.value.code == "PROBLEM_READ_FAILED"


WAITING = [{**PROBLEM, "external_id": "late", "updated_at": "2026-12-04 09:00"},
           {**PROBLEM, "external_id": "early", "updated_at": "2026-12-03 08:00"},
           {**PROBLEM, "external_id": "done", "status": "已处理", "updated_at": "2026-12-01 08:00"}]


class AutoRepo(FakeRepo):
    def __init__(self, handled=(), reasked=()):
        super().__init__()
        self.handled = set(handled)
        self.reasked = list(reasked)
        self.revoke_calls = []

    def revoke_for_reasks(self, keys):
        self.revoke_calls.append(list(keys))
        return list(self.reasked)

    def auto_status(self, keys):
        return {key: "confirmed" for key in keys if key in self.handled}


def test_pending_lists_waiting_problems_oldest_first_with_failures():
    problems = FakeProblems(WAITING, failures=[{"account_id": "yunda_default", "message": "登录已失效"}])
    repo = AutoRepo()
    repo.auto_status = lambda *_: pytest.fail("pending does not need a second query")
    repo.latest_suggestions = lambda keys: {keys[0]: {
        "scenario_id": "s", "name": "合成场景", "scenario_tier": 1, "locked": False,
    }}
    service, _, _ = _service(_answer(), repo=repo, problems=problems)
    result = asyncio.run(service.pending())
    assert result["items"][0]["ai_scenario"] == {"id": "s", "name": "合成场景", "tier": 1, "locked": False}
    assert result["items"][1]["ai_scenario"] is None
    assert [item["external_id"] for item in result["items"]] == ["early", "late"] and result["total"] == 2
    assert result["failures"][0]["message"] == "登录已失效" and problems.opened == (["s1"], False)


def test_pending_filters_only_ronghui_yard_publishers_before_count_limit_and_scenario_lookup():
    rh = {**PROBLEM, "platform": "ronghui", "account_id": "rh", "registered_site": "虚构站"}
    problems = FakeProblems([
        {**rh, "external_id": "sent", "registered_site": "邵阳操作场", "updated_at": "2026-12-01"},
        {**rh, "external_id": "later", "updated_at": "2026-12-04"},
        {**PROBLEM, "external_id": "yd", "registered_site": "邵阳操作场", "updated_at": "2026-12-03"},
        {**rh, "external_id": "received", "notify_site": "邵阳操作场", "updated_at": "2026-12-02"},
    ])
    repo = AutoRepo()

    def scenarios(keys):
        assert keys == [("rh", "received", "received"), ("s1", "yd", "received")]
        return {}

    repo.latest_suggestions = scenarios
    service = CustomerServiceAIService(repo, AITaskGateway(FakeLLM(_answer()), FakeAudit()),
                                       problems=problems.source(("rh", "s1")))
    result = asyncio.run(service.pending(limit=2))
    assert result["failures"] == [] and result["total"] == 3
    assert [row["external_id"] for row in result["items"]] == ["received", "yd"]
    assert all("registered_site" not in row for row in result["items"])
    candidates = asyncio.run(service.auto_candidates(["rh"], limit=3))
    assert [row["external_id"] for row in candidates["items"]] == ["sent", "received", "later"]


def test_pending_reports_missing_publishers_once_per_account_and_keeps_valid_rows():
    rh = {**PROBLEM, "platform": "ronghui", "account_id": "rh"}
    unavailable = {"account_id": "other", "message": "登录已失效"}
    problems = FakeProblems([
        {**rh, "external_id": "missing"},
        {**rh, "external_id": "blank", "registered_site": " "},
        {**rh, "external_id": "valid", "registered_site": "虚构站"},
        {**rh, "account_id": "second", "external_id": "unknown"},
        {**rh, "account_id": "done", "external_id": "closed", "status": "已处理"},
    ], failures=[unavailable])
    service = CustomerServiceAIService(FakeRepo(), AITaskGateway(FakeLLM(_answer()), FakeAudit()),
                                       problems=problems.source(("rh", "second", "done", "other")))
    result = asyncio.run(service.pending())
    assert result["total"] == 1 and [row["external_id"] for row in result["items"]] == ["valid"]
    assert result["failures"][0] == unavailable
    assert [entry["account_id"] for entry in result["failures"][1:]] == ["rh", "second"]
    assert all("缺少发布网点" in entry["message"] for entry in result["failures"][1:])


def test_auto_candidates_read_fresh_revoke_reasks_and_skip_handled():
    repo = AutoRepo(handled={("s1", "early", "received")}, reasked=[{"waybill_no": "YD1", "platform": "yunda"}])
    problems = FakeProblems(WAITING)
    service, _, _ = _service(_answer(), repo=repo, problems=problems)
    result = asyncio.run(service.auto_candidates(["s1"], limit=5))
    assert problems.opened == (["s1"], True)
    assert [item["external_id"] for item in result["items"]] == ["late"]
    assert repo.revoke_calls == [[("s1", "early", "received"), ("s1", "late", "received")]]
    assert result["reasked"] == [{"waybill_no": "YD1", "platform": "yunda"}]


class LearnRepo(FakeRepo):
    def __init__(self, known=()):
        super().__init__()
        self.known = set(known)

    def learned_keys(self, keys):
        return {key for key in keys if key in self.known}


def test_learning_scan_stores_site_replies_once_and_never_as_adoption():
    own = [{**PROBLEM, "external_id": "r1", "reply_text": "您好，已安排派送。", "status": "已处理"},
           {**PROBLEM, "external_id": "r2", "reply_text": "您好，已联系收件人。"},
           {**PROBLEM, "external_id": "r3", "reply_text": "  "}]
    repo = LearnRepo(known={("s1", "r2", "received")})
    service, _, _ = _service({"scenario": "urge", "confidence": 0.9}, repo=repo, problems=FakeProblems(own=own))
    result = asyncio.run(service.learn_from_platform())
    assert (result["read"], result["new"], result["stored"], result["failed"]) == (2, 1, 1, 0)
    case = repo.cases[0]
    assert case["suggestion_use"] == "platform" and case["suggestion_id"] is None and case["scenario_id"] == "urge"
    assert case["actor_id"] == "learning_scan" and "139****8826" in case["problem_text"]
    again = asyncio.run(service.learn_from_platform())
    assert repo.cases[1]["request_id"] == case["request_id"] and again["stored"] == 1  # same id: the repository replays


def test_learning_scan_skips_answers_outside_the_catalog():
    own = [{**PROBLEM, "external_id": "r1", "reply_text": "您好"}]
    repo = LearnRepo()
    service, _, _ = _service({"scenario": "made_up", "confidence": 0.9}, repo=repo, problems=FakeProblems(own=own))
    result = asyncio.run(service.learn_from_platform())
    assert result["failed"] == 1 and repo.cases == []


def test_learning_scan_waits_until_half_past_nine_china_time():
    china = timezone(timedelta(hours=8))
    assert seconds_until(datetime(2026, 12, 4, 21, 0, tzinfo=china)) == 1800
    assert seconds_until(datetime(2026, 12, 4, 21, 30, tzinfo=china)) == 86400

    class Boom:
        calls = 0

        async def learn_from_platform(self):
            Boom.calls += 1
            raise RuntimeError("platform down")

    async def flow():
        task = asyncio.create_task(run_daily_learning(Boom(), clock=lambda: datetime(2026, 12, 4, 21, 29, 59, 999999,
                                                                                     tzinfo=china)))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(flow())
    assert Boom.calls >= 1  # a failed scan is logged and the loop keeps waiting for the next day


@pytest.mark.parametrize("templates", [[], [ACTIVE], [{**ACTIVE, "auto_enabled": True, "locked": True}],
                                      [{**ACTIVE, "auto_enabled": True, "status": "review"}]])
def test_auto_draft_without_an_authorized_template_does_no_evidence_or_model_work(templates):
    problems = FakeProblems()
    service, repo, _ = _service(_answer(), problems=problems, repo=TemplateRepo(templates))
    result = asyncio.run(service.auto_draft("s1", "e1", "received"))
    assert not result["eligible"] and not result["suggestion_id"] and "授权" in result["reason"]
    assert not problems.reads and not service._gateway._llm.calls and not repo.saved


def test_authorized_auto_draft_still_reads_evidence_and_checks_the_result():
    template = {**ACTIVE, "auto_enabled": True, "locked": False}
    service, repo, _ = _service(_answer(scenario="urge"), repo=TemplateRepo([template]))
    service._providers = (EvidenceProvider("物流轨迹", _tracking),)
    result = asyncio.run(service.auto_draft("s1", "e1", "received"))
    assert not result["eligible"] and "模板" in result["reason"]
    assert result["suggestion_id"] and len(repo.saved) == len(service._gateway._llm.calls) == 1


def test_balance_pause_precedes_evidence_but_keeps_manual_reply_recording_and_reask_checks():
    problems = FakeProblems()
    service, repo, _ = _service(_answer(), repo=AutoRepo(), problems=problems)
    llm = service._gateway._llm
    llm.public_status = lambda: {"configured": True, "balance_blocked": True}
    for invoke in (lambda: service.suggest("s1", "e1", "received"),
                   lambda: service.auto_draft("s1", "e1", "received"),
                   lambda: service.distill("urge"), service.learn_from_platform):
        with pytest.raises(CustomerServiceAIError, match="余额不足") as error:
            asyncio.run(invoke())
        assert error.value.code == "CS_AI_UNAVAILABLE"
    assert not problems.reads and not llm.calls
    asyncio.run(service.auto_candidates(["s1"], limit=5))
    assert repo.revoke_calls == [[("s1", "e1", "received")]]
    asyncio.run(service.record_case(request_id="manual", account_id="s1", external_id="e1",
                                    source_direction="received", reply_text="收到", prob_status="已处理",
                                    suggestion_id=None, actor_id="operator"))
    assert repo.cases[0]["reply_text"] == "收到" and not llm.calls


# ---- Unchanged live problems, shared manual and scheduled advice (migration 125) ----

_REUSE_KEY = ("s1", "e1", "received")
_AUTO_TEMPLATE = {**ACTIVE, "auto_enabled": True, "locked": False}
_AUTO_ANSWER = _answer(scenario="urge", reply="您好，该件 11-08 21:05 已到达大祥站，今天会安排派送，请保持电话畅通。")


def _reusable_service(repo=None, problems=None, answer=None):
    repo = repo or TemplateRepo([_AUTO_TEMPLATE])
    service, repo, _ = _service(answer or _AUTO_ANSWER, repo=repo, problems=problems)
    service._providers = (EvidenceProvider("物流轨迹", _tracking),)
    return service, repo, service._gateway._llm


@pytest.mark.parametrize("automatic", [False, True])
def test_one_hundred_reads_call_once_across_operators_restart_and_automation(automatic):
    async def flow():
        service, repo, llm = _reusable_service()
        checks = AutoRepo()
        repo.revoke_for_reasks, repo.auto_status = checks.revoke_for_reasks, checks.auto_status
        for i in range(100):
            if automatic:
                listing = await service.auto_candidates(["s1"], limit=5)
                candidate, = listing["items"]
                item = await service.auto_draft(candidate["account_id"], candidate["external_id"],
                                                candidate["source_direction"], waybill_no=candidate["waybill_no"])
                assert item["eligible"] and len(checks.revoke_calls) == i + 1
            else:
                item = await service.suggest(*_REUSE_KEY, actor_id=str(i % 2))
                assert item["reused"] is bool(i)
            assert item["suggestion_id"] == repo.saved[0]["suggestion_id"]
        assert len(llm.calls) == len(repo.runs) == len(repo.saved) == 1
        restarted, _, new_llm = _reusable_service(repo)
        manual = await restarted.suggest(*_REUSE_KEY, actor_id="another")
        scheduled = await restarted.auto_draft(*_REUSE_KEY)
        assert manual["reused"] and manual["suggestion_id"] == scheduled["suggestion_id"]
        assert len(repo.runs) == 1 and not new_llm.calls and not repo.cases
        forced = await restarted.suggest(*_REUSE_KEY, force_regenerate=True)
        assert forced["suggestion_id"] != manual["suggestion_id"] and not forced["reused"]
        assert (await restarted.suggest(*_REUSE_KEY))["suggestion_id"] == forced["suggestion_id"]
        assert len(repo.runs) == 2 and len(new_llm.calls) == 1

    asyncio.run(flow())


def test_twenty_simultaneous_readers_share_one_lookup_draft_and_audit_even_with_a_cancelled_waiter():
    async def flow():
        problems = FakeProblems()
        service, repo, llm = _reusable_service(problems=problems)
        entered, resume = asyncio.Event(), asyncio.Event()
        reads = []

        async def tracking(problem):
            reads.append(True)
            entered.set()
            await resume.wait()
            return await _tracking(problem)

        service._providers = (EvidenceProvider("物流轨迹", tracking),)
        owner = asyncio.create_task(service.suggest(*_REUSE_KEY))
        await asyncio.wait_for(entered.wait(), 3)
        readers = [asyncio.create_task(service.auto_draft(*_REUSE_KEY) if i % 2 else service.suggest(*_REUSE_KEY))
                   for i in range(20)]
        await asyncio.sleep(0.03)
        readers[-1].cancel()
        with pytest.raises(asyncio.CancelledError):
            await readers.pop()
        resume.set()
        results = await asyncio.gather(owner, *readers)
        assert len(results) == 20 and len({r["suggestion_id"] for r in results}) == 1
        assert len(problems.reads) == len(reads) == len(llm.calls) == len(repo.saved) == len(repo.runs) == 1
        assert not repo.lease.locked() and not service._flights._pending

    asyncio.run(flow())


def test_business_changes_regenerate_once_poll_timestamps_and_refresh_do_not():
    async def flow():
        problems = FakeProblems()
        service, repo, llm = _reusable_service(problems=problems)
        row = problems.records[0]
        extra = {"物流轨迹": "已到站", "仓库扫描": "已扫描", "运单库": "同城派送"}

        async def facts(problem):
            return [*(await _tracking(problem)), *({"source": k, "text": v} for k, v in extra.items())]

        service._providers = (EvidenceProvider("业务依据", facts),)
        first = await service.suggest(*_REUSE_KEY)
        row.update(updated_at="2030-12-02", account_label="新的显示名称")
        assert (await service.suggest(*_REUSE_KEY))["suggestion_id"] == first["suggestion_id"]
        for count, (obj, field, value) in enumerate([
                (row, "problem_text", "新增追问，什么时候能送到"), (extra, "物流轨迹", "已到达下一站"),
                (extra, "仓库扫描", "新的出库扫描"), (extra, "运单库", "改为自提"),
                (row, "status", "未回复"), (repo._templates[0], "version", 3)], 2):
            obj[field] = value
            assert not (await service.suggest(*_REUSE_KEY))["reused"]
            assert (await service.suggest(*_REUSE_KEY))["reused"]
            assert len(llm.calls) == count
        row["status"] = "已回复"
        with pytest.raises(CustomerServiceAIError, match="无需回复"):
            await service.auto_draft(*_REUSE_KEY)
        assert len(llm.calls) == 7

    asyncio.run(flow())


def test_knowledge_directory_verification_prevents_repeated_body_reads_and_fails_closed():
    async def flow():
        service, repo, llm = _reusable_service()
        version = "a"
        reads = []

        async def revision():
            if version == "offline":
                raise TimeoutError()
            return version

        async def knowledge(problem):
            reads.append(version)
            return [{"text": "规则", "document_id": "synthetic", "updated_at": version}]

        service._knowledge = EvidenceProvider("飞书知识库", knowledge, revision=revision)
        original = await service.suggest(*_REUSE_KEY)
        assert (await service.suggest(*_REUSE_KEY))["knowledge"] == original["knowledge"]
        assert reads == ["a"]
        version = "b"
        assert not (await service.suggest(*_REUSE_KEY))["reused"]
        version = "offline"
        with pytest.raises(CustomerServiceAIError, match="无法核对"):
            await service.suggest(*_REUSE_KEY)
        assert reads == ["a", "b"] and len(llm.calls) == 2
        version = "b"
        service._providers = (EvidenceProvider("物流轨迹", _broken),)
        with pytest.raises(CustomerServiceAIError, match="无法核对"):
            await service.auto_draft(*_REUSE_KEY)
        assert len(repo.saved) == 2 and not repo.lease.locked()

    asyncio.run(flow())


def test_reuse_preserves_cited_examples_and_never_borrows_another_operators_case_order():
    async def flow():
        repo = FakeRepo(CANDIDATES)
        service, _, llm = _reusable_service(repo, answer=_answer(scenario="urge", case_refs=["C1"]))
        first = await service.suggest(*_REUSE_KEY)
        repo.similar_case_candidates = lambda _: pytest.fail("must use original case ids")
        second = await service.suggest(*_REUSE_KEY)
        assert first["cases"] == second["cases"] and second["cases"][0]["cited"]
        assert len(llm.calls) == 1
        meta = json.dumps(repo.saved[0]["reuse"], ensure_ascii=False)
        assert first["cases"][0]["reply"] not in meta and PROBLEM["problem_text"] not in meta

    asyncio.run(flow())


def test_legacy_requires_matching_input_successful_audit_model_and_prompt_version():
    async def flow():
        service, repo, llm = _reusable_service()
        first = await service.suggest(*_REUSE_KEY)
        repo.saved[-1]["reuse"] = None
        assert (await service.suggest(*_REUSE_KEY))["suggestion_id"] == first["suggestion_id"]
        assert repo.saved[-1]["reuse"]["fingerprint"] and len(llm.calls) == 1
        for field, value in (("input_sha256", "invalid"), ("status", "FAILED"), ("model", "other"),
                             ("config_version_id", 2), ("prompt_version", "old"), ("result", {"scenario": "unknown"})):
            if field == "input_sha256":
                repo.saved[-1]["reuse"] = None
            repo.runs[repo.saved[-1]["suggestion_id"]][field] = value
            assert not (await service.suggest(*_REUSE_KEY))["reused"]
        assert len(llm.calls) == 7

    asyncio.run(flow())


def test_distinct_accounts_directions_and_platforms_do_not_share():
    async def flow():
        problems = FakeProblems([PROBLEM, {**PROBLEM, "account_id": "s2"}, {**PROBLEM, "source_direction": "other"}])
        service, repo, llm = _reusable_service(problems=problems)
        for key in (_REUSE_KEY, ("s2", "e1", "received"), ("s1", "e1", "other")):
            assert not (await service.suggest(*key))["reused"]
            assert (await service.suggest(*key))["reused"]
        problems.records[0]["platform"] = "ronghui"
        assert not (await service.suggest(*_REUSE_KEY))["reused"]
        assert len(llm.calls) == len(repo.saved) == 4

    asyncio.run(flow())


def test_stale_evidence_newer_draft_or_revoked_permission_cannot_trigger_writes():
    async def flow():
        problems = FakeProblems()
        service, repo, llm = _reusable_service(problems=problems)
        first = await service.auto_draft(*_REUSE_KEY)
        ref = first["suggestion_id"]
        assert (await service.auto_reply_plan(ref))["reply_text"] == _AUTO_ANSWER["reply"]
        problems.records[0]["problem_text"] = "客户又有新问题"
        with pytest.raises(CustomerServiceAIError, match="核验"):
            await service.auto_reply_plan(ref)
        newer = await service.auto_draft(*_REUSE_KEY)
        with pytest.raises(CustomerServiceAIError, match="建议已变更"):
            await service.auto_reply_plan(ref)
        repo._templates[0]["auto_enabled"] = False
        with pytest.raises(CustomerServiceAIError, match="模板"):
            await service.auto_reply_plan(newer["suggestion_id"])
        assert not (await service.auto_draft(*_REUSE_KEY))["eligible"]
        assert len(llm.calls) == 2

    asyncio.run(flow())


def test_duplicate_evidence_is_removed_before_tokenization():
    async def flow():
        service, _, llm = _reusable_service()

        async def repeated(problem):
            return (await _tracking(problem)) * 5

        service._providers = (EvidenceProvider("物流轨迹", repeated),)
        await service.suggest(*_REUSE_KEY)
        text = llm.calls[0][1]["content"]
        payload = json.loads(text)
        assert len(payload["evidence"]) == 2
        original = payload["evidence"][1]
        payload["evidence"] += [{**original, "id": f"E{i}"} for i in range(3, 7)]
        before = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        assert len(text) < len(before)
        print(f"synthetic_payload_chars before={len(before)} after={len(text)}")

    asyncio.run(flow())


def test_force_button_retry_and_ordinary_refresh_do_not_charge_again():
    async def flow():
        service, repo, llm = _reusable_service()
        original = await service.suggest(*_REUSE_KEY)
        click = dict(force_regenerate=True, request_id="test-click")
        regenerated = await service.suggest(*_REUSE_KEY, **click)
        assert original["suggestion_id"] != regenerated["suggestion_id"]
        assert (await service.suggest(*_REUSE_KEY))["reused"]
        assert (await service.suggest(*_REUSE_KEY, **click))["suggestion_id"] == regenerated["suggestion_id"]
        assert len(llm.calls) == len(repo.saved) == 2
        assert "test-click" not in json.dumps(repo.saved[-1]["reuse"])
        assert not (await service.suggest(*_REUSE_KEY, force_regenerate=True, request_id="next"))["reused"]
        assert len(llm.calls) == 3

    asyncio.run(flow())


def test_owner_cancellation_during_lock_acquisition_releases_connection_and_pending_entry():
    async def flow():
        service, repo, llm = _reusable_service()
        entered, resume = threading.Event(), threading.Event()
        acquire = repo.suggestion_lease

        def slow_acquire(identity):
            entered.set()
            assert resume.wait(3)
            return acquire(identity)

        repo.suggestion_lease = slow_acquire
        task = asyncio.create_task(service.suggest(*_REUSE_KEY))
        assert await asyncio.to_thread(entered.wait, 3)
        task.cancel()
        resume.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not llm.calls and not repo.lease.locked() and not service._flights._pending
        assert not (await service.suggest(*_REUSE_KEY))["reused"]

    asyncio.run(flow())


def test_invalid_model_result_is_not_reused_and_partial_advice_cannot_be_used_by_automation():
    async def flow():
        service, repo, llm = _reusable_service(answer={"scenario": "bad"})
        with pytest.raises(CustomerServiceAIError):
            await service.suggest(*_REUSE_KEY)
        assert len(llm.calls) == 2 and not repo.saved and not repo.lease.locked()
        llm.answer = _AUTO_ANSWER
        service._providers += (EvidenceProvider("运单库", _broken),)
        partial = await service.suggest(*_REUSE_KEY)
        assert partial["unavailable"] and repo.saved[-1]["reuse"]["incomplete"]
        with pytest.raises(CustomerServiceAIError):
            await service.auto_draft(*_REUSE_KEY)
        with pytest.raises(CustomerServiceAIError):
            await service.auto_reply_plan(partial["suggestion_id"])
        assert len(llm.calls) == 3
        service._providers = service._providers[:1]
        complete = await service.suggest(*_REUSE_KEY)
        assert not complete["reused"] and not complete["unavailable"]
        assert len(llm.calls) == 4

    asyncio.run(flow())


def test_no_payment_attempt_after_402_even_if_the_operator_forces_a_draft(monkeypatch):
    from agent.llm_client import ModelBalanceError

    async def flow():
        service, repo, llm = _reusable_service()
        calls = []

        async def refuse(*args, **kwargs):
            calls.append(True)
            monkeypatch.setattr(llm, "public_status", lambda: {"configured": True, "balance_blocked": True})
            raise ModelBalanceError(attempted=True)

        monkeypatch.setattr(llm, "chat", refuse)
        for force in (False, False, True):
            with pytest.raises(CustomerServiceAIError, match="余额不足"):
                await service.suggest(*_REUSE_KEY, force_regenerate=force)
        assert len(calls) == len(repo.runs) == 1 and not repo.saved

    asyncio.run(flow())


def test_unrelated_rule_changes_do_not_invalidate_but_relevant_changes_do():
    async def flow():
        service, repo, llm = _reusable_service()
        await service.suggest(*_REUSE_KEY)
        repo._templates.append({**_AUTO_TEMPLATE, "scenario_id": "damage", "template_id": "other", "locked": True})
        assert (await service.suggest(*_REUSE_KEY))["reused"]
        repo._templates[0]["conditions"] = ["修改后的业务条件"]
        assert not (await service.suggest(*_REUSE_KEY))["reused"]
        assert len(llm.calls) == 2

    asyncio.run(flow())


def test_knowledge_revocation_during_automatic_lookup_precedes_the_paid_call():
    service, repo, model = _reusable_service()

    async def regulation_changed(problem):
        repo._templates[0]["status"] = "review"
        return []

    service._knowledge = EvidenceProvider("知识库", regulation_changed)
    with pytest.raises(CustomerServiceAIError, match="授权已变更"):
        asyncio.run(service.auto_draft(*_REUSE_KEY))
    assert not model.calls and not repo.saved


def test_composition_checks_directory_versions_deduplicates_scans_and_rejects_failed_sources(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    import customer_service_ai_composition as wiring

    async def flow():
        # Exercise the real production provider adapters without opening any network or data connection.
        problems, repo = FakeProblems(), FakeRepo()
        model, audit = FakeLLM(_answer(scenario="urge", reply=None, evidence_refs=[])), FakeAudit()
        audit.runs = repo.runs
        scans = {"rows": [{"scanned_at": "08:05", "raw_code": "sample", "code_type": "主", "destination": "站"}] * 4}
        tracking = {"tracking_number": "sample", "route_rows": []}
        document = {"space": "内部", "node_token": "node", "obj_token": "object", "obj_type": "docx",
                    "title": "模拟制度", "edit_time": "1"}
        searches = []

        def search(*args):
            searches.append(True)
            return {"ok": True, "scope_complete": True, "items": []}

        source = SimpleNamespace(list_documents=lambda: [document], search=search)
        monkeypatch.setattr(wiring, "FeishuKnowledgeSource", lambda: source)
        monkeypatch.setattr(wiring, "WaybillRepository", lambda _: SimpleNamespace(get_by_number=lambda _: None))
        monkeypatch.setattr(wiring, "CustomerServiceAIRepository", lambda _: repo)
        monkeypatch.setattr(wiring, "build_problem_source", problems.source)
        monkeypatch.setattr(wiring, "execution_capability_scope", lambda *args, **kwargs: nullcontext())
        monkeypatch.setattr(wiring, "list_scan_times_for_tracking", lambda _: scans)
        tracking_calls = []
        monkeypatch.setattr(wiring, "run_track_waybill", lambda params: tracking_calls.append(params) or tracking)
        runtime = SimpleNamespace(memory=SimpleNamespace(connection_factory=lambda: pytest.fail("unexpected connection")))
        service = wiring.build_customer_service_ai(runtime, AITaskGateway(model, audit))
        item = await service.suggest(*_REUSE_KEY)
        assert tracking_calls[0]["provider"] == PROBLEM["platform"]
        assert item["evidence"][1]["text"].count("扫描") == 1
        assert (await service.suggest(*_REUSE_KEY))["reused"] and len(searches) == 1
        document["edit_time"] = "2"
        assert (await service.suggest(*_REUSE_KEY))["reused"] and len(searches) == 2
        assert (await service.suggest(*_REUSE_KEY))["reused"] and len(searches) == 2
        document["edit_time"] = ""
        assert (await service.suggest(*_REUSE_KEY))["reused"] and len(searches) == 3
        tracking["error"] = "synthetic failure"
        with pytest.raises(CustomerServiceAIError, match="物流轨迹"):
            await service.suggest(*_REUSE_KEY)
        tracking.pop("error")
        scans.clear()
        with pytest.raises(CustomerServiceAIError, match="仓库扫描"):
            await service.suggest(*_REUSE_KEY)
        assert len(model.calls) == 1

    asyncio.run(flow())
