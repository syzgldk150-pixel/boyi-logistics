"""Console application services grouped by business responsibility."""

import uuid
from concurrent.futures import ThreadPoolExecutor

from console.app_support import *  # noqa: F403
from console.services.business_calls import call_business


def _attachment_descriptors(value: Any) -> list[dict[str, Any]]:
    """Attachments returned by /customer-service/problems/attachments/upload, closed to their known keys;
    the Agent checks platform, count and path again (shared/original_page_attachments.py)."""
    items = value if isinstance(value, list) else []
    result = []
    for item in items[:20]:
        if not isinstance(item, dict):
            continue
        clean: dict[str, Any] = {key: str(item.get(key) or "").strip()
                                 for key in ("platform", "file_name", "file_ext", "file_path", "old_name", "new_name")}
        try:
            clean["file_size_kb"] = max(0, int(item.get("file_size_kb") or 0))
        except (TypeError, ValueError):
            clean["file_size_kb"] = 0
        result.append({key: value for key, value in clean.items() if value != ""})
    return result

class CustomerServiceMixin:
    @staticmethod
    def _customer_service_login_account(account: dict[str, Any]) -> str:
        credentials = account.get("credentials") if isinstance(account.get("credentials"), dict) else {}
        status = account.get("status") if isinstance(account.get("status"), dict) else {}
        for source in (account, credentials, status):
            for key in (
                "login_account",
                "login_username",
                "username",
                "user_name",
                "account_no",
                "account",
                "user_id",
            ):
                value = str(source.get(key) or "").strip()
                if value:
                    return value
        return ""

    def _customer_service_public_accounts(self, accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        public_accounts: list[dict[str, Any]] = []
        for item in accounts or []:
            if not isinstance(item, dict):
                continue
            system = str(item.get("system") or "").strip().lower()
            if system == "price":
                system = "ronghui"
            if system not in CUSTOMER_SERVICE_ALLOWED_ACCOUNT_SYSTEMS:
                continue
            account_id = str(item.get("account_id") or item.get("id") or "").strip()
            if not account_id:
                continue
            status = item.get("status") if isinstance(item.get("status"), dict) else {}
            public_accounts.append(
                {
                    "account_id": account_id,
                    "name": str(item.get("name") or account_id).strip(),
                    "login_account": self._customer_service_login_account(item),
                    "system": system,
                    "system_label": str(
                        item.get("system_label")
                        or AUTOMATION_ACCOUNT_SYSTEM_LABELS.get(system, system)
                    ),
                    "account_purpose": str(item.get("account_purpose") or "").strip(),
                    "status_label": str(item.get("status_label") or status.get("label") or "").strip(),
                    "status_tone": str(item.get("status_tone") or status.get("status_tone") or "").strip(),
                    "status_note": str(item.get("status_note") or status.get("status_note") or "").strip(),
                    "session_capable": bool(item.get("session_capable")),
                    "has_saved_credentials": bool(item.get("has_saved_credentials") or status.get("has_saved_credentials")),
                    "credentials_label": str(item.get("credentials_label") or "").strip(),
                    "credentials_tone": str(item.get("credentials_tone") or "").strip(),
                }
            )
        return public_accounts

    def _customer_service_account_maps(self, *, force: bool = False) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], str]:
        accounts, warning = self._fetch_automation_accounts(force=force, prefer_cached=not force)
        public_accounts = self._customer_service_public_accounts(accounts)
        return public_accounts, {item["account_id"]: item for item in public_accounts}, warning

    @staticmethod
    def _customer_service_list(value: Any) -> list[str]:
        values = value if isinstance(value, list) else []
        normalized: list[str] = []
        for item in values:
            text = str(item or "").strip()
            if text and text not in normalized:
                normalized.append(text)
        return normalized

    @staticmethod
    def _customer_service_poll_interval(value: Any) -> int:
        try:
            parsed = int(float(value))
        except (TypeError, ValueError):
            parsed = int(CUSTOMER_SERVICE_DEFAULT_SETTINGS["poll_interval_sec"])
        return min(max(parsed, 15), 600)

    def _sanitize_customer_service_settings(
        self,
        raw_settings: dict[str, Any] | None,
        account_map: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        raw = raw_settings if isinstance(raw_settings, dict) else {}
        allowed_by_system = {
            "ronghui": [item_id for item_id, item in account_map.items() if item.get("system") == "ronghui"],
            "yunda": [item_id for item_id, item in account_map.items() if item.get("system") == "yunda"],
        }

        def keep_ids(key: str, system: str) -> list[str]:
            selected = self._customer_service_list(raw.get(key))
            allowed = set(allowed_by_system.get(system) or [])
            return [item for item in selected if item in allowed]

        return {
            "ronghui_account_ids": keep_ids("ronghui_account_ids", "ronghui"),
            "yunda_account_ids": keep_ids("yunda_account_ids", "yunda"),
            "poll_interval_sec": self._customer_service_poll_interval(raw.get("poll_interval_sec")),
        }

    def _customer_service_settings(self, account_map: dict[str, dict[str, Any]]) -> dict[str, Any]:
        try:
            row = self.repository.get_workflow_resource(CUSTOMER_SERVICE_RESOURCE_KEY)
        except Exception:
            row = None
        config = row.get("config") if isinstance(row, dict) and isinstance(row.get("config"), dict) else {}
        merged = {**CUSTOMER_SERVICE_DEFAULT_SETTINGS, **config}
        return self._sanitize_customer_service_settings(merged, account_map)

    @staticmethod
    def _customer_service_clean_text(value: Any) -> str:
        return customer_problem_clean_text(value)

    @classmethod
    def _customer_service_problem_field(cls, row: dict[str, Any], keys: tuple[str, ...]) -> str:
        del cls
        return customer_problem_field(row, keys)

    @classmethod
    def _customer_service_should_include_problem_row(cls, row: dict[str, Any]) -> bool:
        del cls
        return legacy_customer_problem_included(
            row,
            account_login=customer_problem_clean_text(row.get("account_login")),
        )

    def _render_customer_service(self, handler: BaseHTTPRequestHandler, query: dict) -> None:
        from shared.data_sources import DataSourceRepository

        accounts, module_sources, warning = [], [], ""
        try:
            with self.repository.connect() as connection:
                source_rows = DataSourceRepository(connection).list_sources("customer_service")
                module_sources = [{key: source[key] for key in ("source_id", "display_name", "status")}
                    for source in source_rows]
                with connection.cursor() as cursor:
                    cursor.execute("""SELECT a.account_id,a.provider,s.display_name,s.status
                        FROM module_data_source_accounts a JOIN module_data_sources s ON s.source_id=a.source_id
                        WHERE a.module='customer_service' ORDER BY a.provider,a.account_id""")
                    accounts = [{"account_id": row["account_id"], "system": row["provider"],
                        "name": row["display_name"], "status_label": "历史来源" if row["status"] == "history_only" else "已发布来源",
                        "system_label": AUTOMATION_ACCOUNT_SYSTEM_LABELS.get(row["provider"], row["provider"])}
                        for row in cursor.fetchall()]
        except Exception:
            warning = "本地来源暂不可用，请查看数据源状态。"
        account_map = {row["account_id"]: row for row in accounts}
        settings = self._customer_service_settings(account_map)
        template = self.template_env.get_template("customer_service.html")
        body = template.render(
            app_title=self.settings.app_title,
            accounts=accounts,
            settings=settings,
            account_warning=warning,
            module_sources=module_sources,
            open_problem=str((query.get("open") or [""])[0] or "")[:340],
            prefill_q=str((query.get("q") or [""])[0] or "")[:100],
            message=query.get("message", [""])[0],
            message_kind=query.get("kind", ["info"])[0],
        )
        self._send_html(handler, body)

    def _handle_customer_service_problem_settings_get(self, handler: BaseHTTPRequestHandler) -> None:
        accounts, account_map, warning = self._customer_service_account_maps(force=False)
        settings = self._customer_service_settings(account_map)
        self._send_json(
            handler,
            HTTPStatus.OK,
            {
                "ok": not bool(warning),
                "message": warning,
                "settings": settings,
                "accounts": accounts,
            },
        )

    def _handle_customer_service_problem_settings_post(self, handler: BaseHTTPRequestHandler) -> None:
        body = self._parse_json_body(handler)
        accounts, account_map, warning = self._customer_service_account_maps(force=False)
        if warning:
            self._send_json(handler, HTTPStatus.BAD_GATEWAY, {"ok": False, "message": warning})
            return
        settings = self._sanitize_customer_service_settings(body, account_map)
        try:
            self.repository.upsert_workflow_resource(
                CUSTOMER_SERVICE_RESOURCE_KEY,
                settings,
                source="customer_service",
            )
        except Exception as exc:
            self._send_json(
                handler,
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"ok": False, "message": f"客服问题件设置保存失败：{exc}"},
            )
            return
        self._send_json(handler, HTTPStatus.OK, {"ok": True, "settings": settings, "accounts": accounts})

    def _customer_service_selected_accounts(
        self,
        body: dict[str, Any],
        account_map: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        platforms = {
            str(item or "").strip().lower()
            for item in (body.get("platforms") if isinstance(body.get("platforms"), list) else [])
            if str(item or "").strip()
        }
        platforms = platforms or set(CUSTOMER_SERVICE_ALLOWED_ACCOUNT_SYSTEMS)
        raw_account_ids = self._customer_service_list(body.get("account_ids"))
        if not raw_account_ids:
            settings = self._customer_service_settings(account_map)
            raw_account_ids = [
                *settings.get("ronghui_account_ids", []),
                *settings.get("yunda_account_ids", []),
            ]
        selected: list[dict[str, Any]] = []
        for account_id in raw_account_ids:
            account = account_map.get(account_id)
            if not account:
                continue
            if account.get("system") not in platforms:
                continue
            selected.append(account)
        return selected

    def _customer_service_agent_payload(self, account: dict[str, Any], action: str, body: dict[str, Any]) -> dict[str, Any]:
        return {
            "platform": account["system"],
            "account_id": account["account_id"],
            "account_label": account.get("name") or account["account_id"],
            "account_login": account.get("login_account") or "",
            "action": action,
            "filters": body.get("filters") if isinstance(body.get("filters"), dict) else {},
            "item": body.get("item") if isinstance(body.get("item"), dict) else {},
            "payload": body.get("payload") if isinstance(body.get("payload"), dict) else {},
        }

    def _call_customer_service_problem_agent(
        self,
        payload: dict[str, Any],
        *,
        trusted_context: dict[str, Any],
        browser_request_uuid: str,
        timeout_sec: int = 120,
    ) -> dict[str, Any]:
        normalized_uuid = self._normalize_browser_request_uuid(browser_request_uuid)
        actor = trusted_context.get("actor") if isinstance(trusted_context, dict) else None
        actor_id = str(actor.get("actor_id") or "").strip() if isinstance(actor, dict) else ""
        if not normalized_uuid or not actor_id:
            return {
                "ok": False,
                "status": HTTPStatus.BAD_REQUEST,
                "error_code": "TRUSTED_READ_COMMAND_REQUIRED",
                "error": "缺少真实管理员身份或稳定请求标识，查询命令未提交。",
            }
        action = str(payload.get("action") or "query").strip().lower()
        account_id = str(payload.get("account_id") or "").strip()
        child_uuid = uuid.uuid5(
            uuid.UUID(normalized_uuid),
            f"customer_service_problem_{action}:{account_id}",
        )
        arguments = {key: payload[key] for key in ("platform", "account_id", "account_label") if key in payload}
        if action == "query":
            filters = payload.get("filters") if isinstance(payload.get("filters"), dict) else {}
            arguments.update({key: filters[key] for key in ("direction", "q", "waybill_no", "date_from", "date_to", "page", "rows", "page_size") if key in filters})
            arguments["direction"] = payload.get("direction") or arguments.get("direction")
        elif action == "detail":
            item = payload.get("item") if isinstance(payload.get("item"), dict) else {}
            arguments.update({key: item[key] for key in ("external_id", "source_direction", "waybill_no", "status") if key in item})
        elif action == "fetch_attachment":
            arguments["source_url"] = (payload.get("payload") or {}).get("source_url")
        return call_business(self, "customer-service-" + action.replace("_", "-"), arguments,
            trusted_context=trusted_context, request_id=str(child_uuid), timeout_sec=timeout_sec)

    @staticmethod
    def _customer_service_command_arguments(
        account: dict[str, Any],
        action: str,
        body: dict[str, Any],
    ) -> dict[str, Any]:
        """Build the closed input contract for one governed write tool."""

        item = body.get("item") if isinstance(body.get("item"), dict) else {}
        payload = body.get("payload") if isinstance(body.get("payload"), dict) else {}
        arguments: dict[str, Any] = {
            "platform": str(account.get("system") or "").strip().lower(),
            "account_id": str(account.get("account_id") or "").strip(),
            "account_label": str(
                account.get("name") or account.get("account_id") or ""
            ).strip(),
        }
        if action == "mark_read":
            arguments["external_id"] = str(
                item.get("external_id") or body.get("external_id") or ""
            ).strip()
        elif action == "reply":
            # The original page's reply form (2026-11-27, rules in shared/problem_reply_rules.py); the
            # Agent re-reads the problem and checks every field before writing.
            drivers = payload.get("drivers") if isinstance(payload.get("drivers"), list) else []
            arguments.update(
                {
                    "external_id": str(item.get("external_id") or "").strip(),
                    "source_direction": str(item.get("source_direction") or "").strip(),
                    "waybill_no": str(item.get("waybill_no") or "").strip(),
                    "status": str(item.get("status") or "").strip(),
                    "registered_at": str(item.get("registered_at") or "").strip()[:32],
                    "reply_text": str(payload.get("reply_text") or "").strip(),
                    "prob_status": str(payload.get("prob_status") or "").strip(),
                    "old_prob_status": str(payload.get("old_prob_status") or "").strip(),
                    "review_entry_status": str(payload.get("review_entry_status") or "").strip(),
                    "pick_type": str(payload.get("pick_type") or "").strip(),
                    "pickup_day": str(payload.get("pickup_day") or "").strip(),
                    "pickup_hour": str(payload.get("pickup_hour") or "").strip(),
                    "return_opinion": str(payload.get("return_opinion") or "").strip(),
                    "drivers": [
                        {key: str(driver.get(key) or "").strip() for key in ("name", "phone", "idCard", "plate", "count")}
                        for driver in drivers[:5] if isinstance(driver, dict)
                    ],
                    "attachments": _attachment_descriptors(payload.get("attachments")),
                }
            )
            arguments = {key: value for key, value in arguments.items() if value not in ("", [])}
        elif action == "publish":
            if arguments["platform"] == "yunda":
                site_ids = payload.get("site_id")
                arguments["payload"] = {
                    "ship_no": str(payload.get("ship_no") or "").strip(),
                    "classes_type": str(payload.get("classes_type") or "").strip(),
                    "prob_text": str(payload.get("prob_text") or "").strip(),
                    "site_id": [
                        str(value).strip()
                        for value in (site_ids if isinstance(site_ids, list) else [])
                        if str(value).strip()
                    ],
                }
            else:
                arguments["payload"] = {
                    key: str(payload.get(key) or "").strip()
                    for key in (
                        "bill_code",
                        "problem_type",
                        "owner_problem_type",
                        "notice_site_code",
                        "notice_site",
                        "problem_cause",
                    )
                }
        return arguments

    @staticmethod
    def _customer_service_entity_refs(
        arguments: dict[str, Any],
    ) -> list[dict[str, Any]]:
        refs: list[dict[str, Any]] = []
        external_id = str(arguments.get("external_id") or "").strip()
        waybill_no = str(arguments.get("waybill_no") or "").strip()
        platform = str(arguments.get("platform") or "").strip()
        if external_id:
            refs.append(
                {
                    "entity_type": "customer_service_problem",
                    "entity_id": external_id,
                    "source_system": platform,
                    "relation_type": "subject",
                    "metadata": {},
                }
            )
        if waybill_no:
            refs.append(
                {
                    "entity_type": "waybill",
                    "entity_id": waybill_no,
                    "source_system": platform,
                    "relation_type": "related",
                    "metadata": {},
                }
            )
        return refs

    @staticmethod
    def _unwrap_customer_service_agent_result(result: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        if not result.get("ok"):
            error = result.get("error")
            if isinstance(error, dict):
                return None, str(error.get("error") or error.get("message") or error)
            return None, str(error or "智能服务调用失败。")
        data = result.get("data")
        if not isinstance(data, dict):
            return None, "智能服务返回了无效数据。"
        if isinstance(data.get("data"), dict):
            nested = data["data"]
            if (
                "rows" in nested
                or "result" in nested
                or "details" in nested
                or "body_base64" in nested
                or "content_type" in nested
                or nested.get("ok") is False
            ):
                data = nested
        if data.get("ok") is False:
            return data, str(data.get("message") or data.get("error") or "问题件接口调用失败。")
        return data, ""

    def _handle_customer_service_problem_query(self, handler: BaseHTTPRequestHandler) -> None:
        if self._control_plane_write_context(handler) is None:
            return
        from shared.customer_service_repository import CustomerServiceRepository
        from shared.data_sources import DataSourceError

        body = self._parse_json_body(handler)
        filters = body.get("filters") if isinstance(body.get("filters"), dict) else {}
        source_ids = body.get("source_ids", [])
        account_ids = body.get("account_ids", [])
        if not isinstance(source_ids, list) or not isinstance(account_ids, list):
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": "来源筛选格式无效。"})
            return
        try:
            with self.repository.connect() as connection:
                result = CustomerServiceRepository(connection).query(
                    source_ids=source_ids, account_ids=account_ids,
                    direction=str(filters.get("direction") or ""),
                    keyword=str(filters.get("q") or ""),
                    start_date=str(filters.get("date_from") or ""),
                    end_date=str(filters.get("date_to") or ""),
                    limit=int(filters.get("rows", 200)),
                    offset=(int(filters.get("page", 1)) - 1) * int(filters.get("rows", 200)),
                )
        except (DataSourceError, ValueError) as exc:
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": str(exc), "rows": []})
            return
        except Exception:
            self._send_json(handler, HTTPStatus.SERVICE_UNAVAILABLE,
                {"ok": False, "message": "本地已发布数据暂不可用。", "rows": [], "error_code": "CUSTOMER_LOCAL_DATA_UNAVAILABLE"})
            return
        self._send_json(handler, HTTPStatus.OK, result)

    def _handle_customer_service_problem_live_query(self, handler: BaseHTTPRequestHandler) -> None:
        """Return current platform results for explicitly selected accounts."""
        trusted_context = self._control_plane_write_context(handler)
        if trusted_context is None:
            return
        body = self._parse_json_body(handler)
        account_ids = body.get("account_ids")
        if (not isinstance(account_ids, list) or not account_ids
                or any(not isinstance(value, str) or not value for value in account_ids)
                or len(set(account_ids)) != len(account_ids)):
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": "请选择明确且不重复的业务账号。"})
            return
        _accounts, account_map, warning = self._customer_service_account_maps(force=False)
        if warning or any(account_id not in account_map for account_id in account_ids):
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": warning or "所选业务账号不可用。"})
            return
        request_id = str(handler.headers.get("X-Browser-Request-UUID") or "")
        if not self._normalize_browser_request_uuid(request_id):
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": "缺少有效请求标识。"})
            return

        def query_account(account_id: str) -> tuple[str, dict[str, Any] | None, str]:
            account = account_map[account_id]
            payload = self._customer_service_agent_payload(account, "query", body)
            result = self._call_customer_service_problem_agent(payload, trusted_context=trusted_context,
                browser_request_uuid=request_id, timeout_sec=120)
            data, error = self._unwrap_customer_service_agent_result(result)
            if not error and (not isinstance(data, dict) or not isinstance(data.get("rows"), list)):
                error = "原平台未返回有效问题件列表。"
            return account_id, data, error

        with ThreadPoolExecutor(max_workers=min(len(account_ids), 4)) as executor:
            results = list(executor.map(query_account, account_ids))
        rows, errors, sources = [], [], []
        for account_id, data, error in results:
            if error:
                errors.append({"account_id": account_id, "message": error})
                continue
            rows.extend(data["rows"])
            sources.append({"account_id": account_id, "total": data.get("total"), "returned": len(data["rows"])})
        self._attach_customer_service_source_ids(rows)
        self._send_json(handler, HTTPStatus.OK, {"ok": not errors, "rows": rows, "errors": errors,
            "sources": sources, "source": "live_platform"})

    def _attach_customer_service_source_ids(self, rows: list[Any]) -> None:
        """Give live rows their collector source so AI status/suggestions can find the published record.

        The (module, provider, account_id) key is unique; a row without a mapping keeps no source_id.
        """
        if not rows:
            return
        try:
            with self.repository.connect() as connection, connection.cursor() as cursor:
                cursor.execute("SELECT provider, account_id, source_id FROM module_data_source_accounts"
                               " WHERE module='customer_service'")
                mapping = {(row["provider"], row["account_id"]): row["source_id"] for row in cursor.fetchall()}
        except Exception:
            LOGGER.warning("Customer service source mapping unavailable for live rows")
            return
        for row in rows:
            if isinstance(row, dict) and not row.get("source_id"):
                source_id = mapping.get((str(row.get("platform") or ""), str(row.get("account_id") or "")))
                if source_id:
                    row["source_id"] = source_id

    def _resolve_customer_service_action_account(
        self,
        body: dict[str, Any],
        account_map: dict[str, dict[str, Any]],
    ) -> tuple[dict[str, Any] | None, str]:
        account_id = str(body.get("account_id") or (body.get("item") or {}).get("account_id") or "").strip()
        platform = str(body.get("platform") or (body.get("item") or {}).get("platform") or "").strip().lower()
        account = account_map.get(account_id)
        if not account:
            return None, "问题件处理必须带回原账号 account_id。"
        if platform and account.get("system") != platform:
            return None, "问题件平台与账号不一致，已停止提交。"
        return account, ""

    def _handle_customer_service_problem_agent_action(self, handler: BaseHTTPRequestHandler, action: str) -> None:
        trusted_context = self._control_plane_write_context(handler)
        if trusted_context is None:
            return
        body = self._parse_json_body(handler)
        _accounts, account_map, warning = self._customer_service_account_maps(force=False)
        if warning:
            self._send_json(handler, HTTPStatus.BAD_GATEWAY, {"ok": False, "message": warning})
            return
        account, error = self._resolve_customer_service_action_account(body, account_map)
        if error or not account:
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": error})
            return
        if action != "detail":
            tool_name = {
                "mark_read": "customer_service_problem_mark_read",
                "reply": "customer_service_problem_reply",
                "publish": "customer_service_problem_publish",
            }.get(action, "")
            if not tool_name:
                self._send_json(
                    handler,
                    HTTPStatus.BAD_REQUEST,
                    {
                        "ok": False,
                        "error_code": "UNSUPPORTED_CUSTOMER_SERVICE_ACTION",
                        "message": "该客服写操作未开放。",
                    },
                )
                return
            arguments = self._customer_service_command_arguments(account, action, body)
            result = call_business(self, "customer-service-" + action.replace("_", "-"), arguments,
                trusted_context=trusted_context, write=True,
                request_id=str(handler.headers.get("X-Browser-Request-UUID") or ""))
            if not result.get("ok"):
                self._send_json(handler, result.get("status") if result.get("status", 0) >= 400 else HTTPStatus.BAD_GATEWAY, {"ok": False,
                    "error_code": result.get("error_code"), "message": str(result.get("error") or "客服操作失败。")})
                return
            response = {"ok": True, **(result.get("data") or {})}
            if action == "reply":
                response["ai_case"] = self._record_customer_service_ai_case(handler, trusted_context, body, arguments)
            self._send_json(handler, HTTPStatus.OK, response)
            return
        payload = self._customer_service_agent_payload(account, action, body)
        result = self._call_customer_service_problem_agent(
            payload,
            trusted_context=trusted_context,
            browser_request_uuid=str(
                handler.headers.get("X-Browser-Request-UUID") or ""
            ),
            timeout_sec=180,
        )
        data, error = self._unwrap_customer_service_agent_result(result)
        if error:
            self._send_json(handler, HTTPStatus.BAD_GATEWAY, {"ok": False, "message": error, "agent": data or {}})
            return
        self._send_json(handler, HTTPStatus.OK, data or {"ok": True})

    def _handle_original_page_action(self, handler: BaseHTTPRequestHandler, action: str) -> None:
        """原页处理动作（工单、投诉、问题件转发等）：只转发平台、业务账号、按钮与对话框内容，账号由服务器核对，
        规则、重新读取、写入与回读都在 Agent（shared/original_page_actions.py）。"""
        trusted_context = self._control_plane_write_context(handler)
        if trusted_context is None:
            return
        body = self._parse_json_body(handler)
        _accounts, account_map, warning = self._customer_service_account_maps(force=False)
        if warning:
            self._send_json(handler, HTTPStatus.BAD_GATEWAY, {"ok": False, "message": warning})
            return
        account, error = self._resolve_customer_service_action_account(body, account_map)
        if error or not account:
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": error or "请选择业务账号。"})
            return
        item = body.get("item") if isinstance(body.get("item"), dict) else {}
        payload = body.get("payload") if isinstance(body.get("payload"), dict) else {}
        arguments = {
            "platform": str(account.get("system") or "").strip().lower(),
            "account_id": str(account.get("account_id") or "").strip(),
            "account_label": str(account.get("name") or account.get("account_id") or "").strip(),
            "kind": str(body.get("kind") or "").strip(),
            "operation": str(body.get("operation") or "").strip(),
            "item": {str(key): value for key, value in list(item.items())[:40]
                     if isinstance(value, (str, int, float, bool)) or value is None},
            "payload": {str(key): value for key, value in list(payload.items())[:40]},
        }
        if "attachments" in payload:
            arguments["payload"]["attachments"] = _attachment_descriptors(payload.get("attachments"))
        write = action == "process"
        result = call_business(self, f"customer-service-{action}", arguments, trusted_context=trusted_context,
                               write=write, request_id=str(handler.headers.get("X-Browser-Request-UUID") or ""))
        if not result.get("ok"):
            status = result.get("status") if isinstance(result.get("status"), int) and result.get("status", 0) >= 400 else HTTPStatus.BAD_GATEWAY
            self._send_json(handler, status, {"ok": False, "error_code": result.get("error_code"),
                                              "message": str(result.get("error") or "处理失败。")})
            return
        self._send_json(handler, HTTPStatus.OK, {"ok": True, **(result.get("data") or {})})

    def _customer_service_ai_item(self, value: Any) -> Any:
        """An item for the AI case library, with its collector source filled in when missing.

        The message center (2026-12-02) sends platform/account/external id like a live row; the
        same (provider, account) mapping as the customer-service list gives it the source_id.
        """
        if not isinstance(value, dict) or value.get("source_id"):
            return value
        item = dict(value)
        self._attach_customer_service_source_ids([item])
        return item

    @staticmethod
    def _customer_service_ai_ref(value: Any) -> dict[str, str] | None:
        item = value if isinstance(value, dict) else {}
        ref = {key: str(item.get(key) or "").strip() for key in ("source_id", "external_id", "source_direction")}
        return ref if all(ref.values()) else None

    def _customer_service_ai_failure(self, handler: BaseHTTPRequestHandler, result: dict[str, Any], fallback: str) -> None:
        error = result.get("error")
        code = result.get("error_code") or (error.get("code") if isinstance(error, dict) else None) or "CS_AI_FAILED"
        message = (error.get("message") if isinstance(error, dict) else error) or fallback
        status = 404 if result.get("status") == 404 else 503 if result.get("status") == 503 else 502
        self._send_json(handler, status, {"ok": False, "error_code": str(code), "message": str(message)})

    def _handle_customer_service_ai_suggest(self, handler: BaseHTTPRequestHandler) -> None:
        """AI scenario and drafted reply for one published problem; the person still decides and sends."""

        context = self._control_plane_write_context(handler)
        if context is None:
            return
        body = self._parse_json_body(handler)
        request_id = self._normalize_browser_request_uuid(handler.headers.get("X-Browser-Request-UUID"))
        ref = self._customer_service_ai_ref(self._customer_service_ai_item(body.get("item")))
        if not request_id or ref is None:
            self._send_json(handler, HTTPStatus.BAD_REQUEST,
                {"ok": False, "message": "这条问题件缺少本地记录标识，请先查询已发布数据后再生成 AI 建议。"})
            return
        result = self._agent_request("POST", "/internal/v1/admin/customer-service/ai/suggest",
            payload={"request_id": request_id, **ref}, timeout=150, console_principal=context["_console_principal"])
        if not result.get("ok"):
            self._customer_service_ai_failure(handler, result, "AI 建议暂不可用，请直接人工处理。")
            return
        self._send_json(handler, HTTPStatus.OK, {"ok": True, "data": result.get("data")})

    def _handle_customer_service_ai_status(self, handler: BaseHTTPRequestHandler) -> None:
        context = self._control_plane_write_context(handler)
        if context is None:
            return
        body = self._parse_json_body(handler)
        items = body.get("problems")
        if not isinstance(items, list) or len(items) > 200:
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": "问题件列表无效。"})
            return
        refs = [ref for ref in (self._customer_service_ai_ref(item) for item in items) if ref is not None]
        if not refs:
            self._send_json(handler, HTTPStatus.OK, {"ok": True, "data": {"problems": []}})
            return
        result = self._agent_request("POST", "/internal/v1/admin/customer-service/ai/status",
            payload={"problems": refs}, timeout=20, console_principal=context["_console_principal"])
        if not result.get("ok"):
            self._customer_service_ai_failure(handler, result, "AI 处理状态暂不可用。")
            return
        self._send_json(handler, HTTPStatus.OK, {"ok": True, "data": result.get("data")})

    def _handle_customer_service_ai_stats(self, handler: BaseHTTPRequestHandler) -> None:
        context = self._control_plane_read_context(handler)
        if context is None:
            return
        result = self._agent_request("GET", "/internal/v1/admin/customer-service/ai/stats", timeout=20,
            console_principal=context["_console_principal"])
        if not result.get("ok"):
            self._customer_service_ai_failure(handler, result, "学习进展暂不可用。")
            return
        self._send_json(handler, HTTPStatus.OK, {"ok": True, "data": result.get("data")})

    def _handle_customer_service_pending_summary(self, handler: BaseHTTPRequestHandler) -> None:
        """Problems waiting for a reply, oldest first, for the overview's “待我确认” block. Read-only."""

        from shared.customer_service_ai import problem_needs_reply
        from shared.customer_service_repository import CustomerServiceRepository

        context = self._control_plane_read_context(handler)
        if context is None:
            return
        try:
            with self.repository.connect() as connection:
                result = CustomerServiceRepository(connection).query(direction="published_to_me", limit=500)
        except Exception:
            self._send_json(handler, HTTPStatus.SERVICE_UNAVAILABLE,
                {"ok": False, "message": "客服数据暂不可用。", "error_code": "CUSTOMER_LOCAL_DATA_UNAVAILABLE"})
            return
        pending = [row for row in result.get("rows") or [] if problem_needs_reply(row)]
        pending.sort(key=lambda row: str(row.get("updated_at") or row.get("created_at") or ""))
        items = [{key: row.get(key) for key in ("source_id", "external_id", "source_direction", "platform",
                  "waybill_no", "problem_type", "problem_text", "status", "updated_at", "created_at", "account_label")}
                 for row in pending[:8]]
        refs = [ref for ref in (self._customer_service_ai_ref(item) for item in items) if ref is not None]
        if refs:
            status = self._agent_request("POST", "/internal/v1/admin/customer-service/ai/status",
                payload={"problems": refs}, timeout=10, console_principal=context["_console_principal"])
            if status.get("ok"):
                tiers = {(row["source_id"], row["external_id"], row["source_direction"]): row.get("scenario")
                         for row in (status.get("data") or {}).get("problems") or []}
                for item in items:
                    item["ai_scenario"] = tiers.get((item["source_id"], item["external_id"], item["source_direction"]))
        self._send_json(handler, HTTPStatus.OK, {"ok": True, "total": len(pending), "items": items,
            "errors": len(result.get("errors") or [])})

    def _handle_customer_service_ai_templates(self, handler: BaseHTTPRequestHandler) -> None:
        context = self._control_plane_read_context(handler)
        if context is None:
            return
        result = self._agent_request("GET", "/internal/v1/admin/customer-service/ai/templates", timeout=20,
            console_principal=context["_console_principal"])
        if not result.get("ok"):
            self._customer_service_ai_failure(handler, result, "处理模板暂不可用。")
            return
        self._send_json(handler, HTTPStatus.OK, {"ok": True, "data": result.get("data")})

    def _handle_customer_service_ai_template_review(self, handler: BaseHTTPRequestHandler, template_id: str) -> None:
        """A person approves (optionally edited), rejects, retires or re-confirms one template."""

        context = self._control_plane_write_context(handler)
        if context is None:
            return
        body = self._parse_json_body(handler)
        request_id = self._normalize_browser_request_uuid(handler.headers.get("X-Browser-Request-UUID"))
        normalized_id = self._normalize_browser_request_uuid(template_id)
        action = str(body.get("action") or "")
        if not request_id or not normalized_id or action not in {"approve", "reject", "retire", "confirm", "authorize", "revoke"}:
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": "模板操作请求无效，请刷新后重试。"})
            return
        payload: dict[str, Any] = {"request_id": request_id, "action": action, "reason": str(body.get("reason") or "")[:500]}
        if action == "approve":
            if isinstance(body.get("reply_template"), str):
                payload["reply_template"] = body["reply_template"]
            if isinstance(body.get("conditions"), list):
                payload["conditions"] = [str(item) for item in body["conditions"]][:6]
        result = self._agent_request("POST", f"/internal/v1/admin/customer-service/ai/templates/{normalized_id}/review",
            payload=payload, timeout=20, console_principal=context["_console_principal"])
        if not result.get("ok"):
            error = result.get("error")
            code = result.get("error_code") or (error.get("code") if isinstance(error, dict) else None) or "TEMPLATE_REVIEW_FAILED"
            message = (error.get("message") if isinstance(error, dict) else error) or "模板操作失败。"
            status = 404 if result.get("status") == 404 else 409 if result.get("status") in (400, 409, 422) else 502
            self._send_json(handler, status, {"ok": False, "error_code": str(code), "message": str(message)})
            return
        self._send_json(handler, HTTPStatus.OK, {"ok": True, "data": result.get("data")})

    def _handle_customer_service_ai_flag_auto_reply(self, handler: BaseHTTPRequestHandler) -> None:
        """Mark one automatic reply wrong; the Agent revokes that template's automatic replies."""

        context = self._control_plane_write_context(handler)
        if context is None:
            return
        body = self._parse_json_body(handler)
        request_id = self._normalize_browser_request_uuid(handler.headers.get("X-Browser-Request-UUID"))
        ref = self._customer_service_ai_ref(body.get("item"))
        if not request_id or ref is None:
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": "请求无效，请刷新后重试。"})
            return
        result = self._agent_request("POST", "/internal/v1/admin/customer-service/ai/auto-replies/flag",
            payload={"request_id": request_id, **ref, "reason": str(body.get("reason") or "")[:500]},
            timeout=20, console_principal=context["_console_principal"])
        if not result.get("ok"):
            self._customer_service_ai_failure(handler, result, "标记失败，请稍后重试。")
            return
        self._send_json(handler, HTTPStatus.OK, {"ok": True, "data": result.get("data")})

    def _record_customer_service_ai_case(self, handler: BaseHTTPRequestHandler, context: dict[str, Any],
                                         body: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any]:
        """After a successful reply, store it as a learning case. Failure never undoes the reply."""

        ref = self._customer_service_ai_ref(self._customer_service_ai_item(body.get("item")))
        request_id = self._normalize_browser_request_uuid(handler.headers.get("X-Browser-Request-UUID"))
        if ref is None or not request_id:
            return {"recorded": False, "message": "这条问题件没有本地记录标识，未存入案例库。"}
        suggestion_id = self._normalize_browser_request_uuid(body.get("ai_suggestion_id"))
        result = self._agent_request("POST", "/internal/v1/admin/customer-service/ai/cases", payload={
            "request_id": request_id, **ref, "reply_text": arguments.get("reply_text") or "",
            "prob_status": arguments.get("prob_status") or "", "suggestion_id": suggestion_id or None,
        }, timeout=20, console_principal=context["_console_principal"])
        if not result.get("ok"):
            error = result.get("error")
            message = (error.get("message") if isinstance(error, dict) else error) or "案例未能记录。"
            return {"recorded": False, "message": f"回复已提交，但未存入案例库：{message}"}
        data = result.get("data") or {}
        return {"recorded": True, "case_id": data.get("case_id"), "suggestion_use": data.get("suggestion_use")}

    def _handle_customer_service_attachment_preview(
        self,
        handler: BaseHTTPRequestHandler,
        query: dict[str, list[str]],
    ) -> None:
        trusted_context = self._control_plane_read_context(handler)
        if trusted_context is None:
            return
        source_url = str((query.get("src") or [""])[0] or "").strip()
        browser_request_uuid = str(
            (query.get("request_uuid") or [""])[0] or ""
        ).strip()
        body = {
            "platform": str((query.get("platform") or [""])[0] or "").strip(),
            "account_id": str((query.get("account_id") or [""])[0] or "").strip(),
            "item": {},
            "payload": {"source_url": source_url},
        }
        if not source_url:
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": "附件图片地址为空。"})
            return
        _accounts, account_map, warning = self._customer_service_account_maps(force=False)
        if warning:
            self._send_json(handler, HTTPStatus.BAD_GATEWAY, {"ok": False, "message": warning})
            return
        account, error = self._resolve_customer_service_action_account(body, account_map)
        if error or not account:
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": error})
            return
        payload = self._customer_service_agent_payload(account, "fetch_attachment", body)
        result = self._call_customer_service_problem_agent(
            payload,
            trusted_context=trusted_context,
            browser_request_uuid=browser_request_uuid,
            timeout_sec=90,
        )
        data, error = self._unwrap_customer_service_agent_result(result)
        if error:
            self._send_json(handler, HTTPStatus.BAD_GATEWAY, {"ok": False, "message": error, "agent": data or {}})
            return
        encoded = str((data or {}).get("body_base64") or "")
        try:
            image_bytes = base64.b64decode(encoded, validate=True)
        except Exception:
            self._send_json(handler, HTTPStatus.BAD_GATEWAY, {"ok": False, "message": "智能服务返回的附件图片内容无效。"})
            return
        content_type = self._customer_service_raster_mime_type(image_bytes)
        if not content_type:
            self._send_json(
                handler,
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                {"ok": False, "message": "附件不是受支持的栅格图片格式。"},
            )
            return
        filename = sanitize_filename(str((data or {}).get("filename") or "problem-attachment").strip()) or "problem-attachment"
        self._send_bytes(
            handler,
            HTTPStatus.OK,
            image_bytes,
            content_type,
            cache_control="no-store",
            extra_headers={
                # 原站文件名常是中文（微信图片_….png）：响应头只能放拉丁字符，原样写会让整个响应报错、
                # 图片显示不出来（2026-12-03）。ASCII 名兜底，真名放 filename*。
                "Content-Disposition": (
                    f'inline; filename="{filename.encode("ascii", "ignore").decode() or "problem-attachment"}"; '
                    f"filename*=UTF-8''{quote(filename, safe='')}"
                ),
                "Content-Security-Policy": "sandbox; default-src 'none'",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @staticmethod
    def _customer_service_raster_mime_type(payload: bytes) -> str:
        if payload.startswith(b"\xff\xd8"):
            return "image/jpeg"
        if payload.startswith(b"\x89PNG"):
            return "image/png"
        if payload.startswith((b"GIF87a", b"GIF89a")):
            return "image/gif"
        if payload.startswith(b"BM"):
            return "image/bmp"
        if len(payload) >= 12 and payload.startswith(b"RIFF") and payload[8:12] == b"WEBP":
            return "image/webp"
        return ""

    def _handle_customer_service_attachment_upload(self, handler: BaseHTTPRequestHandler) -> None:
        trusted_context = self._control_plane_write_context(handler)
        if trusted_context is None:
            return
        browser_request_uuid = self._normalize_browser_request_uuid(
            handler.headers.get("X-Browser-Request-UUID")
        )
        if not browser_request_uuid:
            self._send_json(
                handler,
                HTTPStatus.BAD_REQUEST,
                {
                    "ok": False,
                    "pending": False,
                    "error_code": "BROWSER_REQUEST_UUID_REQUIRED",
                    "message": "缺少有效且稳定的浏览器请求标识，命令未提交。",
                },
            )
            return
        form = self._parse_multipart_form(handler)
        file_item = form["file"] if "file" in form else None
        if file_item is None or not getattr(file_item, "filename", ""):
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": "请选择附件文件。"})
            return
        body = {
            "platform": str(form.getvalue("platform") or "").strip(),
            "account_id": str(form.getvalue("account_id") or "").strip(),
            "item": {},
            "payload": {},
        }
        if "item" in form:
            try:
                item_value = json.loads(str(form.getvalue("item") or "{}"))
                if isinstance(item_value, dict):
                    body["item"] = item_value
            except Exception:
                body["item"] = {}

        _accounts, account_map, warning = self._customer_service_account_maps(force=False)
        if warning:
            self._send_json(handler, HTTPStatus.BAD_GATEWAY, {"ok": False, "message": warning})
            return
        account, error = self._resolve_customer_service_action_account(body, account_map)
        if error or not account:
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": error})
            return

        upload_root = (
            getattr(self.settings, "runtime_dir", MODULE_DIR / "runtime")
            / "control_plane_uploads"
            / "customer_service"
        ).resolve()
        upload_root.mkdir(parents=True, exist_ok=True)
        suffix = Path(str(file_item.filename or "")).suffix.lower()
        safe_name = sanitize_filename(Path(str(file_item.filename or "attachment")).name) or f"attachment{suffix}"
        target = (upload_root / f"{browser_request_uuid}_{safe_name}").resolve()
        try:
            target.relative_to(upload_root)
        except ValueError:
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": "附件文件名无效。"})
            return
        payload_bytes = file_item.file.read()
        if not payload_bytes:
            self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "message": "附件文件为空。"})
            return
        # The original page's checks for this kind of attachment (shared/original_page_attachments.py).
        from shared.original_page_attachments import AttachmentError, check_upload

        purpose = str(form.getvalue("purpose") or "").strip()
        if purpose:
            try:
                check_upload(str(account.get("system") or "").strip().lower(), purpose,
                             Path(str(file_item.filename or "")).name, len(payload_bytes))
            except AttachmentError as exc:
                self._send_json(handler, HTTPStatus.BAD_REQUEST, {"ok": False, "error_code": "ATTACHMENT_REJECTED",
                                                                  "message": str(exc)})
                return
        target_preexisted = target.exists()
        if target_preexisted and hashlib.sha256(target.read_bytes()).digest() != hashlib.sha256(
            payload_bytes
        ).digest():
            self._send_json(
                handler,
                HTTPStatus.CONFLICT,
                {
                    "ok": False,
                    "error_code": "IDEMPOTENCY_PAYLOAD_MISMATCH",
                    "message": "同一浏览器请求标识对应了不同附件，命令未提交。",
                },
            )
            return
        if not target_preexisted:
            target.write_bytes(payload_bytes)
        arguments = {
            "platform": str(account.get("system") or "").strip().lower(),
            "account_id": str(account.get("account_id") or "").strip(),
            "account_label": str(
                account.get("name") or account.get("account_id") or ""
            ).strip(),
            "file_path": str(target),
        }
        if purpose:
            arguments["purpose"] = purpose
            arguments["file_name"] = Path(str(file_item.filename or "")).name[:255]
        result = call_business(self, "customer-service-upload-attachment", arguments,
            trusted_context=trusted_context, request_id=browser_request_uuid, write=True)
        if result.get("ok"):
            target.unlink(missing_ok=True)
        elif not target_preexisted and result.get("error_code") in {"INVALID_BUSINESS_INPUT", "BROWSER_REQUEST_UUID_REQUIRED"}:
            target.unlink(missing_ok=True)
        self._send_json(handler, HTTPStatus.OK if result.get("ok") else HTTPStatus.BAD_GATEWAY,
            {"ok": result.get("ok") is True, "error_code": result.get("error_code"),
             "message": "附件上传完成。" if result.get("ok") else str(result.get("error") or "附件上传失败。"),
             **((result.get("data") or {}) if result.get("ok") else {})})
