"""Receipt index, audit, and fail-closed legacy original-page boundaries."""

from __future__ import annotations

from typing import Any

from console.services.page_tools import Get, Post


def handle_get(app: Any, handler: Any, path: str, raw_path: str, query: dict[str, list[str]]) -> bool:
    if app._active_original_page_proxy_disabled(handler, raw_path):
        return True
    if path == "/receipts":
        Get.render_receipts(app, handler, query)
        return True
    if path == "/receipts/data":
        Get.receipts_data(app, handler, query)
        return True
    if path == "/receipts/shares":
        Get.render_receipt_shares(app, handler, query)
        return True
    if path == "/receipts/shares/data":
        Get.receipt_shares_data(app, handler, query)
        return True
    if path == "/receipts/shares/access-code":
        Get.receipt_share_access_code(app, handler, query)
        return True
    if path == "/receipts/shares/naming-example":
        Get.receipt_share_naming_example(app, handler, query)
        return True
    if path == "/receipts/shares/space":
        Get.receipt_share_space(app, handler, query)
        return True
    if path == "/receipts/shares/image":
        Get.receipt_share_image(app, handler, query)
        return True
    if path == "/receipts/shares/senders":
        Get.receipt_share_senders(app, handler, query)
        return True
    if path == "/receipts/download-images":
        Get.receipts_image_archive(app, handler, query)
        return True
    if path.startswith("/receipts/attachments/"):
        Get.receipt_attachment(app, handler, path, query)
        return True
    if path.startswith("/receipts/"):
        Get.receipt_detail(app, handler, path)
        return True
    return False


def handle_post(app: Any, handler: Any, path: str, raw_path: str, query: dict[str, list[str]]) -> bool:
    if app._active_original_page_proxy_disabled(handler, raw_path):
        return True
    if path == "/receipts/shares":
        Post.receipt_share_create(app, handler)
        return True
    if path == "/receipts/shares/customers":
        Post.receipt_share_customer(app, handler)
        return True
    if path == "/receipts/shares/preview":
        Post.receipt_share_preview(app, handler)
        return True
    share_action = app._receipt_share_action_route(path)
    if share_action is not None:
        Post.receipt_share_action(app, handler, *share_action)
        return True
    if path == "/receipts/sync":
        Post.receipts_sync(app, handler)
        return True
    if path.startswith("/receipts/") and path.endswith("/audit"):
        Post.receipt_audit(app, handler, path)
        return True
    return False
