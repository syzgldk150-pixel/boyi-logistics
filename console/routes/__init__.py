"""Route boundary for the Console HTTP server.

The Console deliberately keeps ``ThreadingHTTPServer``.  These routers only
own path dispatch; domain operations remain on the application service until
they can be moved without changing an externally visible HTTP behaviour.
"""

from __future__ import annotations

from typing import Any

from . import (
    ai_service,
    auth,
    automation,
    business_modules,
    customer_service,
    extensions,
    finance,
    handbook,
    harness,
    llm_settings,
    monitoring,
    page_extensions,
    ocr,
    receipts,
    warehouse_monitor,
    waybills,
    waybill_entry_extensions,
)


class ConsoleRouteDispatcher:
    """Dispatch authenticated Console routes by bounded business area."""

    _ROUTERS = (
        auth,
        page_extensions,
        ai_service,
        business_modules,
        harness,
        handbook,
        llm_settings,
        extensions,
        automation,
        monitoring,
        finance,
        customer_service,
        receipts,
        ocr,
        waybill_entry_extensions,
        waybills,
        warehouse_monitor,
    )

    def handle_get(
        self,
        app: Any,
        handler: Any,
        path: str,
        raw_path: str,
        query: dict[str, list[str]],
    ) -> bool:
        for router in self._ROUTERS:
            if router.handle_get(app, handler, path, raw_path, query):
                return True
        return False

    def handle_post(
        self,
        app: Any,
        handler: Any,
        path: str,
        raw_path: str,
        query: dict[str, list[str]],
    ) -> bool:
        for router in self._ROUTERS:
            if router.handle_post(app, handler, path, raw_path, query):
                return True
        return False
