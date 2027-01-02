"""Console application services grouped by business responsibility."""

import ssl

from console.app_support import *  # noqa: F403
from console.services.business_calls import call_business
from console.services.waybill_printing import PLATFORM_LABEL_SOURCES, build_waybill_print_data, platform_print_binding
from shared.tracking_numbers import BEST_TRACKING_PATTERN


# One live provider query per (source, date range) at a time; identical
# concurrent requests share it, and no result is reused by a later query.
WAYBILL_REFRESH_WAIT_SECONDS = 100
_WAYBILL_REFRESH_LOCK = threading.Lock()
_WAYBILL_REFRESH_FLIGHTS: dict[tuple[str, str, str], dict[str, Any]] = {}


def _waybill_refresh_flight(key: tuple[str, str, str]) -> tuple[dict[str, Any], bool]:
    """Return the shared flight for ``key`` and whether the caller runs it."""

    with _WAYBILL_REFRESH_LOCK:
        flight = _WAYBILL_REFRESH_FLIGHTS.get(key)
        if flight is not None and not flight["done"].is_set():
            return flight, False
        flight = {"done": threading.Event(), "result": None, "finished_at": 0.0}
        _WAYBILL_REFRESH_FLIGHTS[key] = flight
        return flight, True


def _finish_waybill_refresh_flight(key: tuple[str, str, str], flight: dict[str, Any]) -> None:
    with _WAYBILL_REFRESH_LOCK:
        flight["finished_at"] = time.monotonic()
        # Results are never reused by a later query; waiters still read this one once.
        if _WAYBILL_REFRESH_FLIGHTS.get(key) is flight:
            del _WAYBILL_REFRESH_FLIGHTS[key]
        flight["done"].set()



def waybill_page_links(page: int, total_pages: int) -> list[int | None]:
    """Page numbers to show: first, last, the current page and its neighbours; None marks a gap."""
    total_pages = max(1, total_pages)
    shown = {1, total_pages, page - 1, page, page + 1}
    if page <= 3:
        shown.update({2, 3})
    if page >= total_pages - 2:
        shown.update({total_pages - 1, total_pages - 2})
    links: list[int | None] = []
    for number in sorted(n for n in shown if 1 <= n <= total_pages):
        if links and number - (links[-1] or 0) > 1:
            links.append(None)
        links.append(number)
    return links


class WaybillsReceiptsServiceMixin:
    def _render_dispatch(self, handler: BaseHTTPRequestHandler, query: dict) -> None:
        dispatch_config = {
            "amap_js_key":        self.settings.amap_api_key or "YOUR_AMAP_JS_API_KEY",
            "amap_security_code": self.settings.amap_security_code or "",
        }
        dispatch_sdk_should_load = not dispatch_config["amap_js_key"].startswith("YOUR_")
        template = self.template_env.get_template("dispatch.html")
        body = template.render(
            app_title=self.settings.app_title,
            dispatch_config=dispatch_config,
            dispatch_sdk_should_load=dispatch_sdk_should_load,
            message=query.get("message", [""])[0],
            message_kind=query.get("kind", ["info"])[0],
        )
        self._send_html(handler, body)

    def _render_tracking(self, handler: BaseHTTPRequestHandler, query: dict) -> None:
        template = self.template_env.get_template("tracking.html")
        body = template.render(
            app_title=self.settings.app_title,
            initial_tracking_number=query.get("tracking_number", [""])[0].strip(),
            # Set by a Boyi waybill's linked platform waybill; unknown values are ignored.
            initial_provider=self._tracking_provider(query.get("provider", [""])[0]),
            best_tracking_pattern=BEST_TRACKING_PATTERN,
            message=query.get("message", [""])[0],
            message_kind=query.get("kind", ["info"])[0],
        )
        self._send_html(handler, body)

    @staticmethod
    def _waybill_sync_date_span(filters: dict[str, Any]) -> tuple[str, str, str]:
        date_from = str(filters.get("date_from") or "").strip()
        date_to = str(filters.get("date_to") or "").strip()
        if not date_from and not date_to:
            return "", "", ""

        start_text = (date_from or date_to).replace("/", "-")
        end_text = (date_to or date_from).replace("/", "-")
        try:
            start_date = datetime.strptime(start_text, "%Y-%m-%d").date()
            end_date = datetime.strptime(end_text, "%Y-%m-%d").date()
        except ValueError:
            return "", "", "开单日期格式无效，请重新选择日期。"
        if start_date > end_date:
            return "", "", "开单开始日期不能晚于结束日期，请重新选择日期。"
        if (end_date - start_date).days + 1 > 31:
            return "", "", "原平台最多按 31 天查询，请缩小开单日期范围后重新查询。"
        return start_date.isoformat(), end_date.isoformat(), ""

    @staticmethod
    def _waybill_sync_providers(source: str) -> list[str]:
        if source == "all":
            return ["ronghui", "yunda"]
        if source in {"ronghui", "yunda"}:
            return [source]
        return []

    @staticmethod
    def _waybill_default_date() -> str:
        return datetime.now().strftime("%Y/%m/%d")

    @staticmethod
    def _waybill_sync_message_from_agent(provider_label: str, tool_result: dict[str, Any]) -> str:
        fetched = tool_result.get("fetched")
        sql_upserted = tool_result.get("sql_upserted")
        sql_deleted = tool_result.get("sql_deleted_stale")
        parts = []
        if fetched not in (None, ""):
            parts.append(f"拉取 {fetched} 条")
        if sql_upserted not in (None, ""):
            parts.append(f"入库 {sql_upserted} 条")
        if sql_deleted not in (None, "", 0):
            parts.append(f"清理旧数据 {sql_deleted} 条")
        return f"已刷新{provider_label}" + (f"（{'，'.join(parts)}）" if parts else "")

    @staticmethod
    def _waybill_agent_error_text(result: dict[str, Any]) -> str:
        error = result.get("error")
        if isinstance(error, dict):
            return str(error.get("error") or error.get("message") or error.get("detail") or error)
        if error:
            return str(error)
        return "智能服务调用失败。"

    def _waybill_source_refresh_plan(
        self,
        handler: BaseHTTPRequestHandler,
        filters: dict[str, Any],
    ) -> tuple[dict[str, str] | None, list[str]]:
        """Decide, without network I/O, whether this query may backfill sources."""

        if not self._waybill_sync_providers(str(filters.get("source") or "all")):
            return None, []
        start, end, error = self._waybill_sync_date_span(filters)
        if error:
            return None, [error]
        if not start:
            start = end = self._waybill_default_date().replace("/", "-")
        # A browser page read uses the same authenticated principal as other
        # direct business reads. Never invent an account from a provider name.
        user = getattr(handler, "current_admin_user", None)
        if self._mysql_console_principal(user) is None:
            return None, ["查询原平台需要已登录的管理员会话。"]
        return {"source": str(filters["source"]), "date_from": start, "date_to": end}, []

    def _refresh_waybill_sources(
        self,
        principal: dict[str, Any],
        plan: dict[str, str],
    ) -> dict[str, Any]:
        """Run one direct, scoped provider backfill; never raise to the page."""

        import uuid
        try:
            result = self._agent_request("POST", "/internal/v1/mcp/business/send-waybills-query", payload={
                "params": dict(plan),
                "request_id": str(uuid.uuid4()), "timeout_sec": 90,
            }, timeout=95, console_principal=principal)
        except Exception:
            result = {"ok": False}
        if not isinstance(result, dict):
            result = {"ok": False}
        data = result.get("data") if isinstance(result.get("data"), dict) else result
        complete = bool(result.get("ok")) and isinstance(data, dict) and data.get("complete") is True
        return {
            "complete": complete,
            "messages": ["已按原平台覆盖范围更新数据，列表和汇总使用同一数据库快照。"] if complete else [],
            "warnings": [] if complete else self._waybill_refresh_failure_reasons(result, data),
            "refreshed_at": datetime.now().strftime("%H:%M"),
        }

    @staticmethod
    def _waybill_refresh_failure_reasons(result: dict[str, Any], data: Any) -> list[str]:
        """Say which platform failed and why, from Agent codes only (never raw text)."""

        labels = {"ronghui": "融辉", "yunda": "韵达"}
        texts = {
            "WAYBILL_SOURCE_LOGIN_REQUIRED": "账号未登录或登录已失效，请到“业务账号”重新登录",
            "WAYBILL_QUERY_TIMEOUT_BEFORE_PUBLISH": "查询超时，请缩小日期范围后重试",
            "WAYBILL_SOURCE_SCOPE_UNVERIFIED": "无法核实查询账号（检查寄件同步插件的账号绑定）",
            "WAYBILL_SOURCE_SCOPE_CHANGED": "查询期间账号网点发生变化",
            "WAYBILL_SOURCE_DATE_MISMATCH": "原平台返回了其他日期的数据",
            "WAYBILL_SOURCE_NORMALIZATION_LOST_ROWS": "原平台数据转换后条数不一致",
            "WAYBILL_SOURCE_QUERY_FAILED": "查询失败",
        }
        reasons = []
        errors = data.get("errors") if isinstance(data, dict) else None
        for item in errors if isinstance(errors, list) else []:
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or "")
            detail = texts.get(code, "查询失败")
            tag = "，".join(value for value in (code, str(item.get("reason") or "")) if value)
            reasons.append(f"{labels.get(str(item.get('source') or ''), '原平台')}{detail}（{tag}）")
        if not reasons:
            code = str(result.get("error_code") or "")
            if code == "agent_timeout":
                reasons.append("原平台查询超时，请缩小日期范围后重试。")
            else:
                reasons.append("原平台没有完整返回本次查询，请稍后重新查询" + (f"（{code}）" if code else "") + "。")
        return reasons

    def _handle_waybill_source_refresh(self, handler: BaseHTTPRequestHandler) -> None:
        """Backfill provider data after the page already showed the snapshot.

        Identical concurrent requests share one Agent call; a complete result
        is reused for two minutes so pagination, sorting and repeated clicks
        do not page every provider again. Failures are never cached.
        """

        context = self._control_plane_write_context(handler)
        if context is None:
            return
        values = self._read_control_plane_json(handler)
        if values is None:
            return
        if (
            not isinstance(values, dict)
            or set(values) != {"source", "date_from", "date_to"}
            or any(not isinstance(value, str) for value in values.values())
            or values["source"] not in {"all", *WAYBILL_SOURCE_LABELS}
        ):
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {
                "ok": False, "message": "补查参数无效，请重新查询。"})
            return
        source = str(values.get("source") or "all").strip().lower() or "all"
        filters = {
            "source": source,
            "date_from": normalize_open_date(str(values.get("date_from") or "")),
            "date_to": normalize_open_date(str(values.get("date_to") or "")),
        }
        plan, warnings = self._waybill_source_refresh_plan(handler, filters)
        if plan is None:
            self._send_json(handler, HTTPStatus.OK, {"ok": True, "data": {
                "refreshed": False, "complete": False, "messages": [], "warnings": warnings,
                "refreshed_at": "", "reused": False}})
            return
        key = (plan["source"], plan["date_from"], plan["date_to"])
        flight, owner = _waybill_refresh_flight(key)
        if owner:
            try:
                flight["result"] = self._refresh_waybill_sources(context["_console_principal"], plan)
            finally:
                _finish_waybill_refresh_flight(key, flight)
        elif not flight["done"].wait(WAYBILL_REFRESH_WAIT_SECONDS):
            self._send_json(handler, HTTPStatus.OK, {"ok": True, "data": {
                "refreshed": False, "complete": False, "messages": [],
                "warnings": ["原平台补查仍在进行，请稍后重新查询。"], "refreshed_at": "", "reused": True}})
            return
        result = dict(flight.get("result") or {
            "complete": False, "messages": [],
            "warnings": ["原平台没有完整返回本次查询，请稍后重新查询。"],
            "refreshed_at": ""})
        self._send_json(handler, HTTPStatus.OK, {"ok": True, "data": {
            "refreshed": True, **result, "reused": not owner,
            "date_from": plan["date_from"], "date_to": plan["date_to"]}})

    def _render_waybills(self, handler: BaseHTTPRequestHandler, query: dict) -> None:
        def first_value(name: str, default: str = "") -> str:
            return str(query.get(name, [default])[0] or "").strip()

        def positive_int(name: str, default: int) -> int:
            try:
                return max(int(first_value(name, str(default))), 1)
            except ValueError:
                return default

        requested_date_from = normalize_open_date(first_value("date_from")).replace("-", "/")
        requested_date_to = normalize_open_date(first_value("date_to")).replace("-", "/")
        filters = {
            "q": first_value("q"),
            "date_from": requested_date_from,
            "date_to": requested_date_to,
            "status": first_value("status", "all").lower() or "all",
            "source": first_value("source", "all").lower() or "all",
            "payment_method": first_value("payment_method"),
            "delivery_method": first_value("delivery_method"),
            "sort": first_value("sort", "open_date_desc") or "open_date_desc",
        }
        if filters["status"] != "all":
            filters["status"] = normalize_waybill_status(filters["status"])
        if filters["source"] not in {"all", *WAYBILL_SOURCE_LABELS.keys()}:
            filters["source"] = "all"
        if filters["sort"] not in {"open_date_desc", "open_date_asc"}:
            filters["sort"] = "open_date_desc"
        page = positive_int("page", 1)
        page_size = min(max(positive_int("page_size", 50), 10), 100)
        # A keyword (运单号/电话/收货人/发货人) with a date range is an ordinary live query of
        # that range (2026-11-23: the page's date must apply). Only a keyword without any date
        # reads every stored date, since 融辉/韵达 are only queried by date.
        keyword_search = bool(filters["q"]) and not (requested_date_from or requested_date_to)
        if not keyword_search and self._waybill_sync_providers(filters["source"]) and not (requested_date_from or requested_date_to) and (
            filters["q"] or filters["payment_method"] or filters["delivery_method"]
            or filters["status"] != "all" or filters["source"] != "all"
        ):
            # Platforms are queried by date; the list must cover exactly the fetched range.
            requested_date_from = requested_date_to = self._waybill_default_date()
            filters["date_from"] = filters["date_to"] = requested_date_from
        has_requested_date_filter = bool(requested_date_from or requested_date_to)
        has_active_non_date_filters = any(
            str(filters.get(name, "") or "").strip()
            for name in ("q", "payment_method", "delivery_method")
        ) or filters["status"] != "all" or filters["source"] != "all"
        if not has_requested_date_filter and not has_active_non_date_filters:
            today = self._waybill_default_date()
            filters["date_from"] = today
            filters["date_to"] = today
        has_active_filters = has_requested_date_filter or has_active_non_date_filters

        status_options = [
            {"value": "all", "label": "全部状态", "tone": "muted"},
            *[
                {"value": value, "label": label, "tone": WAYBILL_STATUS_TONES[value]}
                for value, label in WAYBILL_STATUS_LABELS.items()
            ],
        ]
        source_options = [
            {"value": "all", "label": "全部来源"},
            *[
                {"value": value, "label": label}
                for value, label in WAYBILL_SOURCE_LABELS.items()
            ],
        ]
        payment_options = ["", "现付", "寄付", "到付", "提付", "月结"]
        delivery_options = ["", "送货", "自提", "派送"]
        sort_options = [
            {"value": "open_date_desc", "label": "按开单日期倒序"},
            {"value": "open_date_asc", "label": "按开单日期正序"},
        ]

        def empty_result() -> dict[str, Any]:
            result = {
                "rows": [],
                "summary": {
                    "total": 0,
                    "manual_count": 0,
                    "ocr_count": 0,
                    "fee_total": "0.00",
                    "opening_cost_total": "0.00",
                    "insurance_total": "0.00",
                    "cod_total": "0.00",
                    "pickup_payment_total": "0.00",
                    "invalid_money_count": 0,
                    "latest_created_at": "",
                    "latest_open_date": "",
                },
                "pagination": {
                    "page": 1,
                    "page_size": page_size,
                    "total": 0,
                    "total_pages": 1,
                    "offset": 0,
                    "has_prev": False,
                    "has_next": False,
                },
            }
            return result

        # The page shows the stored snapshot at once; an explicit query then
        # asks /waybills/source-refresh to backfill providers asynchronously.
        sync_status: dict[str, list[str]] = {"messages": [], "warnings": []}
        source_refresh: dict[str, str] | None = None
        if has_active_filters and not keyword_search:
            source_refresh, sync_status["warnings"] = self._waybill_source_refresh_plan(handler, filters)
        # Rows of 融辉/韵达 are shown only right after a live query (the browser's own list read).
        # A full page or tab load waits for that query instead of showing stored rows.
        list_read = str(getattr(handler, "headers", {}).get("X-Requested-With") or "") == "WaybillAjaxSearch"
        provider_query = has_active_filters and not keyword_search and bool(self._waybill_sync_providers(filters["source"]))
        live_pending = provider_query and source_refresh is not None and not list_read

        if has_active_filters and not live_pending and not (provider_query and source_refresh is None):
            try:
                result = self.repository.search_waybills(
                    filters, page=page, page_size=page_size, include_amounts=False,
                )
                db_error = ""
            except Exception as exc:
                result = empty_result()
                db_error = str(exc)
        else:
            result = empty_result()
            db_error = ""

        pagination = result["pagination"]
        base_query = {
            **{
                k: v
                for k, v in filters.items()
                if str(v) and not (k in {"status", "source"} and v == "all")
            },
            "page_size": str(pagination["page_size"]),
        }
        prev_url = ""
        next_url = ""
        if pagination["has_prev"]:
            prev_url = "/waybills?" + urlencode({**base_query, "page": pagination["page"] - 1})
        if pagination["has_next"]:
            next_url = "/waybills?" + urlencode({**base_query, "page": pagination["page"] + 1})
        current_url = "/waybills?" + urlencode({**base_query, "page": pagination["page"]})
        page_url_base = "/waybills?" + urlencode(base_query) + ("&" if base_query else "") + "page="

        template = self.template_env.get_template("waybills.html")
        body = template.render(
            app_title=self.settings.app_title,
            filters=filters,
            rows=result["rows"],
            summary=result["summary"],
            pagination=pagination,
            prev_url=prev_url,
            next_url=next_url,
            current_url=current_url,
            page_links=waybill_page_links(int(pagination["page"]), int(pagination["total_pages"])),
            page_url_base=page_url_base,
            status_options=status_options,
            status_counts=result.get("status_counts"),
            query_blocked=provider_query and source_refresh is None,
            source_options=source_options,
            payment_options=payment_options,
            delivery_options=delivery_options,
            sort_options=sort_options,
            db_error=db_error,
            sync_status=sync_status,
            source_refresh=source_refresh,
            live_pending=live_pending,
            message=query.get("message", [""])[0],
            message_kind=query.get("kind", ["info"])[0],
        )
        self._send_html(handler, body)

    @staticmethod
    def _receipt_default_date() -> str:
        return datetime.now().strftime("%Y-%m-%d")

    @classmethod
    def _receipt_default_range(cls) -> tuple[str, str]:
        """回单管理不选日期时默认过去 7 天（含今天；2026-12-03 用户定，原为只查今天）。"""
        today = datetime.strptime(cls._receipt_default_date(), "%Y-%m-%d")
        return (today - timedelta(days=6)).strftime("%Y-%m-%d"), today.strftime("%Y-%m-%d")

    def _receipt_filters_from_query(self, query: dict[str, list[str]]) -> dict[str, str]:
        def first_value(name: str, default: str = "") -> str:
            return str((query or {}).get(name, [default])[0] or "").strip()

        platform = first_value("platform", "all").lower() or "all"
        if platform not in {"all", "yunda", "ronghui"}:
            platform = "all"
        photo_status = first_value("photo_status", "all").lower() or "all"
        if photo_status not in {"all", "has_photo", "missing_photo"}:
            photo_status = "all"
        date_from = first_value("date_from")
        date_to = first_value("date_to")
        if not date_from and not date_to:
            date_from, date_to = self._receipt_default_range()
        return {
            "platform": platform,
            "direction": "send",
            "q": first_value("q"),
            "receipt_status": first_value("receipt_status", "all") or "all",
            "audit_status": first_value("audit_status", "all") or "all",
            "photo_status": photo_status,
            "date_from": date_from,
            "date_to": date_to,
        }

    def _receipt_positive_int(self, query: dict[str, list[str]], name: str, default: int) -> int:
        try:
            return max(int(str(query.get(name, [str(default)])[0] or default)), 1)
        except (TypeError, ValueError):
            return default

    def _receipt_query_requested(self, query: dict[str, list[str]]) -> bool:
        raw = str(query.get("queried", [""])[0] or "").strip().lower()
        return raw in {"1", "true", "yes"}

    def _empty_receipt_search_result(self, *, page_size: int) -> dict[str, Any]:
        return {
            "rows": [],
            "pagination": {
                "page": 1,
                "page_size": page_size,
                "total": 0,
                "total_pages": 1,
                "offset": 0,
                "has_prev": False,
                "has_next": False,
            },
        }

    def _render_receipts(self, handler: BaseHTTPRequestHandler, query: dict[str, list[str]]) -> None:
        filters = self._receipt_filters_from_query(query)
        page = self._receipt_positive_int(query, "page", 1)
        page_size = min(max(self._receipt_positive_int(query, "page_size", 50), 10), 100)
        query_requested = self._receipt_query_requested(query)
        db_error = ""
        if not query_requested:
            result = self._empty_receipt_search_result(page_size=page_size)
        else:
            try:
                context = self._control_plane_read_context(handler)
                if context is None:
                    return
                result = self._query_receipts_live(filters, page=page, page_size=page_size, trusted_context=context)
            except Exception as exc:
                result = self._empty_receipt_search_result(page_size=page_size)
                db_error = str(exc)
        pagination = result["pagination"]
        base_query = {
            key: value
            for key, value in filters.items()
            if str(value or "").strip() and value != "all"
        }
        if query_requested:
            base_query["queried"] = "1"
        base_query["page_size"] = str(pagination["page_size"])
        prev_url = ""
        next_url = ""
        if pagination.get("has_prev"):
            prev_url = "/receipts?" + urlencode({**base_query, "page": pagination["page"] - 1})
        if pagination.get("has_next"):
            next_url = "/receipts?" + urlencode({**base_query, "page": pagination["page"] + 1})
        template = self.template_env.get_template("receipts.html")
        body = template.render(
            app_title=self.settings.app_title,
            filters=filters,
            rows=result["rows"],
            pagination=pagination,
            prev_url=prev_url,
            next_url=next_url,
            query_requested=query_requested,
            db_error=db_error,
            message=query.get("message", [""])[0],
            message_kind=query.get("kind", ["info"])[0],
            can_share=self._can_manage_receipt_shares(handler),
        )
        self._send_html(handler, body)

    def _handle_receipts_data(self, handler: BaseHTTPRequestHandler, query: dict[str, list[str]]) -> None:
        trusted_context = self._control_plane_read_context(handler)
        if trusted_context is None:
            return
        filters = self._receipt_filters_from_query(query)
        page = self._receipt_positive_int(query, "page", 1)
        page_size = min(max(self._receipt_positive_int(query, "page_size", 50), 10), 100)
        if not self._receipt_query_requested(query):
            self._send_json(handler, HTTPStatus.OK, {"ok": True, "data": self._empty_receipt_search_result(page_size=page_size)})
            return
        try:
            result = self._query_receipts_live(filters, page=page, page_size=page_size, trusted_context=trusted_context)
        except Exception as exc:
            self._send_json(
                handler,
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"ok": False, "message": f"回单列表查询失败：{exc}", "data": {"rows": [], "pagination": {}}},
            )
            return
        self._send_json(handler, HTTPStatus.OK, {"ok": True, "data": result})

    def _parse_receipt_path_id(self, path: str, prefix: str) -> int | None:
        raw = str(path or "").strip().rstrip("/")
        if not raw.startswith(prefix):
            return None
        tail = raw[len(prefix) :].strip("/")
        if not tail or "/" in tail:
            return None
        try:
            return int(tail)
        except ValueError:
            return None

    def _receipt_detail_text(self, value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, (list, tuple, set)):
            parts = [self._receipt_detail_text(item) for item in value]
            return " / ".join(part for part in parts if part)
        if isinstance(value, dict):
            for key in ("text", "value", "name", "title", "link"):
                text = self._receipt_detail_text(value.get(key))
                if text:
                    return text
            parts = [self._receipt_detail_text(item) for item in value.values()]
            return " / ".join(part for part in parts if part)
        text = str(value).strip()
        if text.startswith("="):
            text = text[1:].strip()
        if len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
            text = text[1:-1].strip()
        return re.sub(r"\s+", " ", text).strip()

    def _receipt_detail_missing(self, summary: dict[str, Any]) -> list[str]:
        return [key for key in RECEIPT_DETAIL_KEYS if not self._receipt_detail_text(summary.get(key))]

    def _receipt_detail_append_source(self, sources: list[str], source: str) -> None:
        if source and source not in sources:
            sources.append(source)

    def _receipt_detail_merge_missing(
        self,
        summary: dict[str, str],
        values: dict[str, Any],
        *,
        source: str,
        sources: list[str],
    ) -> bool:
        filled = False
        for key in RECEIPT_DETAIL_KEYS:
            if self._receipt_detail_text(summary.get(key)):
                continue
            text = self._receipt_detail_text(values.get(key))
            if not text:
                continue
            summary[key] = text
            filled = True
        if filled:
            self._receipt_detail_append_source(sources, source)
        return filled

    def _receipt_detail_summary_from_record(self, record: dict[str, Any]) -> tuple[dict[str, str], list[str]]:
        raw_payload = record.get("raw_payload")
        existing = record.get("detail_summary")
        if isinstance(existing, dict):
            base = {key: self._receipt_detail_text(existing.get(key)) for key in RECEIPT_DETAIL_KEYS}
        else:
            base = DocumentRepository._receipt_detail_summary(raw_payload, record)
            base = {key: self._receipt_detail_text(base.get(key)) for key in RECEIPT_DETAIL_KEYS}
        if not self._receipt_detail_text(base.get("waybill_no")):
            base["waybill_no"] = self._receipt_detail_text(record.get("waybill_no") or record.get("receipt_no"))

        sources: list[str] = []
        raw_only = DocumentRepository._receipt_detail_summary(raw_payload, {})
        if any(self._receipt_detail_text(raw_only.get(key)) for key in RECEIPT_DETAIL_KEYS):
            self._receipt_detail_append_source(sources, "raw_payload")
        return base, sources

    def _receipt_detail_weight_volume(self, value: Any) -> dict[str, str]:
        text = self._receipt_detail_text(value)
        if not text:
            return {}
        result: dict[str, str] = {}
        weight_match = re.search(r"实际重量\s*[:：]?\s*([^/；;|,\n]+)", text)
        if weight_match:
            result["actual_weight"] = weight_match.group(1).strip()
        volume_match = re.search(r"(?:^|[/；;|,\s])体积(?!重)\s*[:：]?\s*([^/；;|,\n]+)", text)
        if volume_match:
            result["volume"] = volume_match.group(1).strip()
        return result

    def _receipt_detail_from_local_waybill(self, waybill: dict[str, Any] | None) -> dict[str, str]:
        if not isinstance(waybill, dict):
            return {}
        values = {
            "recipient_name": waybill.get("receiver_name"),
            "recipient_address": waybill.get("receiver_address"),
            "goods_name": waybill.get("goods_name_lines"),
            "package_type": waybill.get("package_type_lines"),
            "piece_count": waybill.get("quantity_lines"),
            "waybill_no": waybill.get("waybill_no"),
        }
        values.update(self._receipt_detail_weight_volume(waybill.get("weight_volume")))
        return {key: self._receipt_detail_text(values.get(key)) for key in RECEIPT_DETAIL_KEYS if self._receipt_detail_text(values.get(key))}

    def _receipt_detail_platform(self, record: dict[str, Any]) -> str:
        return str(record.get("platform") or "").strip().lower()

    def _receipt_detail_should_query_tms(self, record: dict[str, Any], waybill_no: str) -> bool:
        platform = self._receipt_detail_platform(record)
        code = str(waybill_no or "").strip().upper()
        return platform in {"ronghui", "r7"} or code.startswith("R")

    def _receipt_detail_should_query_yunda(self, record: dict[str, Any], waybill_no: str) -> bool:
        return self._receipt_detail_platform(record) == "yunda" and bool(str(waybill_no or "").strip())

    def _receipt_detail_first_matching_row(self, rows: list[Any], waybill_no: str) -> tuple[dict[str, Any] | None, str]:
        wanted = str(waybill_no or "").strip()
        dict_rows = [row for row in rows if isinstance(row, dict)]
        if not dict_rows:
            return None, "未返回详情行"
        matches = []
        for row in dict_rows:
            for key in ("waybill_no", "bill_code", "billCode", "tracking_number", "trackingNumber"):
                if self._receipt_detail_text(row.get(key)) == wanted:
                    matches.append(row)
                    break
        if len(matches) == 1:
            return matches[0], ""
        if not matches and len(dict_rows) == 1:
            return dict_rows[0], ""
        return None, f"返回 {len(dict_rows)} 行但无法精确匹配单号 {wanted}"

    def _receipt_detail_rows_from_agent_payload(self, payload: Any) -> list[Any]:
        current = payload
        for _ in range(4):
            if isinstance(current, list):
                return current
            if not isinstance(current, dict):
                return []
            for key in ("records", "rows", "items"):
                value = current.get(key)
                if isinstance(value, list):
                    return value
            current = current.get("data")
        return []

    def _receipt_detail_from_tms(self, waybill_no: str) -> tuple[dict[str, str], str]:
        payload = {
            "params": {
                "bill_codes": [waybill_no],
                "decrypt_masked": True,
                "browser_headless": True,
                "browser_timeout_ms": 30_000,
                "browser_batch_size": 1,
                "browser_max_workers": 1,
                "max_workers": 1,
            },
            "timeout_sec": max(45, min(120, int(getattr(self.settings, "agent_timeout_seconds", 30) or 30) + 15)),
        }
        response = call_business(self, "query_waybill_detail", payload["params"],
            trusted_context={"_console_principal": self._mysql_console_principal()},
            timeout_sec=payload["timeout_sec"])
        if not response.get("ok"):
            return {}, self._receipt_detail_text(response.get("error")) or "融辉详情接口不可达"
        data = response.get("data")
        if isinstance(data, dict) and data.get("ok") is False:
            return {}, self._receipt_detail_text(data.get("message") or data.get("error")) or "融辉详情接口返回失败"
        row, error = self._receipt_detail_first_matching_row(self._receipt_detail_rows_from_agent_payload(data), waybill_no)
        if error:
            return {}, error
        if not row:
            return {}, "融辉详情接口未返回数据"
        values = {
            "recipient_name": row.get("recipient_name"),
            "recipient_address": row.get("recipient_address"),
            "goods_name": row.get("goods_name"),
            "package_type": row.get("package_type"),
            "piece_count": row.get("quantity") or row.get("piece_count"),
            "actual_weight": row.get("actual_weight"),
            "volume": row.get("volume"),
            "waybill_no": row.get("tracking_number") or row.get("waybill_no") or row.get("bill_code"),
        }
        return {key: self._receipt_detail_text(values.get(key)) for key in RECEIPT_DETAIL_KEYS if self._receipt_detail_text(values.get(key))}, ""

    def _receipt_detail_from_yunda(self, waybill_no: str) -> tuple[dict[str, str], str]:
        response = call_business(self, "yunda_waybill_tracking", {"tracking_number": waybill_no},
            trusted_context={"_console_principal": self._mysql_console_principal()},
            timeout_sec=max(45, min(120, int(getattr(self.settings, "agent_timeout_seconds", 30) or 30) + 15)))
        if not response.get("ok"):
            return {}, self._receipt_detail_text(response.get("error")) or "韵达详情接口不可达"
        data = response.get("data")
        for _ in range(4):
            if not isinstance(data, dict) or "waybill_stub" in data or not isinstance(data.get("data"), dict):
                break
            data = data["data"]
        if not isinstance(data, dict):
            return {}, "韵达详情接口返回格式异常"
        if data.get("ok") is False:
            return {}, self._receipt_detail_text(data.get("message") or data.get("error")) or "韵达详情接口返回失败"
        stub = data.get("waybill_stub")
        if not isinstance(stub, dict) or not stub:
            return {}, "韵达详情接口未返回数据"
        if self._receipt_detail_text(stub.get("waybill_no")) != waybill_no:
            return {}, "韵达详情接口返回的运单号不一致"
        values = {
            "recipient_name": stub.get("recipient_name"),
            "recipient_address": stub.get("disp_address"),
            "goods_name": stub.get("goods_name"),
            "package_type": stub.get("package_type"),
            "piece_count": stub.get("pieces"),
            "actual_weight": stub.get("weight"),
            "volume": stub.get("volume"),
            "waybill_no": stub.get("waybill_no"),
        }
        return {key: self._receipt_detail_text(values.get(key)) for key in RECEIPT_DETAIL_KEYS if self._receipt_detail_text(values.get(key))}, ""

    def _enrich_receipt_detail_record(self, record: dict[str, Any]) -> dict[str, Any]:
        enriched = dict(record)
        summary, sources = self._receipt_detail_summary_from_record(enriched)
        errors: list[str] = []
        waybill_no = self._receipt_detail_text(summary.get("waybill_no") or enriched.get("waybill_no"))

        if waybill_no and self._receipt_detail_missing(summary):
            platform = self._receipt_detail_platform(enriched)
            try:
                waybill = self.repository.get_waybill_by_no(waybill_no, source=platform if platform else None)
            except Exception as exc:
                waybill = None
                errors.append(f"local_waybills: {exc}")
            self._receipt_detail_merge_missing(
                summary,
                self._receipt_detail_from_local_waybill(waybill),
                source="local_waybills",
                sources=sources,
            )

        if waybill_no and self._receipt_detail_missing(summary) and self._receipt_detail_should_query_tms(enriched, waybill_no):
            values, error = self._receipt_detail_from_tms(waybill_no)
            if error:
                errors.append(f"tms_detail: {error}")
            self._receipt_detail_merge_missing(summary, values, source="tms_detail", sources=sources)

        if waybill_no and self._receipt_detail_missing(summary) and self._receipt_detail_should_query_yunda(enriched, waybill_no):
            values, error = self._receipt_detail_from_yunda(waybill_no)
            if error:
                errors.append(f"yunda_detail: {error}")
            self._receipt_detail_merge_missing(summary, values, source="yunda_detail", sources=sources)

        enriched["detail_summary"] = {key: self._receipt_detail_text(summary.get(key)) for key in RECEIPT_DETAIL_KEYS}
        enriched["detail_summary_source"] = ",".join(sources) if sources else "无数据"
        enriched["detail_summary_missing"] = self._receipt_detail_missing(enriched["detail_summary"])
        if errors:
            enriched["detail_summary_error"] = "；".join(errors)
        else:
            enriched.pop("detail_summary_error", None)
        return enriched

    def _handle_receipt_detail(self, handler: BaseHTTPRequestHandler, path: str) -> None:
        receipt_id = self._parse_receipt_path_id(path, "/receipts/")
        if receipt_id is None:
            self._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": "回单不存在。"})
            return
        try:
            detail = self.repository.get_receipt_detail(receipt_id)
        except Exception as exc:
            self._send_json(handler, HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "message": f"回单详情查询失败：{exc}"})
            return
        if not detail:
            self._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": "回单不存在。"})
            return
        record = detail.get("record") if isinstance(detail, dict) else None
        if isinstance(record, dict):
            detail = dict(detail)
            detail["record"] = self._enrich_receipt_detail_record(record)
        self._send_json(handler, HTTPStatus.OK, {"ok": True, "data": detail})

    def _parse_receipt_audit_path_id(self, path: str) -> int | None:
        raw = str(path or "").strip().rstrip("/")
        prefix = "/receipts/"
        suffix = "/audit"
        if not raw.startswith(prefix) or not raw.endswith(suffix):
            return None
        tail = raw[len(prefix) : -len(suffix)].strip("/")
        if not tail or "/" in tail:
            return None
        try:
            return int(tail)
        except ValueError:
            return None

    def _parse_receipt_audit_body(self, handler: BaseHTTPRequestHandler) -> dict[str, Any]:
        raw_body = self._read_request_body(handler)
        if not raw_body:
            return {}
        content_type = str(handler.headers.get("Content-Type") or "").lower()
        if "json" in content_type:
            try:
                payload = json.loads(raw_body.decode("utf-8"))
            except json.JSONDecodeError:
                return {}
            return payload if isinstance(payload, dict) else {}
        parsed = parse_qs(raw_body.decode("utf-8", errors="replace"), keep_blank_values=True)
        return {str(key): str(values[-1] if values else "") for key, values in parsed.items()}

    def _handle_receipt_audit(self, handler: BaseHTTPRequestHandler, path: str) -> None:
        trusted_context = self._control_plane_write_context(handler)
        if trusted_context is None:
            return
        receipt_id = self._parse_receipt_audit_path_id(path)
        if receipt_id is None:
            self._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": "回单不存在。"})
            return
        body = self._parse_receipt_audit_body(handler)
        result_value = str(body.get("result") or "").strip().lower()
        if result_value not in {"passed", "passed_no_return", "failed"}:
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": "审核结果必须是 passed、passed_no_return 或 failed。"})
            return
        reason = str(body.get("reason") or "").strip()
        try:
            record = self.repository.get_receipt_record(receipt_id)
        except Exception as exc:
            self._send_json(handler, HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "message": f"回单详情查询失败：{exc}"})
            return
        if not record:
            self._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": "回单不存在。"})
            return

        operator = str((getattr(handler, "current_admin_user", None) or {}).get("username") or "")
        params = {
            "receipt_id": receipt_id,
            "platform": str(record.get("platform") or "").strip(),
            "direction": str(record.get("direction") or "").strip(),
            "result": result_value,
            "reason": reason,
            "waybill_no": str(record.get("waybill_no") or "").strip(),
            "receipt_no": str(record.get("receipt_no") or "").strip(),
            "return_waybill_no": str(record.get("return_waybill_no") or "").strip(),
        }
        audit_log_request = {
            key: params[key]
            for key in (
                "receipt_id",
                "platform",
                "direction",
                "result",
                "reason",
                "waybill_no",
                "receipt_no",
                "return_waybill_no",
            )
        }
        result = call_business(self, "receipts-audit", params,
            trusted_context=trusted_context, write=True,
            request_id=str(handler.headers.get("X-Browser-Request-UUID") or ""))
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        verified = result.get("ok") is True and data.get("verification", {}).get("verified") is True
        updated = None
        if verified:
            updated = self.repository.update_receipt_audit_status(receipt_id, str(data.get("audit_status") or ""))
        self.repository.record_receipt_audit_log(
            receipt_id=receipt_id, platform=params["platform"], direction=params["direction"],
            action="audit", result_status="success" if verified else "failed", operator=operator,
            request_summary=audit_log_request, response_status=str(result.get("error_code") or ""),
            message=str(data.get("message") or result.get("error") or "回单审核结果未核验。"),
        )
        self._send_json(handler, HTTPStatus.OK if verified else result.get("status") if result.get("status", 0) >= 400 else HTTPStatus.BAD_GATEWAY,
            {"ok": verified, "record": updated or {}, "data": data,
             "error_code": result.get("error_code"),
             "message": str(data.get("message") if verified else result.get("error") or "回单审核结果未核验。")})

    def _handle_receipt_attachment(
        self,
        handler: BaseHTTPRequestHandler,
        path: str,
        query: dict[str, list[str]] | None = None,
    ) -> None:
        attachment_id = self._parse_receipt_path_id(path, "/receipts/attachments/")
        if attachment_id is None:
            self._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": "附件不存在。"})
            return
        try:
            attachment = self.repository.get_receipt_attachment(attachment_id)
        except Exception as exc:
            self._send_json(handler, HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "message": f"附件查询失败：{exc}"})
            return
        if not attachment:
            self._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": "附件不存在。"})
            return
        target = self._resolve_receipt_attachment_target(
            attachment, trusted_context=self._receipt_attachment_context())
        if not target:
            self._send_json(
                handler,
                HTTPStatus.NOT_FOUND,
                {"ok": False, "message": "本地缓存缺失。", "source_url": str(attachment.get("source_url") or "")},
            )
            return
        with target.open("rb") as handle:
            payload = handle.read()
        content_type = self._receipt_image_mime_type(payload)
        if not content_type:
            self._send_json(
                handler,
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                {"ok": False, "message": "附件不是受支持的图片格式。"},
            )
            return
        extra_headers = {
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'",
        }
        if self._receipt_download_requested(query):
            filename = self._receipt_attachment_download_filename(attachment, target, content_type or "")
            extra_headers["Content-Disposition"] = self._content_disposition_attachment(filename)
        self._send_bytes(
            handler,
            HTTPStatus.OK,
            payload,
            content_type or "application/octet-stream",
            extra_headers=extra_headers,
        )

    def _handle_receipts_image_archive(self, handler: BaseHTTPRequestHandler, query: dict[str, list[str]]) -> None:
        if not self._receipt_query_requested(query):
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": "请先查询回单列表后再下载图片。"})
            return
        filters = self._receipt_filters_from_query(query)
        selected_ids = self._parse_receipt_archive_ids(query)
        if selected_ids is None:
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": "所选回单编号无效，请重新勾选后下载。"})
            return
        try:
            attachments = self.repository.list_receipt_image_attachments_for_filters(filters)
        except Exception as exc:
            self._send_json(handler, HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "message": f"回单图片查询失败：{exc}"})
            return
        if selected_ids:
            # Selection only narrows the current query; rows outside it are never added.
            attachments = [item for item in attachments if self._safe_receipt_record_id(item) in selected_ids]
        if not attachments:
            message = "所选回单没有可下载的图片。" if selected_ids else "当前查询列表没有可下载的回单图片。"
            self._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": message})
            return
        archive_buffer = io.BytesIO()
        used_names: set[str] = set()
        added = 0
        trusted_context = self._receipt_attachment_context()
        with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for attachment in attachments:
                target = self._resolve_receipt_attachment_target(attachment, trusted_context=trusted_context)
                if not target:
                    continue
                with target.open("rb") as handle:
                    content_type = self._receipt_image_mime_type(handle.read(16))
                if not content_type:
                    continue
                base_name = self._receipt_archive_entry_base_name(attachment)
                suffix = self._receipt_archive_entry_suffix(attachment, target, content_type or "")
                archive_name = self._unique_receipt_archive_entry_name(base_name, suffix, used_names)
                archive.write(target, archive_name)
                added += 1
        if added <= 0:
            self._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": "当前查询列表没有可下载的本地回单图片。"})
            return
        filename = self._receipt_archive_filename(filters)
        payload = archive_buffer.getvalue()
        self._send_bytes(
            handler,
            HTTPStatus.OK,
            payload,
            "application/zip",
            extra_headers={"Content-Disposition": self._content_disposition_attachment(filename)},
        )

    @staticmethod
    def _parse_receipt_archive_ids(query: dict[str, list[str]]) -> set[int] | None:
        """Return the checked receipt IDs, an empty set when none, or None when malformed."""
        raw = str((query or {}).get("receipt_ids", [""])[0] or "").strip()
        if not raw:
            return set()
        parts = raw.split(",")
        if len(parts) > 500 or not all(part.isdigit() and int(part) > 0 for part in parts):
            return None
        return {int(part) for part in parts}

    @staticmethod
    def _safe_receipt_record_id(attachment: dict[str, Any]) -> int:
        try:
            return int(attachment.get("record_id") or 0)
        except (TypeError, ValueError):
            return 0

    def _receipt_attachment_context(self) -> dict[str, Any] | None:
        # Uncached Yunda images are read by Agent with the admin's signed identity.
        principal = self._mysql_console_principal()
        return {"_console_principal": principal} if principal else None

    def _resolve_receipt_attachment_target(
        self,
        attachment: dict[str, Any],
        *,
        trusted_context: dict[str, Any] | None = None,
    ) -> Path | None:
        runtime_root = self.settings.runtime_dir.resolve()

        def resolve_local_path(local_path: str) -> Path | None:
            candidate = Path(str(local_path or "").replace("\\", "/"))
            if not str(candidate):
                return None
            target = candidate.resolve() if candidate.is_absolute() else (runtime_root / candidate).resolve()
            try:
                target.relative_to(runtime_root)
            except ValueError:
                return None
            return target if target.exists() and target.is_file() else None

        target = resolve_local_path(str(attachment.get("local_path") or "").strip())
        if target and self._is_receipt_attachment_image_file(target):
            return target
        local_path = self._cache_receipt_attachment_from_source(attachment, trusted_context=trusted_context)
        if not local_path:
            return None
        return resolve_local_path(local_path)

    def _receipt_archive_filename(self, filters: dict[str, Any]) -> str:
        date_from = str(filters.get("date_from") or "").strip()
        date_to = str(filters.get("date_to") or "").strip()
        if date_from and date_to:
            return f"receipt-images-{date_from}-{date_to}.zip"
        return "receipt-images.zip"

    def _receipt_archive_entry_base_name(self, attachment: dict[str, Any]) -> str:
        waybill_no = self._safe_receipt_archive_name_part(
            attachment.get("waybill_no") or attachment.get("receipt_no") or attachment.get("id") or "receipt"
        )
        remark_suffix = self._receipt_remark_suffix(attachment.get("receipt_raw_payload"))
        return f"{waybill_no}-{remark_suffix}" if remark_suffix else waybill_no

    def _receipt_archive_entry_suffix(self, attachment: dict[str, Any], target: Path, content_type: str) -> str:
        candidates = [
            target.suffix,
            Path(str(attachment.get("display_name") or "").replace("\\", "/")).suffix,
            Path(urlparse(str(attachment.get("source_url") or "")).path).suffix,
            mimetypes.guess_extension(str(content_type or "").split(";", 1)[0].strip()),
        ]
        for suffix in candidates:
            suffix_text = str(suffix or "").strip().lower()
            if suffix_text in {".gif", ".jpeg", ".jpg", ".png", ".webp"}:
                return suffix_text
        return ".bin"

    def _unique_receipt_archive_entry_name(self, base_name: str, suffix: str, used_names: set[str]) -> str:
        cleaned_base = self._safe_receipt_archive_name_part(base_name)
        cleaned_suffix = str(suffix or "").strip()
        if cleaned_suffix and not cleaned_suffix.startswith("."):
            cleaned_suffix = f".{cleaned_suffix}"
        candidate = f"{cleaned_base}{cleaned_suffix or '.bin'}"
        index = 2
        while candidate in used_names:
            candidate = f"{cleaned_base}-{index}{cleaned_suffix or '.bin'}"
            index += 1
        used_names.add(candidate)
        return candidate

    def _safe_receipt_archive_name_part(self, value: Any) -> str:
        cleaned = re.sub(r"[^0-9A-Za-z._-]+", "_", str(value or "").strip())
        return cleaned.strip("._-") or "receipt"

    def _receipt_remark_suffix(self, raw_payload: Any) -> str:
        for value in self._receipt_remark_values(raw_payload):
            match = RECEIPT_REMARK_TOKEN_RE.search(value)
            if match:
                return f"{match.group(1)[-3:]}-{match.group(2)}"
        return ""

    def _receipt_remark_values(self, raw_payload: Any) -> list[str]:
        values: list[str] = []

        def collect_scalars(item: Any) -> None:
            if isinstance(item, (str, int, float)):
                values.append(str(item))
                return
            if isinstance(item, dict):
                for value in item.values():
                    collect_scalars(value)
                return
            if isinstance(item, (list, tuple)):
                for value in item:
                    collect_scalars(value)

        def walk(item: Any) -> None:
            if isinstance(item, dict):
                for key, value in item.items():
                    key_text = str(key or "")
                    key_lower = key_text.lower()
                    is_remark_key = any(fragment in key_lower or fragment in key_text for fragment in RECEIPT_REMARK_KEY_FRAGMENTS)
                    if is_remark_key:
                        collect_scalars(value)
                    elif isinstance(value, (dict, list, tuple)):
                        walk(value)
                return
            if isinstance(item, (list, tuple)):
                for value in item:
                    walk(value)

        walk(raw_payload)
        return values

    def _receipt_download_requested(self, query: dict[str, list[str]] | None) -> bool:
        raw = str((query or {}).get("download", [""])[0] or "").strip().lower()
        return raw in {"1", "true", "yes", "download"}

    def _receipt_attachment_download_filename(
        self,
        attachment: dict[str, Any],
        target: Path,
        content_type: str,
    ) -> str:
        attachment_id = int(attachment.get("id") or 0)
        display_name = str(attachment.get("display_name") or "").strip()
        base_name = Path(display_name.replace("\\", "/")).name.strip() if display_name else ""
        fallback = f"receipt-{attachment_id or 'attachment'}"
        if not base_name:
            base_name = fallback
        suffix = Path(base_name).suffix
        if not suffix:
            suffix = target.suffix or mimetypes.guess_extension(content_type or "") or ""
            if suffix:
                base_name = f"{base_name}{suffix}"
        return base_name

    def _content_disposition_attachment(self, filename: str) -> str:
        cleaned = "".join("_" if ord(ch) < 32 or ch in {'"', "\\", "/", ":"} else ch for ch in str(filename or "receipt"))
        cleaned = cleaned.strip().strip(".") or "receipt"
        ascii_name = "".join(ch if 32 <= ord(ch) < 127 else "_" for ch in cleaned).strip() or "receipt"
        return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(cleaned.encode('utf-8'))}"

    def _cache_receipt_attachment_from_source(
        self,
        attachment: dict[str, Any],
        *,
        trusted_context: dict[str, Any] | None = None,
    ) -> str:
        source_url = self._normalize_receipt_attachment_source_url(attachment, str(attachment.get("source_url") or ""))
        if not source_url:
            return ""
        fetched = self._fetch_receipt_attachment_source(attachment, source_url, trusted_context=trusted_context)
        if not fetched:
            return ""
        payload, _upstream_content_type = fetched
        content_type = self._receipt_image_mime_type(payload)
        if not content_type:
            return ""
        digest = hashlib.sha256(payload).hexdigest()
        attachment_id = int(attachment.get("id") or 0)
        platform = str(attachment.get("platform") or "unknown").strip().lower() or "unknown"
        record_id = int(attachment.get("record_id") or 0)
        url_suffix = Path(urlparse(source_url).path).suffix.lower()
        ext = url_suffix if url_suffix in RECEIPT_IMAGE_SUFFIXES else ""
        if not ext:
            guessed = mimetypes.guess_extension(str(content_type or "").split(";", 1)[0].strip())
            ext = guessed if guessed in RECEIPT_IMAGE_SUFFIXES else ".bin"
        relative_path = Path("receipts") / platform / str(record_id or "unknown") / f"{attachment_id}_{digest[:12]}{ext}"
        target = (self.settings.runtime_dir / relative_path).resolve()
        runtime_root = self.settings.runtime_dir.resolve()
        try:
            target.relative_to(runtime_root)
        except ValueError:
            return ""
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        relpath = str(relative_path).replace("\\", "/")
        try:
            self.repository.update_receipt_attachment_cache(
                attachment_id,
                local_path=relpath,
                file_hash=digest,
                mime_type=content_type,
                file_size=len(payload),
            )
        except Exception:
            pass
        attachment["local_path"] = relpath
        attachment["file_hash"] = digest
        attachment["mime_type"] = content_type
        attachment["file_size"] = len(payload)
        return relpath

    @staticmethod
    def _receipt_image_mime_type(payload: bytes) -> str:
        return image_mime_type(payload)

    @classmethod
    def _looks_like_receipt_image(cls, payload: bytes) -> bool:
        return bool(cls._receipt_image_mime_type(payload))

    def _is_receipt_attachment_image_file(self, target: Path) -> bool:
        try:
            with target.open("rb") as handle:
                return self._looks_like_receipt_image(handle.read(16))
        except OSError:
            return False

    def _normalize_receipt_attachment_source_url(self, attachment: dict[str, Any], source_url: str) -> str:
        raw = html.unescape(str(source_url or "").strip()).replace("\\", "/")
        if not raw:
            return ""
        if raw.startswith("//"):
            raw = f"https:{raw}"
        platform = str(attachment.get("platform") or "").strip().lower()
        parsed = urlparse(raw)
        if platform == "ronghui":
            host_path = raw.lstrip("/")
            if any(host_path.lower().startswith(f"{host}/") for host in RONGHUI_DIRECT_ATTACHMENT_HOSTS):
                raw = f"https://{host_path}"
                parsed = urlparse(raw)
            elif "ronghuiwl.com" in str(parsed.netloc).lower():
                embedded_host_path = (parsed.path or "").lstrip("/")
                if any(embedded_host_path.lower().startswith(f"{host}/") for host in RONGHUI_DIRECT_ATTACHMENT_HOSTS):
                    raw = f"https://{embedded_host_path}"
                    if parsed.query:
                        raw = f"{raw}?{parsed.query}"
                    parsed = urlparse(raw)
        host = str(parsed.hostname or "").strip().lower()
        if host in RONGHUI_DIRECT_ATTACHMENT_HOSTS and parsed.scheme.lower() != "https":
            raw = parsed._replace(scheme="https").geturl()
        return raw

    def _fetch_direct_receipt_attachment(self, source_url: str) -> tuple[bytes, str] | None:
        # The allow-list and fetch are shared with the Agent share refresh.
        return fetch_public_receipt_image(source_url)

    def _fetch_receipt_attachment_source(
        self,
        attachment: dict[str, Any],
        source_url: str,
        *,
        trusted_context: dict[str, Any] | None = None,
    ) -> tuple[bytes, str] | None:
        source_url = self._normalize_receipt_attachment_source_url(attachment, source_url)
        if not source_url:
            return None
        direct_attachment = self._fetch_direct_receipt_attachment(source_url)
        if direct_attachment:
            return direct_attachment
        if str(attachment.get("platform") or "").strip().lower() == "yunda" and trusted_context:
            return self._fetch_yunda_receipt_attachment(source_url, trusted_context)
        # Authenticated third-party page fetches previously reused the active
        # original-page proxy.  That surface is disabled until it can run on an
        # origin isolated from the Console administrator session.  Public,
        # allow-listed image CDN URLs above remain available.
        return None

    def _fetch_yunda_receipt_attachment(
        self,
        source_url: str,
        trusted_context: dict[str, Any],
    ) -> tuple[bytes, str] | None:
        """Yunda images need the platform login, so only Agent may read them."""
        result = call_business(self, "receipt-attachment-image", {"source_url": source_url},
                               trusted_context=trusted_context, timeout_sec=60)
        data = result.get("data") if result.get("ok") else None
        if not isinstance(data, dict):
            return None
        try:
            payload = base64.b64decode(str(data.get("content_base64") or ""), validate=True)
        except (ValueError, TypeError):
            return None
        if not payload or len(payload) > RECEIPT_ATTACHMENT_MAX_BYTES:
            return None
        content_type = self._receipt_image_mime_type(payload)
        return (payload, content_type) if content_type else None

    def _query_receipts_live(self, filters: dict[str, Any], *, page: int, page_size: int,
                             trusted_context: dict[str, Any], request_id: str = "") -> dict[str, Any]:
        params = {key: filters[key] for key in ("platform", "direction", "date_from", "date_to", "q", "receipt_status", "date_type", "code_type", "audit_status", "photo_status") if key in filters}
        params.update({"page": page, "page_size": page_size})
        response = call_business(self, "receipts-query", params, trusted_context=trusted_context,
            request_id=request_id, timeout_sec=180)
        data = response.get("data")
        if not response.get("ok") or not isinstance(data, dict) or data.get("complete") is not True:
            raise ValueError(str(response.get("error") or "原平台回单未完整返回。"))
        rows = data.get("rows")
        if not isinstance(rows, list) or not isinstance(data.get("pagination"), dict):
            raise ValueError("原平台回单返回格式无效。")
        saved_rows = []
        for row in rows:
            saved = self.repository.upsert_receipt_record(row)
            if not isinstance(saved, dict) or not saved.get("id"):
                raise ValueError("本次回单无法保存查询索引。")
            for attachment in row.get("attachments") or []:
                self.repository.upsert_receipt_attachment({**attachment, "record_id": saved["id"]})
            if row.get("attachments"):
                saved = self.repository.get_receipt_record(saved["id"]) or saved
            saved_rows.append({**row, **saved})
        return {**data, "rows": saved_rows}

    def _handle_receipts_sync(self, handler: BaseHTTPRequestHandler) -> None:
        """The historical URL now queries a page; bulk archive remains separate."""
        trusted_context = self._control_plane_write_context(handler)
        if trusted_context is None:
            return
        body = self._parse_receipt_audit_body(handler)
        query = {str(key): [str(value)] for key, value in body.items()}
        filters = self._receipt_filters_from_query(query)
        if bool(filters.get("date_from")) != bool(filters.get("date_to")):
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": "请选择完整的更新时间范围。"})
            return
        try:
            data = self._query_receipts_live(filters, page=1,
                page_size=min(max(self._receipt_positive_int(query, "page_size", 50), 10), 100),
                trusted_context=trusted_context,
                request_id=str(handler.headers.get("X-Browser-Request-UUID") or ""))
        except (ValueError, TypeError) as exc:
            self._send_json(handler, HTTPStatus.BAD_GATEWAY, {"ok": False, "message": str(exc)})
            return
        self._send_json(handler, HTTPStatus.OK, {"ok": True, "data": data, "message": "回单查询完成。"})

    def _render_line_haul_contacts(self, handler: BaseHTTPRequestHandler, query: dict) -> None:
        def first_value(name: str, default: str = "") -> str:
            return str(query.get(name, [default])[0] or "").strip()

        def positive_int(name: str, default: int) -> int:
            try:
                return max(int(first_value(name, str(default))), 1)
            except ValueError:
                return default

        filters = {
            "q": first_value("q"),
        }
        page = positive_int("page", 1)
        page_size = min(max(positive_int("page_size", 50), 20), 100)
        has_search = bool(filters["q"])
        db_error = ""

        def empty_result() -> dict[str, Any]:
            return {
                "rows": [],
                "summary": {
                    "total": 0,
                    "active_count": 0,
                    "inactive_count": 0,
                },
                "pagination": {
                    "page": 1,
                    "page_size": page_size,
                    "total": 0,
                    "total_pages": 1,
                    "offset": 0,
                    "has_prev": False,
                    "has_next": False,
                },
            }

        if has_search:
            try:
                result = self.repository.search_line_haul_contacts_page(filters, page=page, page_size=page_size)
            except Exception as exc:
                result = empty_result()
                db_error = str(exc)
        else:
            result = empty_result()

        pagination = result["pagination"]
        base_query = {
            **{k: v for k, v in filters.items() if str(v)},
            "page_size": str(pagination["page_size"]),
        }
        current_query = dict(base_query)
        if has_search:
            current_query["page"] = str(pagination["page"])
        return_to = "/line-haul-contacts"
        if current_query:
            return_to += "?" + urlencode(current_query)
        prev_url = ""
        next_url = ""
        if pagination["has_prev"]:
            prev_url = "/line-haul-contacts?" + urlencode({**base_query, "page": pagination["page"] - 1})
        if pagination["has_next"]:
            next_url = "/line-haul-contacts?" + urlencode({**base_query, "page": pagination["page"] + 1})

        display_rows = self._line_haul_contact_display_rows(result["rows"])
        template = self.template_env.get_template("line_haul_contacts.html")
        body = template.render(
            app_title=self.settings.app_title,
            filters=filters,
            rows=display_rows,
            summary=result["summary"],
            pagination=pagination,
            prev_url=prev_url,
            next_url=next_url,
            return_to=return_to,
            has_search=has_search,
            db_error=db_error,
            message=query.get("message", [""])[0],
            message_kind=query.get("kind", ["info"])[0],
        )
        self._send_html(handler, body)

    @staticmethod
    def _line_haul_contact_display_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        display_rows: list[dict[str, Any]] = []
        index = 0
        while index < len(rows):
            company_name = str(rows[index].get("company_name", "") or "")
            group_end = index + 1
            while (
                group_end < len(rows)
                and str(rows[group_end].get("company_name", "") or "") == company_name
            ):
                group_end += 1
            group_size = group_end - index
            company_updated_at = max(
                (str(rows[row_index].get("updated_at", "") or "") for row_index in range(index, group_end)),
                default="",
            )
            for row_index in range(index, group_end):
                display_row = dict(rows[row_index])
                display_row["show_company"] = row_index == index
                display_row["company_rowspan"] = group_size if row_index == index else 0
                display_row["company_updated_at"] = company_updated_at
                display_rows.append(display_row)
            index = group_end
        return display_rows

    def _handle_waybill_print_data(self, handler: BaseHTTPRequestHandler, waybill_id: int, query: dict) -> None:
        source = str(query.get("source", [""])[0]).strip()
        if source not in {"manual", "ocr", "yunda", "ronghui"}:
            message = "请指定运单来源。" if not source else "运单来源无效。"
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": message})
            return
        try:
            waybill = self.repository.get_waybill(waybill_id, source=source)
        except Exception:
            self._send_json(handler, HTTPStatus.SERVICE_UNAVAILABLE, {
                "ok": False, "message": "运单读取失败，请稍后重试。",
            })
            return
        if not waybill:
            self._send_json(handler, HTTPStatus.NOT_FOUND, {"ok": False, "message": "运单不存在。"})
            return
        # The entry frame prints the Boyi label it just saved (label=boyi).
        boyi_label = str(query.get("label", [""])[0]) == "boyi" and source == "manual"
        try:
            binding = None if boyi_label else platform_print_binding(
                waybill, self.repository.get_waybill_by_no, source=source, waybill_id=waybill_id)
        except LookupError as exc:
            self._send_json(handler, HTTPStatus.CONFLICT, {"ok": False, "message": str(exc)})
            return
        except Exception:
            self._send_json(handler, HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "message": "运单读取失败，请稍后重试。"})
            return
        if binding is not None:
            self._send_platform_label(handler, *binding)
            return
        try:
            print_data = build_waybill_print_data(waybill)
        except ValueError:
            self._send_json(handler, HTTPStatus.CONFLICT, {
                "ok": False, "message": "运单号缺失，无法打开打印预览。",
            })
            return
        self._send_json(handler, HTTPStatus.OK, {"ok": True, "waybill": print_data})

    def _send_platform_label(self, handler: BaseHTTPRequestHandler, target: dict[str, str], print_ref: str) -> None:
        """Read the original-site label live through Agent; nothing is cached or stored."""
        context = self._receipt_attachment_context()
        if context is None:
            self._send_json(handler, HTTPStatus.FORBIDDEN, {"ok": False, "message": "打印原站面单需要真实管理员会话。"})
            return
        result = call_business(self, "platform-waybill-print", dict(target), trusted_context=context, timeout_sec=60)
        data = result.get("data") if result.get("ok") else None
        calls = data.get("calls") if isinstance(data, dict) else None
        if (not isinstance(calls, list) or data.get("platform") != target["platform"]
                or data.get("waybill_no") != target["waybill_no"]):
            self._send_json(handler, HTTPStatus.BAD_GATEWAY, {"ok": False, "message": str(
                result.get("error") or "原站面单读取失败，请稍后重试。")})
            return
        self._send_json(handler, HTTPStatus.OK, {"ok": True, "platform_label": {
            "platform": target["platform"], "platform_name": PLATFORM_LABEL_SOURCES[target["platform"]],
            "waybill_no": target["waybill_no"], "calls": calls, "print_ref": print_ref}})

    def _handle_waybill_platform_print_log(self, handler: BaseHTTPRequestHandler, waybill_id: int, query: dict) -> None:
        """After a real print from the preview, record it on the platform as the original page does."""
        trusted_context = self._control_plane_write_context(handler)
        if trusted_context is None:
            return
        source = str(query.get("source", [""])[0]).strip()
        body = self._parse_json_body(handler)
        request_id = self._normalize_browser_request_uuid(handler.headers.get("X-Browser-Request-UUID"))
        print_ref = body.get("print_ref")
        if (source not in {"manual", "yunda", "ronghui"} or not request_id or body.get("request_id") != request_id
                or set(body) != {"request_id", "print_ref"} or not isinstance(print_ref, str)
                or not re.fullmatch(r"[a-f0-9]{64}", print_ref)):
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": "打印记录请求无效，原站打印次数未记录。"})
            return
        try:
            waybill = self.repository.get_waybill(waybill_id, source=source)
            binding = platform_print_binding(
                waybill, self.repository.get_waybill_by_no, source=source, waybill_id=waybill_id) if waybill else None
        except LookupError as exc:
            self._send_json(handler, HTTPStatus.CONFLICT, {"ok": False, "message": str(exc)})
            return
        except Exception:
            self._send_json(handler, HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "message": "运单读取失败，原站打印次数未记录。"})
            return
        if binding is None or binding[1] != print_ref:
            self._send_json(handler, HTTPStatus.CONFLICT, {
                "ok": False, "message": "运单或平台绑定已变化，未登记打印次数。请核对已打印的面单，勿重复打印。",
            })
            return
        target, _ = binding
        result = call_business(self, "platform-waybill-print-log", dict(target), trusted_context=trusted_context,
                               request_id=request_id, timeout_sec=60, write=True)
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        verified = result.get("ok") is True and data.get("verified") is True
        self._send_json(handler, HTTPStatus.OK if verified or data.get("submitted") else HTTPStatus.BAD_GATEWAY, {
            "ok": verified, "submitted": data.get("submitted") is True,
            "message": str(data.get("message") or result.get("error") or "原站打印次数未能记录。")})

    @staticmethod
    def _first_tracking_text(row: dict[str, Any], *keys: str) -> str:
        for key in keys:
            value = row.get(key)
            if value is not None and str(value).strip():
                return str(value).strip()
        return ""

    @classmethod
    def _normalize_tracking_payload(cls, data: dict[str, Any]) -> dict[str, Any]:
        return data

    @staticmethod
    def _tracking_provider(value: Any) -> str:
        """Platform of a linked waybill number; empty lets the Agent infer it."""
        provider = str(value or "").strip().lower()
        return provider if provider in {"ronghui", "yunda", "zhuanxian", "best"} else ""

    def _handle_tracking_query(self, handler: BaseHTTPRequestHandler) -> None:
        trusted_context = self._control_plane_write_context(handler)
        if trusted_context is None:
            return
        content_length = int(handler.headers.get("Content-Length", 0))
        raw = handler.rfile.read(content_length) if content_length else b""
        try:
            body = json.loads(raw) if raw else {}
        except Exception:
            body = {}
        tracking_number = str(body.get("tracking_number", "")).strip()
        if not tracking_number:
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"error": "请输入运单号"})
            return
        provider = self._tracking_provider(body.get("provider"))
        # The tracking page asks for routes first with `decrypt_masked: false`,
        # so a refused customer decryption never hides the routes.
        params = {"tracking_number": tracking_number, "decrypt_masked": body.get("decrypt_masked") is not False}
        if provider:
            params["provider"] = provider

        result = call_business(self, "tracking_query", params,
            trusted_context=trusted_context, timeout_sec=180)
        if not result.get("ok"):
            error = result.get("error")
            message = "单号查询服务暂时不可用，请稍后重试。"
            if isinstance(error, dict):
                message = str(error.get("error") or error.get("message") or message)
            elif error:
                message = str(error)
            self._send_json(handler, HTTPStatus.BAD_GATEWAY, {"error": message})
            return

        data = result.get("data")
        if not isinstance(data, dict):
            self._send_json(handler, HTTPStatus.BAD_GATEWAY, {"error": "单号查询服务返回格式异常。"})
            return
        if data.get("ok") is False and data.get("error"):
            self._send_json(
                handler,
                HTTPStatus.BAD_GATEWAY,
                {"error": str(data.get("error") or data.get("message") or "单号查询失败。")},
            )
            return
        if isinstance(data.get("data"), dict) and data.get("type") is None:
            data = data["data"]
        if data.get("ok") is False or data.get("error"):
            self._send_json(
                handler,
                HTTPStatus.BAD_GATEWAY,
                {"error": str(data.get("error") or data.get("message") or "单号查询失败。")},
            )
            return
        data = self._normalize_tracking_payload(data)
        self._send_json(handler, HTTPStatus.OK, data)
