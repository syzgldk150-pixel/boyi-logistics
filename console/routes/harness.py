"""Route boundary for the fixed authenticated Harness workspace."""

from __future__ import annotations

from typing import Any

from console.services.page_tools import Get, Post


def handle_get(
    app: Any,
    handler: Any,
    path: str,
    _raw_path: str,
    query: dict[str, list[str]],
) -> bool:
    """Render the host-owned Harness page; no plugin route is accepted."""

    if path == "/harness/platform-reports":
        Get.render_platform_reports(app, handler)
        return True
    if path == "/harness":
        Get.render_harness(app, handler, query)
        return True
    return False


def handle_post(
    app: Any,
    handler: Any,
    path: str,
    _raw_path: str,
    _query: dict[str, list[str]],
) -> bool:
    """Proxy the two closed Harness writes to Agent."""

    if path == "/harness/platform-reports":
        Post.platform_reports_query(app, handler)
        return True
    if path == "/harness/sessions":
        Post.harness_session_create(app, handler)
        return True
    if path == "/harness/messages":
        Post.harness_message_post(app, handler)
        return True
    if path == "/harness/plugin-actions":
        Post.harness_plugin_action(app, handler)
        return True
    return False


__all__ = ["handle_get", "handle_post"]
