"""Application-root wiring of the customer-service AI: evidence providers and the live problem source.

Lives beside ``harness_composition.py`` because the providers use ``tools``,
which ``agent/agent`` may not import. Every provider is read-only. Problems are
read live from the original platform (``tms_runtime/problem_live.py``, 2026-12-04:
one source, no collected copy); the message center's five accounts feed the
overview's “待确认” and the learning scan.
"""

from __future__ import annotations

import asyncio
from typing import Any, Mapping

from agent.ai_tasks import AITaskGateway
from agent.customer_advice_reuse import digest
from agent.customer_service_ai import CustomerServiceAIService, EvidenceProvider, ProblemSource
from agent.direct_tool_router import format_track_waybill_reply
from agent.execution_boundary import execution_capability_scope
from agent.tms_runtime import monitoring_ronghui, monitoring_yunda
from agent.tms_runtime.account_manager import get_account_manager
from agent.tms_runtime.problem_live import LiveProblems, ProblemReadError
from shared.ai_tasks.audit import AITaskAuditRepository
from shared.customer_service_ai import CustomerServiceAIError, CustomerServiceAIRepository, mask_address
from shared.runtime_repositories import WaybillRepository
from tools.feishu_knowledge import FeishuKnowledgeSource
from tools.phase7_mysql_store import list_scan_times_for_tracking
from tools.track_waybill_tool import run_track_waybill

_WAYBILL_FIELDS = (
    ("open_date", "开单日期"), ("destination_site", "目的站"), ("status", "状态"), ("scan_status", "扫描状态"),
    ("quantity_lines", "件数"), ("weight_volume", "重量体积"), ("delivery_method", "派送方式"),
    ("goods_name_lines", "货物"), ("remark", "备注"),
)
_KNOWLEDGE_WINDOW = 400


def _waybill_text(row: Mapping[str, Any] | None) -> str:
    if not row:
        return ""
    parts = [f"{label} {row[field]}" for field, label in _WAYBILL_FIELDS if str(row.get(field) or "").strip()]
    if str(row.get("receiver_address") or "").strip():
        parts.append(f"收件地址（数字已隐去）{mask_address(row['receiver_address'])}")
    parts.append("收件电话 " + ("有" if str(row.get("receiver_phone") or "").strip() else "无"))
    return "；".join(str(part) for part in parts)


def _excerpt(body: str, query: str) -> str:
    index = body.casefold().find(query.casefold())
    if index < 0:
        return body[: _KNOWLEDGE_WINDOW * 2]
    start = max(0, index - _KNOWLEDGE_WINDOW)
    return ("…" if start else "") + body[start: index + _KNOWLEDGE_WINDOW] + "…"


MESSAGE_CENTER_ACCOUNTS = tuple(entry[2] for entry in monitoring_ronghui.ACCOUNTS) + (monitoring_yunda.YUNDA_ACCOUNT_ID,)
_LABELS = {**{entry[2]: entry[1] for entry in monitoring_ronghui.ACCOUNTS}, monitoring_yunda.YUNDA_ACCOUNT_ID: "韵达账号"}


def build_problem_source(live: LiveProblems | None = None) -> ProblemSource:
    """Async ports over the live reader; a platform failure becomes the AI service's own error."""
    live = live or LiveProblems(lambda account_id: get_account_manager().require_active_binding_descriptor(account_id),
                                labels=_LABELS)

    async def read(ref: Mapping[str, str], fresh: bool) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(live.read, ref, fresh)
        except ProblemReadError as exc:
            raise CustomerServiceAIError("PROBLEM_READ_FAILED", str(exc)) from exc

    async def open_problems(account_ids, fresh: bool) -> dict[str, Any]:
        return await asyncio.to_thread(live.open_problems, list(account_ids), fresh)

    async def own_replies(days: int) -> dict[str, Any]:
        return await asyncio.to_thread(live.own_replies, list(MESSAGE_CENTER_ACCOUNTS), days)

    return ProblemSource(read=read, open_problems=open_problems, own_replies=own_replies,
                         default_accounts=MESSAGE_CENTER_ACCOUNTS)


def build_customer_service_ai(runtime: Any, gateway: AITaskGateway) -> CustomerServiceAIService:
    connection_factory = runtime.memory.connection_factory
    waybills = WaybillRepository(connection_factory)
    knowledge_source = FeishuKnowledgeSource()

    async def local_waybill(problem: Mapping[str, Any]) -> list[dict[str, str]]:
        number = problem.get("waybill_no")
        if not number:
            return []
        # An ambiguous match must not become a stable piece of evidence.
        row = await asyncio.to_thread(waybills.get_by_number, number)
        text = _waybill_text(row)
        return [{"source": "运单库", "text": text}] if text else []

    async def scans(problem: Mapping[str, Any]) -> list[dict[str, str]]:
        number = problem.get("waybill_no")
        if not number:
            return []
        result = await asyncio.to_thread(list_scan_times_for_tracking, number)
        rows = result.get("rows")
        if not isinstance(rows, list):
            raise ValueError("扫描记录返回异常")
        if not rows:
            return [{"source": "仓库扫描", "text": "近期仓库扫描记录中没有该单号。"}]
        lines = [f"{row['scanned_at'] or row['snapshot_date']} 扫描 {row['raw_code']}（{row['code_type']}）目的地 {row['destination']}"
                 for row in rows]
        return [{"source": "仓库扫描", "text": "；".join(list(dict.fromkeys(lines))[-10:])}]

    def _track(number: str, platform: str) -> dict[str, Any]:
        with execution_capability_scope("track_waybill", ttl_seconds=60):
            # A problem already identifies its carrier. Numeric ranges can overlap.
            return run_track_waybill({"tracking_number": number, "provider": platform,
                                      "timeout_sec": 20, "client_timeout_sec": 22})

    async def tracking(problem: Mapping[str, Any]) -> list[dict[str, str]]:
        number = problem.get("waybill_no")
        if not number:
            return []
        payload = await asyncio.to_thread(_track, number, problem["platform"])
        if not payload or payload.get("error") or payload.get("success") is False:
            raise ValueError("物流轨迹读取失败")
        text = format_track_waybill_reply({"success": True, "data": payload})
        return [{"source": "物流轨迹", "text": text}]

    async def directory_revision() -> str:
        # Verify the entire authorized directory, including additions and removals. Missing
        # edit times require a full search. Never store a directory or document body here.
        documents = await asyncio.to_thread(knowledge_source.list_documents)
        fields = ("space", "node_token", "obj_token", "obj_type", "title", "edit_time")
        if (not documents or not all(all(row.get(key) for key in fields) for row in documents)
                or any(row["edit_time"] == "0" for row in documents)):
            return ""
        return digest(sorted(tuple(row[key] for key in fields) for row in documents))

    async def knowledge(problem: Mapping[str, Any]) -> list[dict[str, str]]:
        query = str(problem.get("problem_type") or "").strip()
        if not query:
            return []
        result = await asyncio.to_thread(knowledge_source.search, query[:50], 3)
        if not result.get("ok") or not result.get("scope_complete") or not isinstance(result.get("items"), list):
            raise ValueError("知识库检索未完成")
        # document_id and its edit time let approved templates notice a later change of the regulation.
        return [{"source": f"{item.get('space') or '知识库'} · {item.get('title')}", "text": _excerpt(str(item.get("body") or ""), query),
                 "url": item.get("url") or "", "document_id": item.get("document_id") or item.get("source_id") or "",
                 "updated_at": str(item.get("updated_at") or "")} for item in result.get("items") or []]

    return CustomerServiceAIService(
        CustomerServiceAIRepository(connection_factory),
        gateway,
        evidence_providers=(
            EvidenceProvider("运单库", local_waybill, 10),
            EvidenceProvider("仓库扫描", scans, 10),
            EvidenceProvider("物流轨迹", tracking, 30),
        ),
        knowledge=EvidenceProvider("飞书知识库", knowledge, 30, revision=directory_revision),
        audit=AITaskAuditRepository(connection_factory),
        problems=build_problem_source(),
    )


__all__ = ["MESSAGE_CENTER_ACCOUNTS", "build_customer_service_ai", "build_problem_source"]
