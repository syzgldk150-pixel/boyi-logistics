"""Authenticated discovery/open bridge. The Agent re-resolves every opaque mount."""
from __future__ import annotations

from contextvars import ContextVar

from console.services.business_calls import call_business
from shared.page_extensions import PAGE_PATHS

_CURRENT_PAGE = ContextVar("current_extension_page", default="")
_BY_ROUTE = {path: page for page, path in PAGE_PATHS.items()}
_BY_ROUTE.update({"/portal": "overview", "/workspaces/ocr": "waybill_entry", "/workspaces/automations": "automations"})


def set_extension_page(path: str):
    _CURRENT_PAGE.set(_BY_ROUTE.get(path, ""))


def current_extension_page():
    return _CURRENT_PAGE.get()


def _respond(app, handler, result):
    if result.get("ok") is True and isinstance(result.get("data"), dict):
        return app._send_json(handler, 200, {"ok": True, "data": result["data"]})
    code = result.get("error_code")
    status = {"PAGE_EXTENSION_STALE": 409, "IDENTITY_PERMISSION_DENIED": 403,
              "PAGE_EXTENSION_INPUT": 422, "PAGE_EXTENSION_TIMEOUT": 504}.get(code, 502)
    if result.get("status") in {400, 403, 404, 409, 422, 429, 503}:
        status = result["status"]
    message = "插件入口已变更，请刷新页面。" if status == 409 else "暂时无法使用这个插件，请稍后再试。"
    return app._send_json(handler, status, {"ok": False, "message": message, "error_code": code or "EXTENSION_UNAVAILABLE"})


def list_extensions(app, handler, page):
    context = app._control_plane_read_context(handler)
    if context is None:
        return
    return _respond(app, handler, call_business(
        app, "page-list-" + page, {}, trusted_context=context, timeout_sec=10,
    ))


def open_extension(app, handler, page):
    context = app._control_plane_write_context(handler)
    if context is None:
        return
    params = app._read_control_plane_json(handler)
    if params is None:
        return
    return _respond(app, handler, call_business(
        app, "page-open-" + page, params, trusted_context=context, timeout_sec=45,
        request_id=str(handler.headers.get("X-Browser-Request-UUID") or ""),
    ))
