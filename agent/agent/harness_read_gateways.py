"""Closed, read-only business gateways exposed to the AI assistant."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Callable, Mapping

from shared.redaction import redact_text
from shared.invocation_summary import invocation_count_summary


_PHONE = re.compile(r"(?<!\d)1\d{10}(?!\d)")
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_LONG_HASH = re.compile(r"\b[0-9a-fA-F]{32,}\b")
_LABELED_ADDRESS = re.compile(
    r"(?:收货|发货|联系|详细)?地址\s*[:：]?\s*[^\s，。；;]{4,80}"
)
_SECRET_KEY_PARTS = (
    "token",
    "secret",
    "password",
    "credential",
    "account",
    "storage",
    "path",
    "hash",
    "source_record_id",
    "entity_id",
    "command_id",
    "actor",
)
_STATUS_LABELS = {
    "PENDING": "待处理",
    "OPEN": "待处理",
    "RUNNING": "运行中",
    "STARTING": "正在启动",
    "CANCELLING": "正在取消",
    "FAILED": "执行失败",
    "WRITE_OUTCOME_UNKNOWN": "写入结果待核验",
    "WAITING_APPROVAL": "等待审批",
    "NEEDS_CLARIFICATION": "需要补充信息",
    "BLOCKED": "已阻塞",
    "BLOCKED_DATA": "数据阻塞",
    "BLOCKED_LOGIN": "登录失效",
    "FAILED_RETRYABLE": "失败，可重试",
    "FAILED_TERMINAL": "执行失败",
    "PARTIAL": "部分完成",
    "SUCCEEDED": "已完成",
    "COMPLETED": "已完成",
    "RESOLVED": "已解决",
    "CANCELLED": "已取消",
    "IN_TRANSIT": "运输中",
    "SIGNED": "已签收",
    "PENDING_SCAN": "待扫描",
    "SCANNED": "已扫描",
    "NOT_APPLICABLE": "不适用",
    "COMPLETE": "完整",
    "INCOMPLETE": "不完整",
    "UNKNOWN": "未知",
    "LOW": "低",
    "MEDIUM": "中",
    "HIGH": "高",
    "CRITICAL": "严重",
    "EXTREME": "极高",
}


def _text(value: Any, *, limit: int = 500) -> str:
    value = "" if value is None else str(value)
    value = _PHONE.sub("[手机号已隐藏]", redact_text(value))
    value = _EMAIL.sub("[邮箱已隐藏]", value)
    value = _LABELED_ADDRESS.sub("地址：[已隐藏]", value)
    value = _LONG_HASH.sub("[标识已隐藏]", value)
    return value.strip()[:limit]


def _time(value: Any) -> str:
    if isinstance(value, (datetime, date)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    return _text(value, limit=64)


def _status(value: Any) -> str:
    raw = _text(value, limit=64)
    return _STATUS_LABELS.get(raw.upper(), raw or "未知")


def _unavailable(message: str) -> dict[str, Any]:
    return {"可用": False, "说明": message}


def _safe_summary(value: Any, *, depth: int = 0) -> Any:
    if depth > 4:
        return "内容层级过深，已省略"
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for raw_key, nested in value.items():
            key = str(raw_key).strip()
            lowered = key.lower()
            if not key or any(part in lowered for part in _SECRET_KEY_PARTS):
                continue
            result[_text(key, limit=80)] = _safe_summary(nested, depth=depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [_safe_summary(item, depth=depth + 1) for item in value[:50]]
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return value
    return _text(value, limit=1000)


class ReadOnlyHarnessGateway:
    """Build the exact six fixed handlers from composition-root providers."""

    def __init__(
        self,
        *,
        knowledge_search: Callable[[str, int], object],
        waybill_lookup: Callable[[str], object],
        tracking_lookup: Callable[[str], object],
        get_run: Callable[[str], object],
        finance_summary: Callable[[Mapping[str, Any]], object] | None = None,
        shipment_query: Callable[[Mapping[str, Any]], object] | None = None,
        read_boundary: Callable | None = None,
    ) -> None:
        self._knowledge_search = knowledge_search
        self._waybill_lookup = waybill_lookup
        self._tracking_lookup = tracking_lookup
        self._get_run = get_run
        self._finance_summary = finance_summary
        self._shipment_query = shipment_query
        self._read_boundary = read_boundary

    def handlers(self) -> dict[str, Callable[[Mapping[str, Any]], object]]:
        handlers = {
            "knowledge.search": self.knowledge,
            "shipment.query": self.shipment,
            "waybill.lookup": self.waybill,
            "tracking.lookup": self.tracking,
            "finance.summary": self.finance,
            "runs.get_summary": self.run,
        }
        if self._read_boundary is None:
            return handlers
        return {name: (lambda arguments, name=name, handler=handler:
                       self._read_boundary(name, handler, arguments)) for name, handler in handlers.items()}

    def shipment(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        if self._shipment_query is None:
            return {"ok": False, "status": "unavailable", "code": "SHIPMENT_SOURCE_UNAVAILABLE", "message": "发货吨位查询尚未连接可信数据源。"}
        return self._shipment_query(arguments)

    def finance(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        if self._finance_summary is None:
            return _unavailable("财务查询接口尚未连接")
        result = self._finance_summary(arguments)
        if not isinstance(result, Mapping):
            return _unavailable("财务查询未返回有效数据")
        return _safe_summary(result)

    def knowledge(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        try:
            rows = self._knowledge_search(str(arguments["query"]), int(arguments["limit"]))
        except Exception:
            return _unavailable("业务知识暂时无法读取，请稍后重试")
        if isinstance(rows, Mapping) and rows.get("source") == "feishu_wiki_cli":
            return dict(rows)
        if isinstance(rows, Mapping) and rows.get("ok") is False:
            return {key: rows[key] for key in ("ok", "status", "code", "message") if key in rows}
        items = []
        for row in rows if isinstance(rows, (list, tuple)) else ():
            if not isinstance(row, Mapping):
                continue
            items.append(
                {
                    "分类": _text(row.get("category"), limit=80) or "未分类",
                    "内容": _text(row.get("content"), limit=1500),
                }
            )
        return {"可用": True, "找到": bool(items), "结果": items}

    def waybill(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        number = str(arguments["waybill_number"]).strip()
        try:
            row = self._waybill_lookup(number)
        except Exception:
            return _unavailable("运单信息暂时无法读取，请稍后重试")
        if not isinstance(row, Mapping):
            return {"可用": True, "找到": False, "运单号": number}
        actual = str(row.get("waybill_no") or "").strip()
        if actual != number:
            return {"可用": True, "找到": False, "运单号": number}
        return {
            "可用": True,
            "找到": True,
            "运单号": actual,
            "当前状态": _status(row.get("status")),
            "扫描状态": _status(row.get("scan_status")),
            "创建时间": _time(row.get("created_at")),
            "更新时间": _time(row.get("updated_at")),
        }

    def tracking(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        number = str(arguments["tracking_number"]).strip()
        try:
            payload = self._tracking_lookup(number)
        except Exception:
            return _unavailable("物流轨迹暂时无法读取，请稍后重试")
        if not isinstance(payload, Mapping) or payload.get("error"):
            return {
                "可用": False,
                "运单号": number,
                "说明": "物流轨迹查询失败，请检查运单号或稍后重试",
            }
        actual = str(
            payload.get("tracking_number")
            or payload.get("waybill_no")
            or payload.get("bill_code") or ""
        ).strip()
        if payload.get("found") is False or (actual and actual != number):
            return {"可用": True, "找到": False, "运单号": number}
        routes = []
        for row in payload.get("route_rows", ()) if isinstance(payload.get("route_rows"), list) else ():
            if not isinstance(row, Mapping):
                continue
            routes.append(
                {
                    "时间": _time(
                        row.get("scan_time")
                        or row.get("time")
                        or row.get("create_time")
                        or row.get("operate_time")
                    ),
                    "网点": _text(row.get("site_name") or row.get("scan_site") or row.get("scan_station"), limit=120),
                    "状态": _status(row.get("status") or row.get("status_text")),
                    "说明": _text(
                        row.get("description") or row.get("content") or row.get("message"),
                        limit=300,
                    ),
                }
            )
        progress = payload.get("arrival_progress")
        safe_progress = {}
        if isinstance(progress, Mapping):
            safe_progress = {
                "应到数量": progress.get("expected_quantity"),
                "已到数量": progress.get("arrived_quantity"),
                "未到数量": progress.get("pending_quantity"),
            }
        return {
            "可用": True,
            "找到": bool(routes or actual),
            "运单号": actual or number,
            "当前状态": _status(payload.get("status") or payload.get("status_text")),
            "到货进度": safe_progress,
            "轨迹": routes[:100],
        }

    def run(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        run_id = _text(arguments["run_id"], limit=191)
        try:
            row = self._get_run(run_id)
        except Exception:
            return _unavailable("插件执行结果暂时无法读取，请稍后重试")
        if not isinstance(row, Mapping) or _text(row.get("invocation_id"), limit=191) != run_id:
            return {"可用": True, "找到": False, "运行编号": run_id}
        return {
            "可用": True,
            "找到": True,
            "运行编号": run_id,
            "记录类型": "插件执行",
            "状态": _status(row.get("status")),
            "开始时间": _time(row.get("started_at") or row.get("created_at")),
            "完成时间": _time(row.get("finished_at") or row.get("completed_at")),
            "插件": _text(row.get("plugin_id"), limit=191),
            "插件版本": _text(row.get("plugin_version"), limit=64),
            "结果摘要": invocation_count_summary(row),
            "错误说明": _text(row.get("error_summary"), limit=300),
        }


__all__ = ["ReadOnlyHarnessGateway"]
