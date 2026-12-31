"""Bind a temporary Yunda report browser to the original site, staff and login."""
from __future__ import annotations

from agent.tms_runtime.report_browser import timeout_ms
from agent.tms_runtime.report_table import require
from agent.tms_runtime.session_support import YUNDA_BASE_ORIGIN, YUNDA_USER_INFO_URL


def actor(details, scope):
    require(isinstance(details, dict) and isinstance(details.get("username"), str) and details["username"].strip()
            and all(details.get(k) is True for k in ("enabled", "accountNonExpired", "accountNonLocked"))
            and all(details.get(k) and details[k] == scope[k] for k in ("orgCode", "websiteCode", "orgName")),
            code="AUTH_REQUIRED")
    return details["username"]


def check_browser(context, reader, staff):
    reply = context.request.get(YUNDA_USER_INFO_URL, headers={
        "X-Requested-With": "XMLHttpRequest", "Referer": YUNDA_BASE_ORIGIN + "/",
    }, max_redirects=0, timeout=timeout_ms(reader.budget, 6))
    try:
        require(reply.status == 200, code="AUTH_REQUIRED")
        body = reply.json()
        require(isinstance(body, dict) and body.get("code") == 200
                and actor(body.get("details"), reader.scope) == staff, code="AUTH_REQUIRED")
    finally:
        reply.dispose()
