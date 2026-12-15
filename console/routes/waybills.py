"""Waybill, dispatch, tracking and line-haul workspace routes."""

from __future__ import annotations

from http import HTTPStatus
from typing import Any


def handle_get(app: Any, handler: Any, path: str, _raw_path: str, query: dict[str, list[str]]) -> bool:
    if path == "/dispatch/drivers" or path.startswith("/dispatch/drivers/"):
        from console.services.driver_delivery import handle
        handle(app, handler, path)
        return True
    if path == "/line-waybills" or path.startswith("/line-waybills/"):
        from console.services.line_waybills import dispatch
        dispatch(app, handler, path, query, write=False)
        return True
    if path == "/dispatch":
        app._render_dispatch(handler, query)
        return True
    if path == "/tracking":
        app._render_tracking(handler, query)
        return True
    if path == "/waybills":
        app._render_waybills(handler, query)
        return True
    if path == "/line-haul-contacts":
        app._render_line_haul_contacts(handler, query)
        return True
    if path == "/waybills/photos":
        app._handle_waybill_photos(handler, query)
        return True
    if path == "/waybills/export.xlsx":
        app._handle_waybill_export(handler, query)
        return True
    if path == "/waybills/photo-image":
        app._handle_waybill_photo_image(handler, query)
        return True
    if path.startswith("/waybills/") and path.endswith(("/edit-data", "/edit-history")):
        waybill_id = app._parse_document_id(path)
        if waybill_id is None:
            app._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": "运单不存在。"})
        elif path.endswith("/edit-data"):
            app._handle_manual_waybill_edit_data(handler, waybill_id, query)
        else:
            app._handle_manual_waybill_edit_history(handler, waybill_id, query)
        return True
    if path.startswith("/waybills/") and path.endswith("/print-data"):
        waybill_id = app._parse_document_id(path)
        if waybill_id is None:
            app._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": "运单不存在。"})
        else:
            app._handle_waybill_print_data(handler, waybill_id, query)
        return True
    return False


def handle_post(app: Any, handler: Any, path: str, _raw_path: str, _query: dict[str, list[str]]) -> bool:
    if path == "/dispatch/drivers" or path.startswith("/dispatch/drivers/"):
        from console.services.driver_delivery import handle
        handle(app, handler, path)
        return True
    if path.startswith("/line-waybills/"):
        from console.services.line_waybills import dispatch
        dispatch(app, handler, path, _query, write=True)
        return True
    if path == "/tracking/query":
        app._handle_tracking_query(handler)
        return True
    if path == "/waybills/quote-options":
        app._handle_quote_options(handler)
        return True
    if path == "/waybills/manual":
        app._handle_manual_waybill(handler)
        return True
    if path == "/waybills/source-refresh":
        app._handle_waybill_source_refresh(handler)
        return True
    if path.startswith("/waybills/") and path.endswith("/manual-update"):
        waybill_id = app._parse_document_id(path)
        if waybill_id is None:
            app._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": "运单不存在。"})
        else:
            app._handle_manual_waybill_update(handler, waybill_id)
        return True
    if path.startswith("/waybills/") and path.endswith("/platform-print-log"):
        waybill_id = app._parse_document_id(path)
        if waybill_id is None:
            app._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": "运单不存在。"})
        else:
            app._handle_waybill_platform_print_log(handler, waybill_id, _query)
        return True
    if path.startswith("/waybills/") and path.endswith("/platform-link"):
        waybill_id = app._parse_document_id(path)
        if waybill_id is None:
            app._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": "运单不存在。"})
        else:
            app._handle_manual_waybill_link(handler, waybill_id)
        return True
    if path.startswith("/waybills/") and path.endswith("/status"):
        waybill_id = app._parse_document_id(path)
        if waybill_id is None:
            app._send_text(handler, HTTPStatus.NOT_FOUND, "Not found")
        else:
            app._handle_waybill_status_update(handler, waybill_id)
        return True
    if path == "/line-haul-contacts/create":
        app._handle_line_haul_contact_create(handler)
        return True
    if path == "/line-haul-contacts/import-paste":
        app._handle_line_haul_contact_import_paste(handler)
        return True
    if path.startswith("/line-haul-contacts/") and path.endswith("/update"):
        app._handle_line_haul_contact_update(handler, path)
        return True
    if path == "/line-haul-contacts/company/rename":
        app._handle_line_haul_company_rename(handler)
        return True
    if path.startswith("/line-haul-contacts/") and path.endswith("/delete"):
        app._handle_line_haul_contact_delete(handler, path)
        return True
    return False
