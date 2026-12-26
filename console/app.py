"""Console composition root and HTTP lifecycle."""

import os
import signal

from shared import read_performance as read_metrics
from console.app_support import *  # noqa: F403
from console.services.agent_api import AgentApiServiceMixin
from console.services.auth import AuthServiceMixin
from console.services.identities import IdentitiesServiceMixin
from console.services.control_plane import ControlPlaneServiceMixin
from console.services.harness import HarnessServiceMixin
from console.services.finance_ledger import FinanceLedgerServiceMixin
from console.services.finance_platform_bills import FinancePlatformBillsServiceMixin
from console.services.finance_xinxiang import FinanceXinxiangServiceMixin
from console.services.finance_delivery_bills import FinanceDeliveryBillsServiceMixin
from console.services.monitoring_finance import MonitoringFinanceServiceMixin
from console.services.llm_settings import LLMSettingsService
from console.services.http_io import ConsoleHTTPIO
from console.services.handbook import HandbookServiceMixin
from console.services.reviews import ReviewsServiceMixin
from console.services.complaint_cases import ComplaintCasesServiceMixin
from console.services.customer_service import CustomerServiceMixin
from console.services.waybills_receipts import WaybillsReceiptsServiceMixin
from console.services.waybill_export import WaybillExportServiceMixin
from console.services.receipt_shares import ReceiptSharesServiceMixin
from console.services.waybill_photos import WaybillPhotosServiceMixin
from console.services.tms_proxy import TmsProxyServiceMixin
from console.services.automation import AutomationServiceMixin
from console.services.documents import DocumentServiceMixin
from console.services.business_modules import BusinessModulesServiceMixin
from console.services.waybill_entry_extensions import WaybillEntryExtensionsServiceMixin
from console.services.warehouse_monitor import WarehouseMonitorServiceMixin
from console.navigation import (
    CONSOLE_NAVIGATION,
    NAVIGATION_GROUPS,
)
from shared.service_identity import validate_service_identity_secrets
from shared.release_slot import SlotIdentity
from console.services.release import ConsoleRelease, ReleaseLoader, admitted


def _validate_console_service_identity() -> None:
    validate_service_identity_secrets(
        internal_api_token=str(os.getenv("AGENT_INTERNAL_API_TOKEN", "") or "").strip(),
        console_signing_secret=str(
            os.getenv("CONSOLE_AGENT_SIGNING_SECRET", "") or ""
        ).strip(),
    )


class ConsoleHTTPServer(ThreadingHTTPServer):
    # Several browsers can request a page's independent assets together.
    # TCPServer's small default backlog otherwise causes connection retries.
    request_queue_size = 128


class LocalDocFlowApp(
    AuthServiceMixin,
    IdentitiesServiceMixin,
    AgentApiServiceMixin,
    ControlPlaneServiceMixin,
    HarnessServiceMixin,
    ConsoleHTTPIO,
    HandbookServiceMixin,
    ReviewsServiceMixin,
    MonitoringFinanceServiceMixin,
    FinanceLedgerServiceMixin,
    FinancePlatformBillsServiceMixin,
    FinanceXinxiangServiceMixin,
    FinanceDeliveryBillsServiceMixin,
    CustomerServiceMixin,
    ComplaintCasesServiceMixin,
    WaybillsReceiptsServiceMixin,
    WaybillPhotosServiceMixin,
    ReceiptSharesServiceMixin,
    WaybillExportServiceMixin,
    TmsProxyServiceMixin,
    AutomationServiceMixin,
    WaybillEntryExtensionsServiceMixin,
    DocumentServiceMixin,
    BusinessModulesServiceMixin,
    WarehouseMonitorServiceMixin,
):
    @property
    def llm_settings(self) -> LLMSettingsService:
        return LLMSettingsService(
            template_env=self.template_env, app_title=self.settings.app_title,
            _connect=lambda: self.repository.connect(),
            _agent_request=self._agent_request, _require_same_origin_write=self._require_same_origin_write,
            _parse_json_body=self._parse_json_body, _send_json=self._send_json, _send_html=self._send_html,
        )

    def __init__(self) -> None:
        identity = SlotIdentity.from_env("console")
        self.settings = load_settings()
        self.template_store = TemplateStore(self.settings, prepared=identity is not None)
        self.repository = DocumentRepository(self.settings)
        self.repository.initialize()
        self._session_secret = self.settings.session_secret
        if identity is None:
            if not self._session_secret:
                self._session_secret = secrets.token_hex(32)
                print(
                    "DOCFLOW_SESSION_SECRET is not set; using a temporary session secret for this process."
                )
            self._ensure_seed_admin_user()
        self.service = DocumentService(
            self.settings,
            self.repository,
            self.template_store,
            build_qwen_provider(self.settings),
        )
        self.task_queue = DocumentTaskQueue(self.settings.ocr_worker_count, self.service.process_document)
        self.service.attach_task_queue(self.task_queue)
        self.release = ConsoleRelease(self, identity) if identity else None
        if self.release is None:
            self.task_queue.start()
        # Never replay uncertain work from a previous process during startup.
        self.recovered_documents = []
        templates = MODULE_DIR / "templates"
        self.template_env = Environment(
            loader=ReleaseLoader(templates, identity.sha) if identity else FileSystemLoader(templates),
            autoescape=select_autoescape(["html", "xml"]),
        )
        self.template_env.filters["tojson_pretty"] = lambda value: json.dumps(
            value, ensure_ascii=False, indent=2
        )
        self.template_env.globals["ui_label"] = ui_label
        self.template_env.globals["current_admin_user"] = current_admin_user
        self.template_env.globals["console_navigation"] = CONSOLE_NAVIGATION
        self.template_env.globals["navigation_groups"] = NAVIGATION_GROUPS
        self.template_env.globals["navigation_for_user"] = self._business_module_navigation
        self.template_env.globals["mobile_navigation_for_user"] = (
            self._business_module_mobile_navigation_for_user
        )
        self._prepare_management_templates()
        self.project_modules = self._build_project_modules()
        self.automation_virtual_task_state: dict[str, dict[str, Any]] = {}
        # Original carrier pages execute on www.boyi.homes.  Keep the short-lived
        # ticket and the resulting capability server-side so the Console session
        # cookie is never shared with that independent origin.
        self._original_page_state_lock = threading.Lock()
        self._original_page_tickets = self.release.tickets if self.release else {}
        self._original_page_capabilities = self.release.capabilities if self.release else {}
        self.routes = ConsoleRouteDispatcher()

    def _prepare_management_templates(self) -> None:
        # Compile code once before serving concurrent first-page requests.
        # This renders no user data and does not warm any business cache.
        for name in (
            "base.html", "automation.html",
            "_automation_extension_install_dialog.html",
        ):
            self.template_env.get_template(name)

    def _ensure_seed_admin_user(self) -> None:
        if self.repository.count_admin_users() > 0:
            return
        username = self.settings.admin_seed_username
        password = self.settings.admin_seed_password
        if not username or not password:
            print(
                "No admin user exists. Set DOCFLOW_ADMIN_USERNAME and DOCFLOW_ADMIN_PASSWORD "
                "before starting the console to create the first admin account."
            )
            return
        self.repository.create_admin_user(
            username=username,
            display_name="系统管理员",
            password_hash=hash_admin_password(password),
            is_active=True,
            role="super_admin",
        )
        print("Created the first admin account from DOCFLOW_ADMIN_USERNAME.")

    def run(self) -> None:
        _validate_console_service_identity()
        handler = self._build_handler()
        server = ConsoleHTTPServer((self.settings.host, self.settings.port), handler)
        print(
            f"Logistics Agent local console: http://{self.settings.host}:{self.settings.port} "
            f"(Qwen workers={self.settings.ocr_worker_count})"
        )
        if self.recovered_documents:
            print(f"Recovered queued documents: {self.recovered_documents}")
        previous_signal = None
        try:
            if self.release is None:
                read_metrics.start_writer(self.settings.runtime_dir / "logs" / "reads")
            else:
                # systemd sends SIGTERM after the old slot has been drained.
                # Wait for handlers and unlink this process's control socket.
                server.daemon_threads = False
                if self.release.identity.role == "active":
                    self.release.transition("activate")
                if threading.current_thread() is threading.main_thread():
                    def shutdown(signum, frame):
                        threading.Thread(target=server.shutdown, daemon=True).start()

                    previous_signal = signal.signal(signal.SIGTERM, shutdown)
                self.release.control.start()
            server.serve_forever()
        finally:
            if self.release:
                self.release.close()
            server.server_close()
            self.task_queue.stop()
            if previous_signal is not None:
                signal.signal(signal.SIGTERM, previous_signal)

    def _build_handler(self):
        app = self

        class RequestHandler(BaseHTTPRequestHandler):
            release = getattr(app, "release", None)

            @admitted
            def do_GET(self) -> None:
                route = read_metrics.route_name(self.path)
                with read_metrics.trace(route, self.headers.get("X-Request-ID")) as record:
                    self.read_trace = record
                    try:
                        app.handle_get(self)
                    except (BrokenPipeError, ConnectionResetError):
                        if record is None:
                            raise
                        record["status"] = 499
                    finally:
                        self.read_trace = None

            def send_response(self, code, message=None):
                super().send_response(code, message)
                record = getattr(self, "read_trace", None)
                if record is not None:
                    record["status"] = int(code)
                    self.send_header("X-Request-ID", record["id"])

            @admitted
            def do_POST(self) -> None:
                app.handle_post(self)

            @admitted
            def do_PUT(self) -> None:
                app.handle_proxy_write(self, "PUT")

            @admitted
            def do_PATCH(self) -> None:
                app.handle_proxy_write(self, "PATCH")

            @admitted
            def do_DELETE(self) -> None:
                app.handle_proxy_write(self, "DELETE")

            def log_message(self, fmt: str, *args) -> None:
                return

        return RequestHandler

    def handle_proxy_write(self, handler: BaseHTTPRequestHandler, method: str) -> None:
        _CURRENT_ADMIN_USER.set(None)
        parsed = urlparse(handler.path)
        if self._handle_isolated_original_page_request(handler, parsed, method=method):
            return
        if self._active_original_page_proxy_disabled(handler, parsed.path):
            return
        if not self._ensure_authorized(handler):
            return
        self._send_json(
            handler,
            HTTPStatus.NOT_FOUND,
            {"ok": False, "message": "代理路径不存在。", "error_code": "INVALID_PROXY_PATH"},
        )

    def handle_get(self, handler: BaseHTTPRequestHandler) -> None:
        _CURRENT_ADMIN_USER.set(None)
        parsed = urlparse(handler.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)

        if self._handle_isolated_original_page_request(handler, parsed, method="GET"):
            return

        if path == "/line-camera":
            self._send_html(handler, self.template_env.get_template("line_camera.html").render())
            return
        if path.startswith("/static/"):
            relpath = path[len("/static/") :]
            self._serve_static_file(handler, relpath)
            return
        if path == "/login":
            self._render_login(handler, query)
            return
        if self._active_original_page_proxy_disabled(handler, parsed.path):
            return
        with read_metrics.stage("auth_ms"):
            allowed = self._ensure_authorized(handler)
        if not allowed:
            return
        if path.startswith("/original-pages/") and path.endswith("/launch"):
            provider = path[len("/original-pages/") : -len("/launch")].strip("/")
            self._mint_isolated_original_page_ticket(handler, provider)
            return
        if self.routes.handle_get(self, handler, path, parsed.path, query):
            return

        if path in {"/", "/portal"}:
            self._render_portal(handler, query)
            return
        if path == "/monitoring/summary":
            self._handle_monitoring_summary(handler, query)
            return
        if path == "/monitoring/daily-sign":
            self._handle_monitoring_daily_sign(handler, query)
            return
        if path == "/monitoring/stream":
            self._handle_monitoring_stream(handler, query)
            return
        if path == "/monitoring/detail-link":
            self._handle_monitoring_detail_link(handler, query)
            return
        if path in {"/ocr", "/workspaces/ocr"}:
            self._render_ocr_workspace(handler, query)
            return
        if path == "/ocr/boyi/frame":
            frame_query = dict(query)
            frame_query["boyi_frame"] = ["1"]
            self._render_ocr_workspace(handler, frame_query)
            return
        if path == "/receipts":
            self._render_receipts(handler, query)
            return
        if path == "/modules/customer-service":
            self._render_customer_service(handler, query)
            return
        if path == "/customer-service/problems/attachments/preview":
            self._handle_customer_service_attachment_preview(handler, query)
            return
        if path == "/customer-service/problem-settings":
            self._handle_customer_service_problem_settings_get(handler)
            return
        if path == "/receipts/data":
            self._handle_receipts_data(handler, query)
            return
        if path == "/receipts/download-images":
            self._handle_receipts_image_archive(handler, query)
            return
        if path.startswith("/receipts/attachments/"):
            self._handle_receipt_attachment(handler, path, query)
            return
        if self._active_original_page_proxy_disabled(handler, parsed.path):
            return
        if path.startswith("/receipts/"):
            self._handle_receipt_detail(handler, path)
            return
        if path == "/dispatch":
            self._render_dispatch(handler, query)
            return
        if path == "/tracking":
            self._render_tracking(handler, query)
            return
        if path == "/waybills":
            self._render_waybills(handler, query)
            return
        if path == "/line-haul-contacts":
            self._render_line_haul_contacts(handler, query)
            return
        if path in {"/automations", "/workspaces/automations"}:
            self._render_automations(handler, query)
            return
        if path.startswith("/automation-accounts/") and path.endswith("/status"):
            self._handle_automation_account_status_get(handler, path, query)
            return
        if path == "/automation-accounts/statuses":
            self._handle_automation_accounts_statuses_get(handler, query)
            return
        if path == "/automation-accounts":
            self._render_automation_accounts(handler, query)
            return
        if path == "/settings/accounts":
            self._render_admin_accounts(handler, query)
            return
        if path == "/templates/new":
            self._render_template_editor(handler, None, query)
            return
        if path.startswith("/templates/") and path.endswith("/edit"):
            template_name = unquote(path[len("/templates/") : -len("/edit")].strip("/"))
            if not template_name:
                self._send_text(handler, HTTPStatus.NOT_FOUND, "Template not found.")
                return
            self._render_template_editor(handler, template_name, query)
            return
        if path.startswith("/modules/"):
            slug = path[len("/modules/") :].strip("/")
            if not slug:
                self._send_text(handler, HTTPStatus.NOT_FOUND, "Module not found.")
                return
            self._render_module(handler, slug, query)
            return
        if path == "/automations/tasks/output":
            self._handle_automation_task_output(handler, query)
            return
        if path.startswith("/documents/") and path.endswith("/export.json"):
            document_id = self._parse_document_id(path)
            if document_id is None:
                self._send_text(handler, HTTPStatus.NOT_FOUND, "Document not found.")
                return
            self._export_document_json(handler, document_id)
            return
        if path.startswith("/documents/"):
            document_id = self._parse_document_id(path)
            if document_id is None:
                self._send_text(handler, HTTPStatus.NOT_FOUND, "Document not found.")
                return
            self._render_document(handler, document_id, query)
            return
        if path.startswith("/runtime/"):
            relpath = path[len("/runtime/") :]
            self._serve_runtime_file(handler, relpath)
            return
        self._send_text(handler, HTTPStatus.NOT_FOUND, "Not found")

    def handle_post(self, handler: BaseHTTPRequestHandler) -> None:
        _CURRENT_ADMIN_USER.set(None)
        parsed = urlparse(handler.path)
        path = parsed.path.rstrip("/") or "/"

        if self._handle_isolated_original_page_request(handler, parsed, method="POST"):
            return
        if path.startswith("/api/driver/v1/"):
            from console.services.driver_delivery import handle
            handle(self, handler, path, public=True)
            return
        if path == "/line-camera/signal":
            from console.line_camera import camera_request
            camera_request(self, handler)
            return
        if path == "/login":
            self._handle_login(handler)
            return
        if self._active_original_page_proxy_disabled(handler, parsed.path):
            return
        if not self._ensure_authorized(handler):
            return
        query = parse_qs(parsed.query)
        if self.routes.handle_post(self, handler, path, parsed.path, query):
            return
        if path == "/logout":
            self._handle_logout(handler)
            return
        if path == "/settings/profile/avatar":
            self._handle_admin_avatar_upload(handler)
            return
        if path == "/settings/accounts/create":
            self._handle_admin_account_create(handler)
            return
        if path.startswith("/settings/accounts/") and path.endswith("/toggle"):
            self._handle_admin_account_toggle(handler, path)
            return
        if path.startswith("/settings/accounts/") and path.endswith("/reset-password"):
            self._handle_admin_account_reset_password(handler, path)
            return
        if self._handle_automation_account_post(handler, path):
            return

        if path == "/customer-service/problem-settings":
            self._handle_customer_service_problem_settings_post(handler)
            return
        if path == "/customer-service/problems/detail":
            self._handle_customer_service_problem_agent_action(handler, "detail")
            return
        if path == "/customer-service/problems/mark-read":
            self._handle_customer_service_problem_agent_action(handler, "mark_read")
            return
        if path == "/customer-service/problems/reply":
            self._handle_customer_service_problem_agent_action(handler, "reply")
            return
        if path == "/customer-service/problems/publish":
            self._handle_customer_service_problem_agent_action(handler, "publish")
            return
        if path == "/customer-service/problems/attachments/upload":
            self._handle_customer_service_attachment_upload(handler)
            return

        if path == "/tracking/query":
            self._handle_tracking_query(handler)
            return
        if path == "/receipts/sync":
            self._handle_receipts_sync(handler)
            return
        if path.startswith("/receipts/") and path.endswith("/audit"):
            self._handle_receipt_audit(handler, path)
            return
        if self._active_original_page_proxy_disabled(handler, parsed.path):
            return
        if path.startswith("/ocr/yunda/"):
            self._send_json(
                handler,
                HTTPStatus.GONE,
                {
                    "ok": False,
                    "error_code": "ACTIVE_ORIGINAL_PAGE_DISABLED",
                    "message": "韵达活动原页与写动作已停用；请使用本地图片识别、手工运单或控制平面命令。",
                },
            )
            return
        if path in {"/upload", "/ocr/upload"}:
            self._handle_upload(handler)
            return
        if path == "/waybills/quote-options":
            self._handle_quote_options(handler)
            return
        if path == "/waybills/manual":
            self._handle_manual_waybill(handler)
            return
        if path.startswith("/waybills/") and path.endswith("/status"):
            waybill_id = self._parse_document_id(path)
            if waybill_id is None:
                self._send_text(handler, HTTPStatus.NOT_FOUND, "Not found")
                return
            self._handle_waybill_status_update(handler, waybill_id)
            return
        if path == "/line-haul-contacts/create":
            self._handle_line_haul_contact_create(handler)
            return
        if path == "/line-haul-contacts/import-paste":
            self._handle_line_haul_contact_import_paste(handler)
            return
        if path.startswith("/line-haul-contacts/") and path.endswith("/update"):
            self._handle_line_haul_contact_update(handler, path)
            return
        if path == "/line-haul-contacts/company/rename":
            self._handle_line_haul_company_rename(handler)
            return
        if path.startswith("/line-haul-contacts/") and path.endswith("/delete"):
            self._handle_line_haul_contact_delete(handler, path)
            return
        if path == "/templates/select":
            self._handle_template_select(handler)
            return
        if path == "/templates/save":
            self._handle_template_save(handler)
            return
        if path == "/automations/tasks/run-now":
            self._handle_automation_task_run_now(handler)
            return
        if path == "/automations/tasks/cancel":
            self._handle_automation_task_cancel(handler)
            return
        if path.startswith("/documents/") and path.endswith("/review"):
            document_id = self._parse_document_id(path)
            if document_id is None:
                self._send_text(handler, HTTPStatus.NOT_FOUND, "Document not found.")
                return
            self._handle_review(handler, document_id)
            return
        if path.startswith("/documents/") and path.endswith("/reprocess"):
            document_id = self._parse_document_id(path)
            if document_id is None:
                self._send_text(handler, HTTPStatus.NOT_FOUND, "Document not found.")
                return
            self._handle_reprocess(handler, document_id)
            return
        if path.startswith("/documents/") and path.endswith("/delete"):
            document_id = self._parse_document_id(path)
            if document_id is None:
                self._send_text(handler, HTTPStatus.NOT_FOUND, "Document not found.")
                return
            self._handle_delete(handler, document_id)
            return
        self._send_text(handler, HTTPStatus.NOT_FOUND, "Not found")

    def _render_portal(self, handler: BaseHTTPRequestHandler, query: dict) -> None:
        template = self.template_env.get_template("portal.html")
        body = template.render(
            app_title=self.settings.app_title,
            message=query.get("message", [""])[0],
            message_kind=query.get("kind", ["info"])[0],
            settings=self.settings,
        )
        self._send_html(handler, body)


if __name__ == "__main__":
    load_console_environment()
    _validate_console_service_identity()
    LocalDocFlowApp().run()
