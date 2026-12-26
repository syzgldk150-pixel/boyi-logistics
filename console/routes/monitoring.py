"""Console portal and operational-monitoring routes."""

from __future__ import annotations

from typing import Any

from console.services.page_tools import Get


def handle_get(app: Any, handler: Any, path: str, _raw_path: str, query: dict[str, list[str]]) -> bool:
    if path in {"/", "/portal"}:
        Get.render_portal(app, handler, query)
        return True
    if path == "/monitoring/summary":
        Get.monitoring_summary(app, handler, query)
        return True
    if path == "/monitoring/daily-sign":
        Get.monitoring_daily_sign(app, handler, query)
        return True
    if path == "/monitoring/items":
        Get.monitoring_items(app, handler, query)
        return True
    if path == "/monitoring/stream":
        Get.monitoring_stream(app, handler, query)
        return True
    if path == "/monitoring/detail-link":
        Get.monitoring_detail_link(app, handler, query)
        return True
    return False


def handle_post(_app: Any, _handler: Any, _path: str, _raw_path: str, _query: dict[str, list[str]]) -> bool:
    return False
