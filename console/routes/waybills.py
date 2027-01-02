"""Waybill, dispatch, tracking and line-haul workspace routes."""

from __future__ import annotations

from http import HTTPStatus
from typing import Any

from console.services.page_tools import Get, Post


def handle_get(app: Any, handler: Any, path: str, _raw_path: str, query: dict[str, list[str]]) -> bool:
    if path == "/dispatch/drivers" or path.startswith("/dispatch/drivers/"):
        Get.driver_delivery(app, handler, path)
        return True
    if path == "/line-waybills" or path.startswith("/line-waybills/"):
        Get.line_waybills(app, handler, path, query)
        return True
    if path in {"/electronic-labels", "/electronic-labels/lookup"}:
        Get.electronic_labels(app, handler, path, query)
        return True
    if path == "/dispatch":
        Get.render_dispatch(app, handler, query)
        return True
    if path == "/tracking":
        Get.render_tracking(app, handler, query)
        return True
    if path == "/waybills":
        Get.render_waybills(app, handler, query)
        return True
    if path == "/line-haul-contacts":
        Get.render_line_haul_contacts(app, handler, query)
        return True
    if path == "/waybills/photos":
        Get.waybill_photos(app, handler, query)
        return True
    if path == "/waybills/export.xlsx":
        Get.waybill_export(app, handler, query)
        return True
    if path == "/waybills/photo-image":
        Get.waybill_photo_image(app, handler, query)
        return True
    if path.startswith("/waybills/") and path.endswith(("/edit-data", "/edit-history")):
        waybill_id = app._parse_document_id(path)
        if waybill_id is None:
            app._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": "运单不存在。"})
        elif path.endswith("/edit-data"):
            Get.manual_waybill_edit_data(app, handler, waybill_id, query)
        else:
            Get.manual_waybill_edit_history(app, handler, waybill_id, query)
        return True
    if path.startswith("/waybills/") and path.endswith("/print-data"):
        waybill_id = app._parse_document_id(path)
        if waybill_id is None:
            app._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": "运单不存在。"})
        else:
            Get.waybill_print_data(app, handler, waybill_id, query)
        return True
    return False


def handle_post(app: Any, handler: Any, path: str, _raw_path: str, _query: dict[str, list[str]]) -> bool:
    if path == "/dispatch/drivers" or path.startswith("/dispatch/drivers/"):
        Post.driver_delivery(app, handler, path)
        return True
    if path.startswith("/line-waybills/"):
        Post.line_waybills(app, handler, path, _query)
        return True
    if path == "/tracking/query":
        Post.tracking_query(app, handler)
        return True
    if path == "/waybills/order-camera":
        Post.waybill_order_camera(app, handler)
        return True
    if path == "/waybills/order":
        Post.waybill_order(app, handler)
        return True
    if path == "/waybills/quote-options":
        Post.quote_options(app, handler)
        return True
    if path == "/waybills/manual":
        Post.manual_waybill(app, handler)
        return True
    if path == "/waybills/source-refresh":
        Post.waybill_source_refresh(app, handler)
        return True
    if path.startswith("/waybills/") and path.endswith("/manual-update"):
        waybill_id = app._parse_document_id(path)
        if waybill_id is None:
            app._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": "运单不存在。"})
        else:
            Post.manual_waybill_update(app, handler, waybill_id)
        return True
    if path.startswith("/waybills/") and path.endswith("/platform-print-log"):
        waybill_id = app._parse_document_id(path)
        if waybill_id is None:
            app._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": "运单不存在。"})
        else:
            Post.waybill_platform_print_log(app, handler, waybill_id, _query)
        return True
    if path.startswith("/waybills/") and path.endswith("/platform-link"):
        waybill_id = app._parse_document_id(path)
        if waybill_id is None:
            app._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": "运单不存在。"})
        else:
            Post.manual_waybill_link(app, handler, waybill_id)
        return True
    if path.startswith("/waybills/") and path.endswith("/status"):
        waybill_id = app._parse_document_id(path)
        if waybill_id is None:
            app._send_text(handler, HTTPStatus.NOT_FOUND, "Not found")
        else:
            Post.waybill_status_update(app, handler, waybill_id)
        return True
    if path == "/line-haul-contacts/create":
        Post.line_haul_contact_create(app, handler)
        return True
    if path == "/line-haul-contacts/import-paste":
        Post.line_haul_contact_import_paste(app, handler)
        return True
    if path.startswith("/line-haul-contacts/") and path.endswith("/update"):
        Post.line_haul_contact_update(app, handler, path)
        return True
    if path == "/line-haul-contacts/company/rename":
        Post.line_haul_company_rename(app, handler)
        return True
    if path.startswith("/line-haul-contacts/") and path.endswith("/delete"):
        Post.line_haul_contact_delete(app, handler, path)
        return True
    return False
