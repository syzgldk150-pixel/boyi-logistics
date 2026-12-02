"""投诉/仲裁页（用户 2026-12-02）：问题件处理下的子模块，放在“运单业务”里。

列表与消息中心“投诉·仲裁”同一套读取和处理：Agent ``/internal/v1/admin/monitoring/cases`` 用消息中心的同一读取
和条目（含原页处理按钮），这里只按日期、状态、类别和单号查询，消息中心就是其中“最近 3 天、未完结”的部分。
处理仍走原有的 ``/customer-service/process``；Console 不保存正文。权限与问题件处理相同（``customer_service``）。
"""

from __future__ import annotations

import datetime as dt
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlencode

CASE_CATEGORIES = (
    ("ronghui:complaints_against", "融辉被投诉"),
    ("ronghui:complaints_filed", "融辉投诉方登记"),
    ("ronghui:appeals", "融辉申诉"),
    ("yunda:arbitrations", "韵达仲裁"),
)
CASE_MAX_DAYS = 31


class ComplaintCasesServiceMixin:
    def _render_complaint_cases(self, handler: BaseHTTPRequestHandler) -> None:
        template = self.template_env.get_template("complaint_cases.html")
        self._send_html(handler, template.render(app_title=self.settings.app_title, categories=CASE_CATEGORIES,
                                                 max_span_days=CASE_MAX_DAYS))

    def _handle_complaint_cases(self, handler: BaseHTTPRequestHandler, query: dict[str, list[str]]) -> None:
        def value(key: str) -> str:
            return str((query or {}).get(key, [""])[0] or "").strip()

        try:
            start, end = dt.date.fromisoformat(value("date_from")), dt.date.fromisoformat(value("date_to"))
        except ValueError:
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "error_code": "INVALID_CASE_QUERY",
                                                               "message": "请选择开始和结束日期。", "items": []})
            return
        if end < start or (end - start).days + 1 > CASE_MAX_DAYS:
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {
                "ok": False, "error_code": "INVALID_CASE_QUERY",
                "message": f"结束日期不能早于开始日期，一次最多查询 {CASE_MAX_DAYS} 天。", "items": []})
            return
        known = {category for category, _label in CASE_CATEGORIES}
        categories = [part for part in value("categories").split(",") if part in known]
        params = {"date_from": start.isoformat(), "date_to": end.isoformat(), "categories": ",".join(categories),
                  "keyword": value("keyword")[:64], "open_only": "false" if value("status") == "all" else "true"}
        result = self._agent_request("GET", "/internal/v1/admin/monitoring/cases?" + urlencode(params), timeout=110)
        data = result.get("data") if isinstance(result.get("data"), dict) else None
        if result.get("ok") and data is not None and data.get("ok") is not False:
            self._send_json(handler, HTTPStatus.OK, {"ok": True, **{key: data.get(key) for key in (
                "items", "total", "failures", "create_actions", "complete", "updated_at")}})
            return
        source = data if data is not None else result
        error = source.get("message") or source.get("error")
        status = result.get("status")
        self._send_json(handler, status if status in {400, 401, 403, 422} else HTTPStatus.BAD_GATEWAY, {
            "ok": False, "error_code": source.get("error_code") or "AGENT_UNAVAILABLE",
            "message": error if isinstance(error, str) else json.dumps(error, ensure_ascii=False) if error else "投诉/仲裁读取失败。",
            "items": [],
        })

