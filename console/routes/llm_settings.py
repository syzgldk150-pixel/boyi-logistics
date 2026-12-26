"""Global LLM settings routes."""

from __future__ import annotations

from typing import Any

from console.services.page_tools import Get, Post


def handle_get(app: Any, handler: Any, path: str, _raw_path: str, query: dict[str, list[str]]) -> bool:
    if path == "/settings/llm":
        Get.llm_settings_render(app, handler, query)
        return True
    if path == "/settings/llm/status":
        Get.llm_settings_get(app, handler, "status")
        return True
    if path == "/settings/llm/performance":
        Get.llm_settings_performance(app, handler, query)
        return True
    if path == "/settings/llm/audit":
        Get.llm_settings_get(app, handler, "audit")
        return True
    return False


def handle_post(app: Any, handler: Any, path: str, _raw_path: str, _query: dict[str, list[str]]) -> bool:
    action = {
        "/settings/llm/candidates": "save",
        "/settings/llm/models/refresh": "refresh",
        "/settings/llm/balance/refresh": "balance",
        "/settings/llm/test": "test",
        "/settings/llm/activate": "activate",
        "/settings/llm/rollback": "rollback",
        "/settings/llm/credentials/clear": "clear",
    }.get(path)
    if action:
        Post.llm_settings_post(app, handler, action)
        return True
    return False
