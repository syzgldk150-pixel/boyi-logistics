"""Warehouse monitor routes: page and scan-time lookup (video plays on the warehouse LAN)."""

from __future__ import annotations

from typing import Any

from console.services.page_tools import Get


def handle_get(app: Any, handler: Any, path: str, _raw_path: str, query: dict[str, list[str]]) -> bool:
    if path == "/warehouse-monitor":
        Get.render_warehouse_monitor(app, handler, query)
        return True
    if path == "/warehouse-monitor/lookup":
        Get.warehouse_monitor_lookup(app, handler, query)
        return True
    if path == "/warehouse-monitor/video-link":
        Get.warehouse_monitor_video_link(app, handler)
        return True
    return False


def handle_post(_app: Any, _handler: Any, _path: str, _raw_path: str, _query: dict[str, list[str]]) -> bool:
    return False
