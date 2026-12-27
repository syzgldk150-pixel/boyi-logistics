"""Finance general-ledger HTTP handlers (P1 ledger, P2 parties, P3 Boyi waybills, P4 connector intake, P5 close and statements,
财务第③期出纳：资金账户、日记账、银行对账、资金报表).

Route permissions come from ``shared.identity_routes`` (read ``finance.read``,
write ``finance.manage``, structure / start month / cancelling vouchers super
administrator). Writes additionally require a real MySQL administrator session,
a same-origin request and an ``X-Browser-Request-UUID`` equal to the body's
``request_id``. All ledger rules live in ``shared.finance``.
"""

from __future__ import annotations

from console.app_support import *  # noqa: F403
from console.services.business_calls import call_business
from shared.finance import FinanceActor, FinanceError, FinanceRepository, FinanceValidationError
from shared.finance.gl.vouchers import LIST_FILTERS
from shared.finance.auxiliary.reports import query_aux_report
from shared.finance.exports import build_export
from console.services.finance_workbench import capability, scoped
from console.services import finance_documents

FINANCE_JSON_MAX_BYTES = 512 * 1024
FINANCE_FILE_MAX_BYTES = 20 * 1024 * 1024


class FinanceLedgerServiceMixin:
    def _finance_ledger(self) -> FinanceRepository:
        ledger = getattr(self, "_finance_ledger_repository", None)
        if ledger is None:
            ledger = FinanceRepository(self.repository.connect)
            self._finance_ledger_repository = ledger
        return ledger

    def _finance_error(self, handler: BaseHTTPRequestHandler, status: int, code: str, message: str, details: Any = None) -> None:
        payload: dict[str, Any] = {"ok": False, "error_code": code, "message": message}
        if details is not None:
            payload["details"] = details
        self._send_json(handler, HTTPStatus(status), payload)

    def _finance_run(self, handler: BaseHTTPRequestHandler, work: Callable[[], Any]) -> None:
        try:
            data = work()
        except FinanceError as exc:
            self._finance_error(handler, exc.http_status, exc.code, exc.message, exc.details)
            return
        except Exception as exc:
            LOGGER.exception("Finance ledger request failed: %s", type(exc).__name__)
            self._finance_error(handler, 500, "FINANCE_INTERNAL_ERROR", "财务操作未完成，请刷新页面核对结果后重试。")
            return
        self._send_json(handler, HTTPStatus.OK, {"ok": True, "data": data})

    def _finance_write_body(self, handler: BaseHTTPRequestHandler, *,
                            max_bytes: int = FINANCE_JSON_MAX_BYTES) -> tuple[dict[str, Any], FinanceActor, str] | None:
        user = getattr(handler, "current_admin_user", None) or current_admin_user()
        if not isinstance(user, dict) or user.get("is_legacy_basic_auth") or int(user.get("id") or 0) <= 0:
            self._finance_error(handler, 403, "MYSQL_ADMIN_SESSION_REQUIRED", "财务写操作需要已登录的后台账号。")
            return None
        if not self._require_same_origin_write(handler):
            return None
        media_type = str(handler.headers.get("Content-Type") or "").partition(";")[0].strip().lower()
        try:
            length = int(handler.headers.get("Content-Length") or "0")
        except (TypeError, ValueError):
            length = -1
        if media_type != "application/json" or length < 0 or length > max_bytes:
            self._finance_error(handler, 400, "INVALID_JSON", f"请求内容必须是不超过 {max_bytes // 1024}KB 的 JSON。")
            return None
        try:
            body = json.loads(handler.rfile.read(length).decode("utf-8")) if length else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            body = None
        if not isinstance(body, dict):
            self._finance_error(handler, 400, "INVALID_JSON", "请求内容必须是有效的结构化数据。")
            return None
        request_id = self._normalize_browser_request_uuid(body.pop("request_id", None))
        if not request_id or request_id != self._normalize_browser_request_uuid(handler.headers.get("X-Browser-Request-UUID")):
            self._finance_error(handler, 400, "INVALID_REQUEST", "请求标识无效，请刷新页面后重试。")
            return None
        actor = FinanceActor(str(user["id"]), str(user.get("display_name") or user.get("username") or ""),
                             is_super_admin=self._is_super_admin_user(user))
        return body, actor, request_id

    @staticmethod
    def _finance_query(query: dict[str, list[str]], name: str, default: str = "") -> str:
        values = query.get(name) or [default]
        return str(values[0] or default).strip()

    @staticmethod
    def _finance_id(value: Any, label: str = "编号", *, optional: bool = False) -> int | None:
        text = str(value or "").strip()
        if not text and optional:
            return None
        if not text.isdigit() or not 0 < int(text) < 10**18:
            raise FinanceValidationError(f"{label}无效。")
        return int(text)

    @classmethod
    def _finance_ids(cls, query: dict[str, list[str]]) -> list[int] | None:
        """``ids=1,2`` 只测算勾选的结转模板；不带 ids 时全部测算，``ids=`` 一个都不测。"""

        if "ids" not in query:
            return None
        text = cls._finance_query(query, "ids")
        return [cls._finance_id(part, "模板编号") for part in text.split(",") if part.strip()] if text else []

    def _report_params(self, query: dict[str, list[str]]) -> dict[str, str]:
        # The report parser selects the fields. Never forward arbitrary keys as kwargs.
        return {name: self._finance_query(query, name) for name in query}

    def _handle_finance_ledger_get(self, handler: BaseHTTPRequestHandler, action: str, query: dict[str, list[str]], target: str = "") -> None:
        ledger = scoped(self,handler,capability(action))
        if action == "voucher_documents":
            self._finance_run(handler, lambda: finance_documents.list_documents(self, handler, ledger, int(target)))
            return
        if action == "voucher_document":
            finance_documents.send_document(self, handler, ledger, int(target), self._finance_query(query, "key"))
            return
        if action in ("waybill_postings","sender_candidates") and not ledger.principal.is_super_admin:
            ledger = scoped(self,handler,"assign")
        if action == "query_presets":
            user = getattr(handler, "current_admin_user", None) or current_admin_user()
            if not isinstance(user, dict) or user.get("is_legacy_basic_auth") or int(user.get("id") or 0) <= 0:
                self._finance_error(handler, 403, "MYSQL_ADMIN_SESSION_REQUIRED", "个人方案需要已登录的后台账号。")
                return
            self._finance_run(handler, lambda: ledger.query_presets(str(user["id"])))
            return
        if action in ("aux_balance", "aux_ledger", "multi_column"):
            self._finance_run(handler, lambda: query_aux_report(ledger, action.replace("_", "-"), self._report_params(query)))
            return
        q = lambda name, default="": self._finance_query(query, name, default)  # noqa: E731
        party = lambda optional=False: self._finance_id(q("party_id"), "往来单位", optional=optional)  # noqa: E731
        work: dict[str, Callable[[], Any]] = {
            "parties": lambda: ledger.list_parties(party_type=q("type") or None, include_inactive=q("include_inactive") == "1"),
            "sender_candidates": ledger.sender_candidates,
            "open_items": lambda: ledger.open_items(party_id=party(), account_code=q("account") or None, as_of=q("as_of") or None),
            "allocations": lambda: ledger.list_allocations(party_id=party(optional=True), month=q("month") or None),
            "aging": lambda: ledger.aging(as_of=q("as_of"), kind=q("kind", "receivable"), party_id=party(optional=True)),
            "statement": lambda: ledger.party_statement(party_id=party(), start_date=q("start"), end_date=q("end")),
            "waybill_postings": lambda: ledger.list_waybill_postings(month=q("month"), status=q("status") or None),
            "doc_rules": ledger.list_doc_rules,
            "sources": ledger.list_sources,
            "source_files": lambda: ledger.list_source_files(int(target)),
            "source_batches": lambda: ledger.list_source_batches(int(target)),
            "batch_lines": lambda: ledger.list_source_lines(int(target), page=self._finance_id(q("page", "1"), "页码") or 1),
            "anomalies": lambda: ledger.list_anomalies(status=q("status", "open") or None),
            "period_status": lambda: ledger.period_status(target),
            "profit_loss": lambda: ledger.profit_loss(q("month"), split=q("split") or None, scope=q("scope", "month")),
            "balance_sheet": lambda: ledger.balance_sheet(q("month")),
            "daily_checks": lambda: ledger.daily_history(q("date")),
            "cod_report": lambda: ledger.cod_report(q("as_of")),
            "cash_flow": lambda: ledger.cash_flow(q("month")),
            "waybill_margin": lambda: ledger.waybill_margin(start_date=q("start"), end_date=q("end"), filters=self._report_params(query)),
            "settings": ledger.get_settings,
            "accounts": ledger.list_accounts,
            "vouchers": lambda: ledger.list_vouchers(month=q("month"), status=q("status") or None, query=q("q") or None,
                                                     with_lines=q("lines") == "1",
                                                     **({"filters": {k:q(k) for k in LIST_FILTERS if q(k)}} if any(q(k) for k in LIST_FILTERS) else {})),
            "voucher_gaps": lambda: ledger.voucher_gaps(q("month")),
            "voucher_templates": ledger.list_voucher_templates,
            "opening_balances": ledger.get_opening_balances,
            "transfers": lambda: ledger.measure_transfers(q("month"), self._finance_ids(query)),
            "transfer_templates": ledger.list_transfer_templates,
            "close_rules": ledger.get_close_rules,
            "voucher": lambda: ledger.get_voucher(int(target)),
            "trial_balance": lambda: ledger.trial_balance(q("month"), include_zero=q("include_zero") == "1"),
            "ledger": lambda: ledger.account_ledger(q("account"), start_date=q("start"), end_date=q("end")),
            "journal": lambda: ledger.journal(q("month")),
            # 财务第③期出纳（2026-12-05）。
            "fund_accounts": ledger.list_fund_accounts,
            "cash_categories": ledger.list_cash_categories,
            "cash_settings": ledger.get_cash_settings,
            "cash_journal": lambda: ledger.list_journal(account_code=q("account"), month=q("month") or None, date_from=q("start") or None,
                                                        date_to=q("end") or None, query=q("q") or None),
            "cash_journal_entry": lambda: ledger.get_journal(int(target)),
            "cash_statements": lambda: ledger.list_statement_lines(account_code=q("account"), date_from=q("start"), date_to=q("end"),
                                                                   status=q("status", "all")),
            "cash_reconcile": lambda: ledger.reconcile_view(account_code=q("account"), date_from=q("start"), date_to=q("end")),
            "cash_balance_table": lambda: ledger.balance_reconciliation(account_code=q("account"), as_of=q("as_of")),
            "cash_summary": lambda: ledger.cash_summary(date_from=q("start"), date_to=q("end")),
            "cash_flows": lambda: ledger.cash_flows(date_from=q("start"), date_to=q("end"), account_code=q("account") or None,
                                                    query=q("q") or None, direction=q("direction") or None,
                                                    category_id=self._finance_id(q("category"), "收支类型", optional=True)),
            "cash_analysis": lambda: ledger.cash_analysis(date_from=q("start"), date_to=q("end")),
            # 财务第④期固定资产（2026-12-10）。
            "assets": lambda: ledger.list_assets(q("month"), include_disposed=q("include_disposed") == "1", query=q("q") or None),
            "asset": lambda: ledger.get_asset(int(target)),
            "asset_ledger": lambda: ledger.asset_ledger(int(target), q("month"), **({"start": q("start")} if q("start") else {})),
            "asset_categories": ledger.list_asset_categories,
            "payroll_setup": ledger.payroll_setup,
            "payroll_employees": ledger.list_employees,
            "payroll_sheet": lambda: ledger.get_payroll(q("month")),
            "payroll_summary": lambda: ledger.payroll_summary(q("year")),
            # 财务第⑥期辅助核算（2026-12-10）：项目档案、辅助余额表（第二类别即多辅助余额表）、辅助明细账、多栏账。
            "projects": lambda: ledger.list_projects(include_inactive=q("include_inactive", "1") == "1"),
            "asset_changes": lambda: ledger.list_asset_changes(q("month")),
            "asset_report": lambda: ledger.depreciation_report(q("month"), by=q("by", "category")),
            "asset_reconcile": lambda: ledger.asset_reconcile(q("month")),
            "asset_opening_hint": lambda: ledger.opening_hint({key: q(key) for key in ("start_date", "entry_month", "method", "original_value",
                                                                                     "months", "residual_rate")}),
        }
        self._finance_run(handler, work[action])

    def _handle_finance_ledger_post(self, handler: BaseHTTPRequestHandler, action: str, target: str = "") -> None:
        if action == "voucher_upload":
            if self._require_same_origin_write(handler):
                ledger = scoped(self, handler)
                self._finance_run(handler, lambda: finance_documents.upload(self, handler, ledger, int(target)))
            return
        parsed = self._finance_write_body(handler)
        if parsed is None:
            return
        body, actor, request_id = parsed
        ledger = scoped(self,handler,capability(action))
        if action in ("waybill_confirm", "waybill_confirm_batch"):
            self._finance_error(handler,409,"USE_DAILY_ORDERS","请在开单确认复核，再到业务数据导入记账。")
            return
        if action == "cash_journal_create":
            ledger = scoped(self,handler,"cash")
        common = {"request_id": request_id, "actor": actor}
        work: dict[str, Callable[[], Any]] = {
            "save_preset": lambda: ledger.change_preset(body, **common),
            "daily_write": lambda: ledger.change_daily(body, **common),
            "flow_review": lambda: ledger.allocate_flow(body, review_id=int(target), **common),
            "flow_submit": lambda: ledger.allocate_flow(body, **common),
            "settings": lambda: ledger.update_settings(body, **common),
            "account_create": lambda: ledger.create_account(body, **common),
            "account_update": lambda: ledger.update_account(target, body, **common),
            "account_delete": lambda: ledger.delete_account(target, body, **common),
            "voucher_create": lambda: ledger.create_draft(body, **common),
            "voucher_update": lambda: ledger.update_draft(int(target), body, **common),
            "voucher_delete": lambda: ledger.delete_draft(int(target), body, **common),
            "voucher_submit": lambda: ledger.submit_voucher(int(target), body, **common),
            "voucher_rebind": lambda: ledger.rebind_document(int(target), body, **common),
            "voucher_cancel": lambda: ledger.cancel_voucher(int(target), body, **common),
            "voucher_review": lambda: ledger.review_vouchers(body, **common),
            "voucher_renumber": lambda: ledger.renumber_vouchers(target, body, **common),
            "template_save": lambda: ledger.save_voucher_template(body, **common),
            "template_delete": lambda: ledger.delete_voucher_template(int(target), **common),
            "opening_save": lambda: ledger.save_opening_balances(body, **common),
            "transfer_template_save": lambda: ledger.save_transfer_template(body, **common),
            "transfer_template_delete": lambda: ledger.delete_transfer_template(int(target), body, **common),
            "transfer_generate": lambda: ledger.generate_transfer(body, **common),
            "voucher_flag": lambda: ledger.flag_voucher_error(int(target), body, **common),
            "close_rules_save": lambda: ledger.save_close_rules(body, **common),
            "party_create": lambda: ledger.create_party(body, **common),
            "party_update": lambda: ledger.update_party(int(target), body, **common),
            "allocation_create": lambda: ledger.allocate(body, **common),
            "allocation_auto": lambda: ledger.auto_allocate_by_waybill(body, **common),
            "allocation_reverse": lambda: ledger.reverse_allocation(int(target), body, **common),
            "allocation_daily": lambda: ledger.allocate_daily(body, **common),
            "waybill_confirm": lambda: ledger.confirm_waybill(int(target), body, **common),
            "waybill_confirm_batch": lambda: ledger.confirm_waybills(body, **common),
            "doc_rule_update": lambda: ledger.update_doc_rule(target, body, **common),
            "source_create": lambda: ledger.create_source(body, **common),
            "source_update": lambda: ledger.update_source(int(target), body, **common),
            "source_file_discard": lambda: ledger.discard_source_file(int(target), **common),
            "anomaly_acknowledge": lambda: ledger.acknowledge_anomaly(int(target), body, **common),
            "period_close": lambda: ledger.close_period(target, body, **common),
            "period_reopen": lambda: ledger.reopen_period(target, body, **common),
            "fund_account_create": lambda: ledger.create_fund_account(body, **common),
            "fund_account_update": lambda: ledger.update_fund_account(int(target), body, **common),
            "cash_category_save": lambda: ledger.save_cash_category(body, **common),
            "cash_settings_save": lambda: ledger.save_cash_settings(body, **common),
            "cash_journal_create": lambda: ledger.save_registration(body, **common),
            "cash_journal_update": lambda: ledger.update_journal(int(target), body, **common),
            "cash_journal_delete": lambda: ledger.delete_draft(int(target), body, **common),
            "cash_statement_delete": lambda: ledger.delete_statement_lines(target, body, **common),
            "cash_statement_generate": lambda: ledger.generate_journals(target, body, **common),
            "cash_reconcile_auto": lambda: ledger.auto_reconcile(target, body, **common),
            "cash_reconcile_manual": lambda: ledger.manual_reconcile(target, body, **common),
            "cash_reconcile_cancel": lambda: ledger.cancel_reconciliations(target, body, **common),
            "asset_import": lambda: ledger.import_assets(body, **common),
            "asset_create": lambda: ledger.create_asset(body, **common),
            "asset_update": lambda: ledger.update_asset(int(target), body, **common),
            "asset_delete": lambda: ledger.delete_asset(int(target), body, **common),
            "asset_change": lambda: ledger.change_asset(int(target), body, **common),
            "asset_dispose": lambda: ledger.dispose_asset(int(target), body, **common),
            "asset_undo": lambda: ledger.undo_asset_change(int(target), body, **common),
            "asset_category_save": lambda: ledger.save_asset_category(body, **common),
            "asset_category_delete": lambda: ledger.delete_asset_category(int(target), body, **common),
            "asset_voucher": lambda: ledger.generate_asset_voucher(int(target), body, **common),
            "asset_voucher_delete": lambda: ledger.remove_asset_voucher(int(target), body, **common),
            "payroll_settings_save": lambda: ledger.save_payroll_settings(body, **common),
            "project_save": lambda: ledger.save_project(body, **common),
            "project_delete": lambda: ledger.delete_project(int(target), body, **common),
            "department_save": lambda: ledger.save_department(body, **common),
            "department_delete": lambda: ledger.delete_department(int(target), body, **common),
            "payroll_item_save": lambda: ledger.save_payroll_item(body, **common),
            "payroll_item_delete": lambda: ledger.delete_payroll_item(int(target), body, **common),
            "social_items_save": lambda: ledger.save_social_items(body, **common),
            "employee_create": lambda: ledger.save_employee(None, body, **common),
            "employee_update": lambda: ledger.save_employee(int(target), body, **common),
            "employee_delete": lambda: ledger.delete_employee(int(target), body, **common),
            "payroll_create": lambda: ledger.create_payroll(body, **common),
            "payroll_save": lambda: ledger.save_payroll(target, body, **common),
            "payroll_delete": lambda: ledger.delete_payroll(target, body, **common),
            "payroll_pay": lambda: ledger.pay_payroll(target, body, **common),
            "payroll_payment_delete": lambda: ledger.delete_payroll_payment(target, body, **common),
        }
        self._finance_run(handler, work[action])

    def _handle_finance_source_upload(self, handler: BaseHTTPRequestHandler, source_id: str) -> None:
        """Store one bill file for a file source; the body is the raw file (not JSON)."""

        user = getattr(handler, "current_admin_user", None) or current_admin_user()
        if not isinstance(user, dict) or user.get("is_legacy_basic_auth") or int(user.get("id") or 0) <= 0:
            self._finance_error(handler, 403, "MYSQL_ADMIN_SESSION_REQUIRED", "上传账单需要已登录的后台账号。")
            return
        if not self._require_same_origin_write(handler):
            return
        request_id = self._normalize_browser_request_uuid(handler.headers.get("X-Browser-Request-UUID"))
        try:
            length = int(handler.headers.get("Content-Length") or "0")
        except (TypeError, ValueError):
            length = -1
        if not request_id or not 0 < length <= FINANCE_FILE_MAX_BYTES:
            self._finance_error(handler, 400, "INVALID_REQUEST", "文件为空、超过 20MB，或请求标识无效。")
            return
        data = handler.rfile.read(length)
        name = unquote(str(handler.headers.get("X-File-Name") or "")).strip()
        content_type = str(handler.headers.get("Content-Type") or "application/octet-stream").partition(";")[0].strip()
        actor = FinanceActor(str(user["id"]), str(user.get("display_name") or user.get("username") or ""))
        self._finance_run(handler, lambda: scoped(self,handler).upload_source_file(
            int(source_id), file_name=name, content_type=content_type, data=data, request_id=request_id, actor=actor))

    def _handle_finance_opening_import(self, handler: BaseHTTPRequestHandler, *, assets=False) -> None:
        """Read an uploaded 期初余额 or 固定资产 workbook into grid rows; nothing is saved (the body is the raw file)."""

        user = getattr(handler, "current_admin_user", None) or current_admin_user()
        if not isinstance(user, dict) or user.get("is_legacy_basic_auth") or int(user.get("id") or 0) <= 0:
            self._finance_error(handler, 403, "MYSQL_ADMIN_SESSION_REQUIRED", "导入需要已登录的后台账号。")
            return
        if not self._require_same_origin_write(handler):
            return
        try:
            length = int(handler.headers.get("Content-Length") or "0")
        except (TypeError, ValueError):
            length = -1
        if not 0 < length <= FINANCE_FILE_MAX_BYTES:
            self._finance_error(handler, 400, "INVALID_REQUEST", "文件为空或超过 20MB。")
            return
        data = handler.rfile.read(length)
        if assets:
            self._finance_run(handler, lambda: scoped(self,handler).preview_assets(data))
        else:
            self._finance_run(handler, lambda: scoped(self,handler).parse_opening_balances_xlsx(data))

    def _handle_finance_export(self, handler: BaseHTTPRequestHandler, kind: str, query: dict[str, list[str]]) -> None:
        """代账导出: one report as an xlsx download (read permission; no write)."""

        params = self._report_params(query)
        try:
            ledger = scoped(self, handler, capability(kind))
            if kind == "asset-template":
                # The empty template is generated without any repository reads.
                ledger._read(lambda _: None)
            filename, payload = build_export(ledger, kind, params)
        except FinanceError as exc:
            self._finance_error(handler, exc.http_status, exc.code, exc.message)
            return
        except Exception as exc:
            LOGGER.exception("Finance export failed: %s", type(exc).__name__)
            self._finance_error(handler, 500, "FINANCE_EXPORT_FAILED", "导出失败，请稍后重试。")
            return
        self._send_bytes(
            handler, HTTPStatus.OK, payload, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            cache_control="no-store",
            extra_headers={"Content-Disposition": f"attachment; filename=\"finance.xlsx\"; filename*=UTF-8''{quote(filename)}"},
        )

    def _handle_finance_statement_file(self, handler: BaseHTTPRequestHandler, account_code: str, step: str) -> None:
        """银行对账单文件：``preview`` 读前几行与列对应（不保存），``import`` 按列对应导入（请求体是原始文件）."""

        user = getattr(handler, "current_admin_user", None) or current_admin_user()
        if not isinstance(user, dict) or user.get("is_legacy_basic_auth") or int(user.get("id") or 0) <= 0:
            self._finance_error(handler, 403, "MYSQL_ADMIN_SESSION_REQUIRED", "导入对账单需要已登录的后台账号。")
            return
        if not self._require_same_origin_write(handler):
            return
        request_id = self._normalize_browser_request_uuid(handler.headers.get("X-Browser-Request-UUID"))
        try:
            length = int(handler.headers.get("Content-Length") or "0")
        except (TypeError, ValueError):
            length = -1
        if not request_id or not 0 < length <= FINANCE_FILE_MAX_BYTES:
            self._finance_error(handler, 400, "INVALID_REQUEST", "文件为空、超过 20MB，或请求标识无效。")
            return
        data = handler.rfile.read(length)
        name = unquote(str(handler.headers.get("X-File-Name") or "")).strip()
        ledger = scoped(self,handler,"funds")
        raw_mapping = str(handler.headers.get("X-Import-Mapping") or "")
        try:
            mapping = json.loads(unquote(raw_mapping)) if raw_mapping else None
        except (ValueError, TypeError):
            mapping = {"invalid": True}
        if step == "preview":
            self._finance_run(handler, lambda: ledger.preview_statement_file(account_code, file_name=name, data=data, mapping=mapping))
            return
        actor = FinanceActor(str(user["id"]), str(user.get("display_name") or user.get("username") or ""),
                             is_super_admin=self._is_super_admin_user(user))
        self._finance_run(handler, lambda: ledger.import_statement_file(account_code, file_name=name, data=data, mapping=mapping,
                                                                        request_id=request_id, actor=actor))

    def _platform_statement_table(self, ledger, account_code: str, start: str, end: str) -> tuple[list[list[str]], dict[str, Any]]:
        """融辉预付款“明细查询”整段读回成一张表（表头为原页列名），不入库；平台失败照原因报错。"""

        fund = next((f for f in ledger.list_fund_accounts()["accounts"] if f["account_code"] == account_code), None)
        if fund is None or fund["kind"] != "platform" or not fund["platform_account_id"]:
            raise FinanceValidationError("这个资金账户还没有绑定融辉账号，请超级管理员在“设置 → 资金账户”里选择。",
                                         code="PLATFORM_ACCOUNT_UNSET")
        context = self._receipt_attachment_context()
        if context is None:
            raise FinanceError("MYSQL_ADMIN_SESSION_REQUIRED", "需要已登录的后台账号。", http_status=403)
        header: list[str] = []
        fields: list[str] = []
        table: list[list[str]] = []
        page = 1
        while True:
            params = {"platform": "ronghui", "account_id": fund["platform_account_id"], "action": "detail", "start": start, "end": end,
                      "date_type": "BALANCE_DATE", "page": str(page), "page_size": "200"}
            result = call_business(self, "platform-prepay-bills", params, trusted_context=context, timeout_sec=90)
            data = result.get("data") if result.get("ok") else None
            if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
                raise FinanceError("PLATFORM_READ_FAILED", str(result.get("error") or "融辉明细读取失败，请稍后重试。"), http_status=502)
            if not fields:
                columns = [c for c in data.get("columns") or [] if isinstance(c, dict) and c.get("field")]
                fields = [str(c["field"]) for c in columns]
                header = [str(c.get("title") or c["field"]) for c in columns]
            for row in data["rows"]:
                table.append([str((row or {}).get(field) if (row or {}).get(field) is not None else "") for field in fields])
            total = int(data.get("total") or 0)
            if len(table) >= total or not data["rows"]:
                break
            if len(table) >= 5000:
                raise FinanceValidationError("融辉明细超过 5000 行，请缩短日期范围。", code="STATEMENT_FILE_TOO_LARGE")
            page += 1
        return [header, *table], {"kind": "ronghui", "platform_account_id": fund["platform_account_id"], "start": start, "end": end}

    def _handle_finance_platform_statement(self, handler: BaseHTTPRequestHandler, account_code: str, step: str) -> None:
        """融辉预付款账户：实时读原页明细，``preview`` 看列对应，``import`` 导入为对账单（与 Excel 同一套列对应）."""

        parsed = self._finance_write_body(handler)
        if parsed is None:
            return
        body, actor, request_id = parsed
        ledger = scoped(self,handler,"funds")

        def work() -> Any:
            if set(body) - {"start", "end", "mapping"}:
                raise FinanceValidationError("读取融辉明细的条件无效。")
            start, end = str(body.get("start") or ""), str(body.get("end") or "")
            table, origin = self._platform_statement_table(ledger, account_code, start, end)
            if step == "preview":
                return ledger.preview_statement_table(account_code, table, mapping=body.get("mapping"))
            return ledger.import_statement_table(account_code, table, mapping=body.get("mapping"), origin=origin,
                                                 request_id=request_id, actor=actor)

        self._finance_run(handler, work)
