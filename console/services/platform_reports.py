"""Same-origin Console client of the signed, read-only platform reports tool."""
from __future__ import annotations

from datetime import datetime
from http import HTTPStatus

from console.services.business_calls import call_business
from shared.platform_reports import ACCOUNTS, LABELS, OPERATION, ZONE, checked, validated_result


def _allowed(app, handler):
    if app._is_super_admin_user(getattr(handler, "current_admin_user", None)):
        return True
    app._send_json(handler, HTTPStatus.FORBIDDEN, {"ok": False, "message": "仅后台超级管理员可查询原站报表。"})
    return False


def render_platform_reports(app, handler):
    if not _allowed(app, handler):
        return
    template = app.template_env.get_template("platform_reports.html")
    body = template.render(app_title=app.settings.app_title, accounts=ACCOUNTS, labels=LABELS,
                           today=datetime.now(ZONE).date().isoformat())
    app._send_html(handler, body)


def platform_reports_query(app, handler):
    if not _allowed(app, handler):
        return
    context = app._harness_write_context(handler)
    if context is None:
        return
    body = app._read_harness_json(handler, allowed_fields=frozenset({"query"}))
    if body is None:
        return
    try:
        params = checked(body["query"])
    except ValueError as error:
        app._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": str(error)})
        return
    result = call_business(app, OPERATION, params, trusted_context=context, timeout_sec=60)
    try:
        data = validated_result(params, result)
    except ValueError as error:
        status = result.get("status") if isinstance(result, dict) else None
        app._send_json(handler, status if status in (400, 401, 403, 429, 503, 504) else HTTPStatus.BAD_GATEWAY,
                       {"ok": False, "message": str(error)})
        return
    app._send_json(handler, HTTPStatus.OK, {"ok": True, "data": data})
