"""Customer-service problem-workspace routes."""

from __future__ import annotations

import re
from typing import Any

from console.services.page_tools import Get, Post

_TEMPLATE_REVIEW = re.compile(r"/customer-service/ai-templates/([0-9a-fA-F-]{36})/review")


_ACTION_ROUTES = {
    "/customer-service/problems/detail": "detail",
    "/customer-service/problems/mark-read": "mark_read",
    "/customer-service/problems/reply": "reply",
    "/customer-service/problems/publish": "publish",
}


def handle_get(app: Any, handler: Any, path: str, _raw_path: str, query: dict[str, list[str]]) -> bool:
    if path == "/modules/customer-service":
        Get.render_customer_service(app, handler, query)
        return True
    if path == "/modules/customer-service/complaints":
        Get.render_complaint_cases(app, handler)
        return True
    if path == "/customer-service/complaints/cases":
        Get.complaint_cases(app, handler, query)
        return True
    if path == "/customer-service/problems/attachments/preview":
        Get.customer_service_attachment_preview(app, handler, query)
        return True
    if path == "/customer-service/problem-settings":
        Get.customer_service_problem_settings_get(app, handler)
        return True
    if path == "/customer-service/problems/ai-stats":
        Get.customer_service_ai_stats(app, handler)
        return True
    if path == "/customer-service/ai-templates":
        Get.customer_service_ai_templates(app, handler)
        return True
    return False


def handle_post(app: Any, handler: Any, path: str, _raw_path: str, _query: dict[str, list[str]]) -> bool:
    if path == "/customer-service/problem-settings":
        Post.customer_service_problem_settings_post(app, handler)
        return True
    if path == "/customer-service/problems/live-query":
        Post.customer_service_problem_live_query(app, handler)
        return True
    action = _ACTION_ROUTES.get(path)
    if action:
        Post.customer_service_problem_agent_action(app, handler, action)
        return True
    if path == "/customer-service/problems/ai-suggest":
        Post.customer_service_ai_suggest(app, handler)
        return True
    if path == "/customer-service/problems/ai-status":
        Post.customer_service_ai_status(app, handler)
        return True
    if path == "/customer-service/ai-auto-replies/flag":
        Post.customer_service_ai_flag_auto_reply(app, handler)
        return True
    match = _TEMPLATE_REVIEW.fullmatch(path)
    if match:
        Post.customer_service_ai_template_review(app, handler, match.group(1))
        return True
    if path == "/customer-service/problems/attachments/upload":
        Post.customer_service_attachment_upload(app, handler)
        return True
    if path in ("/customer-service/process", "/customer-service/lookup"):
        Post.original_page_action(app, handler, path.rsplit("/", 1)[-1])
        return True
    return False
