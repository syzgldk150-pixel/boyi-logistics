"""OCR workspace and provider-entry routes."""

from __future__ import annotations

from typing import Any

from console.services.page_tools import Get, Post


def handle_get(app: Any, handler: Any, path: str, _raw_path: str, query: dict[str, list[str]]) -> bool:
    if path == "/ocr/order-prefill.zip":
        Get.order_prefill_download(app, handler)
        return True
    if path == "/ocr/browser-extension.zip":
        Get.extension_download(app, handler)
        return True
    if path in {"/ocr", "/workspaces/ocr"}:
        Get.render_ocr_workspace(app, handler, query)
        return True
    if path == "/ocr/boyi/frame":
        frame_query = dict(query)
        frame_query["boyi_frame"] = ["1"]
        Get.render_ocr_workspace(app, handler, frame_query)
        return True
    return False


def handle_post(app: Any, handler: Any, path: str, raw_path: str, _query: dict[str, list[str]]) -> bool:
    if path.startswith("/ocr/yunda/"):
        app._active_original_page_proxy_disabled(handler, raw_path)
        return True
    if path in {"/upload", "/ocr/upload"}:
        Post.upload(app, handler)
        return True
    return False
