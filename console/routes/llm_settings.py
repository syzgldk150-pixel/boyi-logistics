"""Global LLM settings routes."""

from __future__ import annotations

from typing import Any


def handle_get(app: Any, handler: Any, path: str, _raw_path: str, query: dict[str, list[str]]) -> bool:
    if path == "/settings/llm":
        app.llm_settings.render(handler, query)
        return True
    if path == "/settings/llm/status":
        app.llm_settings.get(handler, "status")
        return True
    if path == "/settings/llm/performance":
        app.llm_settings.performance(handler, query)
        return True
    if path == "/settings/llm/audit":
        app.llm_settings.get(handler, "audit")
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
        app.llm_settings.post(handler, action)
        return True
    return False
