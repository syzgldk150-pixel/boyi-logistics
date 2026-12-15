"""Verified reuse of customer advice. Only hashes and references go in reuse_json."""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
from concurrent.futures import Future
from contextlib import asynccontextmanager
from typing import Any, Awaitable, Callable, Mapping, Sequence

from shared.account_execution_locks import AccountExecutionLockUnavailable
from shared.ai_tasks import AITaskResult, AITaskSpec
from shared.customer_service_ai import CustomerServiceAIError, mask_phones

VERSION = 1
_PROBLEM_FIELDS = ("platform", "account_id", "external_id", "source_direction", "waybill_no",
                   "problem_type", "problem_text", "status", "reply_text", "registered_at", "resolved")


def digest(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def problem_digest(problem: Mapping[str, Any]) -> str:
    # Read times, UI labels and polling timestamps are deliberately absent.
    return digest([str(problem.get(field) or "").strip() for field in _PROBLEM_FIELDS])


def fingerprint(problem: Mapping[str, Any], evidence: list, knowledge: list, scenario: Mapping,
                template: Mapping | None) -> str:
    rule = {k: (template or {}).get(k) for k in (
        "template_id", "version", "conditions", "reply_template", "auto_enabled", "evidence_needed")}
    policy = {k: scenario.get(k) for k in ("scenario_id", "hint", "tier", "locked")}
    # Do not invalidate a decision when a link gets a new URL or an unrelated case is added.
    facts = [{k: item.get(k) for k in ("id", "source", "text", "document_id", "updated_at")}
             for item in [*evidence, *knowledge]]
    return digest([problem_digest(problem), facts, policy, rule])


def case_examples(rows: Sequence[Mapping]) -> list[dict]:
    return [{"id": f"C{i}", "case_id": int(row["case_id"]), "scenario": row.get("scenario_name") or "未分类",
             "problem": mask_phones(row["problem_text"])[:300], "reply": str(row["reply_text"])[:300],
             "used_ai": row.get("suggestion_use") in ("adopted", "edited"), "created_at": str(row["created_at"])[:16],
             "similarity": row["similarity"]} for i, row in enumerate(rows, 1)]


def case_links(cases: list[dict]) -> list[dict]:
    return [{"id": row["case_id"], "similarity": row["similarity"], "hash": digest(row)} for row in cases]


async def original_cases(repository: Any, links: list[dict]) -> list[dict] | None:
    if not links:
        return []
    rows = await asyncio.to_thread(repository.cases_by_ids, [link["id"] for link in links])
    found = {int(row["case_id"]): row for row in rows}
    if any(link["id"] not in found for link in links):
        return None
    cases = case_examples([{**found[link["id"]], "similarity": link["similarity"]} for link in links])
    return cases if case_links(cases) == links else None


def validated_outcome(row: Mapping, spec: AITaskSpec) -> AITaskResult | None:
    """Run today's fact/citation checks again and bind the answer to the saved suggestion."""
    answer = row["result_json"]
    try:
        if isinstance(answer, (str, bytes, bytearray)):
            answer = json.loads(answer)
        checked = spec.validate(answer)
    except (ValueError, TypeError):
        return None
    if (checked["scenario"] != row["scenario_id"] or checked["reply"] != row["reply_text"]
            or checked["confidence"] != str(row["confidence"]) or checked["reason"] != row["reason"]):
        return None
    return AITaskResult(row["suggestion_id"], checked, row["provider"], row["model"],
                        row["config_version_id"], 0)


class AdviceFlights:
    """Join an in-flight draft even when the plugin and the HTTP handler use different loops."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._pending: dict[tuple, Future] = {}

    async def run(self, key: tuple, produce: Callable[[], Awaitable[dict]]) -> dict:
        with self._guard:
            pending = self._pending.get(key)
            owner = pending is None
            if owner:
                pending = self._pending[key] = Future()
        if not owner:
            return await asyncio.shield(asyncio.wrap_future(pending))
        try:
            result = await produce()
            pending.set_result(result)
            return result
        except BaseException as exc:
            pending.set_exception(exc)
            raise
        finally:
            with self._guard:
                self._pending.pop(key, None)


@asynccontextmanager
async def serialized(repository: Any, identity: tuple[str, ...]):
    """Bound each blocking acquire. A cancelled request must never strand a database lock."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 65
    lease = None
    try:
        while lease is None:
            acquire = asyncio.create_task(asyncio.to_thread(repository.suggestion_lease, identity))
            try:
                lease = await asyncio.shield(acquire)
            except asyncio.CancelledError:
                try:
                    lease = await acquire
                except AccountExecutionLockUnavailable:
                    pass  # No connection to release. Preserve the caller's cancellation.
                raise
            except AccountExecutionLockUnavailable:
                if loop.time() >= deadline:
                    raise CustomerServiceAIError("CS_AI_BUSY", "这条问题件仍在起草，请稍后再查看。") from None
                await asyncio.sleep(0.1)
        yield
    finally:
        if lease is not None:
            await asyncio.shield(asyncio.to_thread(lease.release))
