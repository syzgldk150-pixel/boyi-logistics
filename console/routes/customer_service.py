"""Customer-service problem-workspace routes."""

from __future__ import annotations

import re
from typing import Any

_TEMPLATE_REVIEW = re.compile(r"/customer-service/ai-templates/([0-9a-fA-F-]{36})/review")


_ACTION_ROUTES = {
    "/customer-service/problems/detail": "detail",
    "/customer-service/problems/mark-read": "mark_read",
    "/customer-service/problems/reply": "reply",
    "/customer-service/problems/publish": "publish",
}


def handle_get(app: Any, handler: Any, path: str, _raw_path: str, query: dict[str, list[str]]) -> bool:
    if path == "/modules/customer-service":
        app._render_customer_service(handler, query)
        return True
    if path == "/modules/customer-service/complaints":
        app._render_complaint_cases(handler)
        return True
    if path == "/customer-service/complaints/cases":
        app._handle_complaint_cases(handler, query)
        return True
    if path == "/customer-service/problems/attachments/preview":
        app._handle_customer_service_attachment_preview(handler, query)
        return True
    if path == "/customer-service/problem-settings":
        app._handle_customer_service_problem_settings_get(handler)
        return True
    if path == "/customer-service/problems/ai-stats":
        app._handle_customer_service_ai_stats(handler)
        return True
    if path == "/customer-service/pending-summary":
        app._handle_customer_service_pending_summary(handler)
        return True
    if path == "/customer-service/ai-templates":
        app._handle_customer_service_ai_templates(handler)
        return True
    return False


def handle_post(app: Any, handler: Any, path: str, _raw_path: str, _query: dict[str, list[str]]) -> bool:
    if path == "/customer-service/problem-settings":
        app._handle_customer_service_problem_settings_post(handler)
        return True
    if path == "/customer-service/problems/query":
        app._handle_customer_service_problem_query(handler)
        return True
    if path == "/customer-service/problems/live-query":
        app._handle_customer_service_problem_live_query(handler)
        return True
    action = _ACTION_ROUTES.get(path)
    if action:
        app._handle_customer_service_problem_agent_action(handler, action)
        return True
    if path == "/customer-service/problems/ai-suggest":
        app._handle_customer_service_ai_suggest(handler)
        return True
    if path == "/customer-service/problems/ai-status":
        app._handle_customer_service_ai_status(handler)
        return True
    if path == "/customer-service/ai-auto-replies/flag":
        app._handle_customer_service_ai_flag_auto_reply(handler)
        return True
    match = _TEMPLATE_REVIEW.fullmatch(path)
    if match:
        app._handle_customer_service_ai_template_review(handler, match.group(1))
        return True
    if path == "/customer-service/problems/attachments/upload":
        app._handle_customer_service_attachment_upload(handler)
        return True
    if path in ("/customer-service/process", "/customer-service/lookup"):
        app._handle_original_page_action(handler, path.rsplit("/", 1)[-1])
        return True
    return False
