"""Closed MCP tools for the Console's trusted, same-origin HTTP adapter.

Routes select a constant callable. URL components, query values and fixed
sub-actions become named MCP arguments. The authorized request, multipart
stream, principal and response writer stay on the server. No tool here is
addressable by a browser-supplied tool name or exported to a private client.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from console.services.ai_service import _ai_service, _render_ai_service
from console.services.page_extensions import list_extensions, open_extension
from console.services.platform_reports import platform_reports_query, render_platform_reports
from console.services.warehouse_ingest import sync_events
from shared.mcp_execution import ToolRejected, ToolSet, call_request

_TOOLS = ToolSet()

# Read-only business effects, independently of HTTP verb. Mixed tools
# (workbench, lifecycle, platform writes) never promise read-only execution.
_READ_POST = frozenset({
    "open_extension", "customer_service_ai_status", "customer_service_problem_live_query",
    "customer_service_ai_suggest", "tracking_query", "quote_options", "receipt_share_preview",
    "fee_quote", "handbook_try", "platform_reports_query",
})



def _schema(field: str) -> dict[str, Any]:
    if field == "query":
        return {"type": "object", "additionalProperties": {"type": "array", "items": {"type": "string"}}}
    if field in {"revoke", "audit", "assets", "inspect_only"}:
        return {"type": "boolean"}
    if field in {"waybill_id", "document_id", "share_id", "reminder_id"}:
        return {"type": ["integer", "null"]}
    return {"type": ["string", "null"]}


def _key(target: str) -> str:
    return target.removeprefix("_handle_").lstrip("_").replace(".", "_")


class PageTool:
    """One code-owned endpoint. Preserve positional and keyword-only signatures."""

    def __init__(self, verb: str, target: str | Callable, *fields: str, optional: tuple[str, ...] = ()):
        self.fields = fields
        key = _key(target if isinstance(target, str) else target.__name__)
        self.name = f"page.{verb}.{key}"
        self._target = target
        _TOOLS.register(
            self.name, self._execute,
            description=f"后台 {verb.upper()} {key}，沿用该页面的访问、账号和表单校验，结果写入当前响应。",
            read_only=(key != "mint_isolated_original_page_ticket" if verb == "get" else key in _READ_POST),
            schema={
                "type": "object", "additionalProperties": False,
                "properties": {field: _schema(field) for field in fields},
                "required": [field for field in fields if field not in optional],
            },
        )

    def __call__(self, application, handler, *args, **kwargs):
        positional = self.fields[:len(args)]
        if len(positional) != len(args) or set(positional).intersection(kwargs):
            raise ToolRejected("MCP_ARGUMENTS_INVALID")
        request = call_request(self.name, {**dict(zip(positional, args)), **kwargs})
        return _TOOLS.call(request, context=(application, handler, positional))

    def _execute(self, context, arguments):
        app, handler, positional = context
        args = [arguments.pop(field) for field in positional]
        if callable(self._target):
            return self._target(app, handler, *args, **arguments)
        # Both component and method names come exclusively from the fixed
        # declarations below, never a request path or a plugin manifest.
        owner, _, method = self._target.rpartition(".")
        receiver = getattr(app, owner) if owner else app
        return getattr(receiver, method)(handler, *args, **arguments)


def page_catalog():
    """For offline inventory and tests only. There is no public tools/list route."""
    return _TOOLS.list_tools(lambda _: True)


def _driver_delivery(app, handler, path):
    from console.services.driver_delivery import handle
    return handle(app, handler, path)


def _driver_api(app, handler, path):
    from console.services.driver_delivery import handle
    return handle(app, handler, path, public=True)


def _waybill_order_camera(app, handler):
    from console.line_camera import camera_request

    # The broker checks the request origin. A phone can only use the public
    # signalling tool, never this owner scope or the order's signed MCP tool.
    context = app._control_plane_read_context(handler)
    if context is None:
        return
    user = handler.current_admin_user
    if not app._is_super_admin_user(user) and "waybill.write:operate" not in user.get("access_permissions", ()):
        app._send_json(handler, 403, {"ok": False, "message": "需要运单录入操作权限。"})
        return
    return camera_request(app, handler, owner="order:" + context["actor"]["actor_id"])


def _line_camera_signal(app, handler):
    from console.line_camera import camera_request
    return camera_request(app, handler)


def _order_prefill_download(app, handler):
    from console.services.browser_extension_package import serve_order_prefill_package
    return serve_order_prefill_package(app, handler)


def _extension_download(app, handler):
    from console.services.browser_extension_package import serve_ronghui_extension_package
    return serve_ronghui_extension_package(app, handler)


def _electronic_labels(app, handler, path, query):
    from console.services.electronic_labels import dispatch
    return dispatch(app, handler, path, query)


def _line_waybills(app, handler, path, query):
    from console.services.line_waybills import dispatch
    return dispatch(app, handler, path, query, write=False)


def _line_waybills_write(app, handler, path, query):
    from console.services.line_waybills import dispatch
    return dispatch(app, handler, path, query, write=True)


def _finance_pickups(app, handler, path, query):
    from console.services.finance_pickups import dispatch_pickups
    return dispatch_pickups(app, handler, path, query, write=False)


def _finance_pickups_write(app, handler, path, query):
    from console.services.finance_pickups import dispatch_pickups
    return dispatch_pickups(app, handler, path, query, write=True)


def _finance_workbench(app, handler, path, query):
    from console.services.finance_workbench import dispatch
    return dispatch(app, handler, path, query, write=False)


def _finance_workbench_write(app, handler, path, query):
    from console.services.finance_workbench import dispatch
    return dispatch(app, handler, path, query, write=True)


class Get:
    list_extensions = PageTool("get", list_extensions, "page")
    render_ai_service = PageTool("get", _render_ai_service)
    automation_account_status_get = PageTool("get", "_handle_automation_account_status_get", "path", "query")
    automation_accounts_statuses_get = PageTool("get", "_handle_automation_accounts_statuses_get", "query")
    automation_invocations_get = PageTool("get", "_handle_automation_invocations_get", "automation_id")
    automation_plugin_flow_data = PageTool("get", "_handle_automation_plugin_flow_data", "automation_id")
    automation_plugin_settings_asset = PageTool("get", "_handle_automation_plugin_settings_asset", "automation_id", "asset_path")
    automation_task_output = PageTool("get", "_handle_automation_task_output", "query")
    complaint_cases = PageTool("get", "_handle_complaint_cases", "query")
    customer_service_ai_stats = PageTool("get", "_handle_customer_service_ai_stats")
    customer_service_ai_templates = PageTool("get", "_handle_customer_service_ai_templates")
    customer_service_attachment_preview = PageTool("get", "_handle_customer_service_attachment_preview", "query")
    customer_service_problem_settings_get = PageTool("get", "_handle_customer_service_problem_settings_get")
    delivery_bills_get = PageTool("get", "_handle_delivery_bills_get", "action", "query", "item_id", optional=("item_id",))
    export_document_json = PageTool("get", "_export_document_json", "document_id")
    fee_drafts = PageTool("get", "_handle_fee_drafts", "action", "job_id", "query", optional=("job_id", "query"))
    fee_quote = PageTool("get", "_handle_fee_quote", "action", "query", optional=("query",))
    fee_rules_get = PageTool("get", "_handle_fee_rules_get", "rule_id")
    fee_rules_source_page = PageTool("get", "_handle_fee_rules_source_page", "query")
    finance_export = PageTool("get", "_handle_finance_export", "kind", "query")
    finance_ledger_get = PageTool("get", "_handle_finance_ledger_get", "action", "query", "target", optional=("target",))
    handbook_get = PageTool("get", "_handle_handbook_get", "entry_id", "query", optional=("query",))
    knowledge_sources = PageTool("get", "_handle_knowledge_sources", "action", "reminder_id")
    legacy_business_modules_data = PageTool("get", "_handle_legacy_business_modules_data", "module_code", "audit", optional=("module_code", "audit"))
    llm_settings_get = PageTool("get", "llm_settings.get", "action")
    llm_settings_performance = PageTool("get", "llm_settings.performance", "query")
    llm_settings_render = PageTool("get", "llm_settings.render", "query")
    manual_waybill_edit_data = PageTool("get", "_handle_manual_waybill_edit_data", "waybill_id", "query")
    manual_waybill_edit_history = PageTool("get", "_handle_manual_waybill_edit_history", "waybill_id", "query")
    mint_isolated_original_page_ticket = PageTool("get", "_mint_isolated_original_page_ticket", "provider")
    monitoring_daily_sign = PageTool("get", "_handle_monitoring_daily_sign", "query")
    monitoring_detail_link = PageTool("get", "_handle_monitoring_detail_link", "query")
    monitoring_items = PageTool("get", "_handle_monitoring_items", "query")
    monitoring_stream = PageTool("get", "_handle_monitoring_stream", "query")
    monitoring_summary = PageTool("get", "_handle_monitoring_summary", "query")
    platform_bills = PageTool("get", "_handle_platform_bills", "platform", "query")
    receipt_attachment = PageTool("get", "_handle_receipt_attachment", "path", "query")
    receipt_detail = PageTool("get", "_handle_receipt_detail", "path")
    receipt_share_access_code = PageTool("get", "_handle_receipt_share_access_code", "query")
    receipt_share_naming_example = PageTool("get", "_handle_receipt_share_naming_example", "query")
    receipt_share_space = PageTool("get", "_handle_receipt_share_space", "query")
    receipt_share_image = PageTool("get", "_handle_receipt_share_image", "query")
    receipt_share_senders = PageTool("get", "_handle_receipt_share_senders", "query")
    receipt_shares_data = PageTool("get", "_handle_receipt_shares_data", "query")
    receipts_data = PageTool("get", "_handle_receipts_data", "query")
    receipts_image_archive = PageTool("get", "_handle_receipts_image_archive", "query")
    render_admin_accounts = PageTool("get", "_render_admin_accounts", "query")
    render_automation_accounts = PageTool("get", "_render_automation_accounts", "query")
    render_automation_plugin_flow = PageTool("get", "_render_automation_plugin_flow", "automation_id")
    render_automation_plugin_settings = PageTool("get", "_render_automation_plugin_settings", "automation_id", "query")
    render_automations = PageTool("get", "_render_automations", "query", "open_task_id", optional=("open_task_id",))
    render_complaint_cases = PageTool("get", "_render_complaint_cases")
    render_customer_service = PageTool("get", "_render_customer_service", "query")
    render_delivery_bills = PageTool("get", "_render_delivery_bills")
    render_delivery_scan = PageTool("get", "_render_delivery_scan")
    render_dispatch = PageTool("get", "_render_dispatch", "query")
    render_document = PageTool("get", "_render_document", "document_id", "query")
    render_finance = PageTool("get", "_render_finance", "query")
    render_handbook = PageTool("get", "_render_handbook")
    render_platform_reports = PageTool("get", render_platform_reports)
    render_harness = PageTool("get", "_render_harness", "query")
    render_line_haul_contacts = PageTool("get", "_render_line_haul_contacts", "query")
    render_module = PageTool("get", "_render_module", "slug", "query")
    render_ocr_workspace = PageTool("get", "_render_ocr_workspace", "query")
    render_platform_bills = PageTool("get", "_render_platform_bills", "platform")
    render_portal = PageTool("get", "_render_portal", "query")
    render_receipt_shares = PageTool("get", "_render_receipt_shares", "query")
    render_receipts = PageTool("get", "_render_receipts", "query")
    render_reviews = PageTool("get", "_render_reviews")
    render_template_editor = PageTool("get", "_render_template_editor", "template_name", "query")
    render_tracking = PageTool("get", "_render_tracking", "query")
    render_warehouse_monitor = PageTool("get", "_render_warehouse_monitor", "query")
    render_waybills = PageTool("get", "_render_waybills", "query")
    render_xinxiang = PageTool("get", "_render_xinxiang")
    reviews_list = PageTool("get", "_handle_reviews_list")
    warehouse_monitor_lookup = PageTool("get", "_handle_warehouse_monitor_lookup", "query")
    warehouse_monitor_video_link = PageTool("get", "_handle_warehouse_monitor_video_link")
    waybill_export = PageTool("get", "_handle_waybill_export", "query")
    waybill_photo_image = PageTool("get", "_handle_waybill_photo_image", "query")
    waybill_photos = PageTool("get", "_handle_waybill_photos", "query")
    waybill_print_data = PageTool("get", "_handle_waybill_print_data", "waybill_id", "query")
    wechat_login_status = PageTool("get", "_handle_wechat_login_status", "login_id")
    xinxiang = PageTool("get", "_handle_xinxiang", "action", "query")
    driver_delivery = PageTool("get", _driver_delivery, "path")
    extension_download = PageTool("get", _extension_download)
    order_prefill_download = PageTool("get", _order_prefill_download)
    line_waybills = PageTool("get", _line_waybills, "path", "query")
    electronic_labels = PageTool("get", _electronic_labels, "path", "query")
    finance_pickups = PageTool("get", _finance_pickups, "path", "query")
    finance_workbench = PageTool("get", _finance_workbench, "path", "query")


class Post:
    open_extension = PageTool("post", open_extension, "page")
    ai_service = PageTool("post", _ai_service, "path")
    sync_events = PageTool("post", sync_events)
    admin_account_create = PageTool("post", "_handle_admin_account_create")
    admin_account_reset_password = PageTool("post", "_handle_admin_account_reset_password", "path")
    admin_account_role = PageTool("post", "_handle_admin_account_role", "path")
    admin_account_toggle = PageTool("post", "_handle_admin_account_toggle", "path")
    admin_avatar_upload = PageTool("post", "_handle_admin_avatar_upload")
    automation_account_post = PageTool("post", "_handle_automation_account_post", "path")
    automation_plugin_configuration_save = PageTool("post", "_handle_automation_plugin_configuration_save", "automation_id")
    automation_plugin_flow_action = PageTool("post", "_handle_automation_plugin_flow_action", "automation_id", "action")
    automation_plugin_instance_action = PageTool("post", "_handle_automation_plugin_instance_action", "automation_id", "action")
    automation_plugin_package_upload = PageTool("post", "_handle_automation_plugin_package_upload", "automation_id", "inspect_only", "module", optional=("automation_id", "inspect_only", "module"))
    automation_plugin_schedule_save = PageTool("post", "_handle_automation_plugin_schedule_save", "automation_id")
    automation_plugin_settings_bridge = PageTool("post", "_handle_automation_plugin_settings_bridge", "automation_id")
    automation_quick_plugins_save = PageTool("post", "_handle_automation_quick_plugins_save")
    automation_task_cancel = PageTool("post", "_handle_automation_task_cancel")
    automation_task_run_now = PageTool("post", "_handle_automation_task_run_now")
    customer_service_ai_flag_auto_reply = PageTool("post", "_handle_customer_service_ai_flag_auto_reply")
    customer_service_ai_status = PageTool("post", "_handle_customer_service_ai_status")
    customer_service_ai_suggest = PageTool("post", "_handle_customer_service_ai_suggest")
    customer_service_ai_template_review = PageTool("post", "_handle_customer_service_ai_template_review", "template_id")
    customer_service_attachment_upload = PageTool("post", "_handle_customer_service_attachment_upload")
    customer_service_problem_agent_action = PageTool("post", "_handle_customer_service_problem_agent_action", "action")
    customer_service_problem_live_query = PageTool("post", "_handle_customer_service_problem_live_query")
    customer_service_problem_settings_post = PageTool("post", "_handle_customer_service_problem_settings_post")
    delete = PageTool("post", "_handle_delete", "document_id")
    delivery_bills_post = PageTool("post", "_handle_delivery_bills_post", "action", "item_id", optional=("item_id",))
    fee_drafts = PageTool("post", "_handle_fee_drafts", "action", "job_id", optional=("job_id",))
    fee_quote = PageTool("post", "_handle_fee_quote", "action")
    fee_rules_create = PageTool("post", "_handle_fee_rules_create")
    fee_rules_effective_dates = PageTool("post", "_handle_fee_rules_effective_dates")
    fee_rules_post = PageTool("post", "_handle_fee_rules_post", "rule_id", "action")
    feishu_approval_binding = PageTool("post", "_handle_feishu_approval_binding", "revoke")
    finance_ledger_post = PageTool("post", "_handle_finance_ledger_post", "action", "target", optional=("target",))
    finance_opening_import = PageTool("post", "_handle_finance_opening_import", "assets", optional=("assets",))
    finance_platform_statement = PageTool("post", "_handle_finance_platform_statement", "account_code", "step")
    finance_source_upload = PageTool("post", "_handle_finance_source_upload", "source_id")
    finance_statement_file = PageTool("post", "_handle_finance_statement_file", "account_code", "step")
    handbook_post = PageTool("post", "_handle_handbook_post", "entry_id", "action")
    handbook_try = PageTool("post", "_handle_handbook_try")
    platform_reports_query = PageTool("post", platform_reports_query)
    harness_message_post = PageTool("post", "_handle_harness_message_post")
    harness_plugin_action = PageTool("post", "_handle_harness_plugin_action")
    harness_session_create = PageTool("post", "_handle_harness_session_create")
    identity_binding_update = PageTool("post", "_handle_identity_binding_update", "binding_id", "revoke")
    identity_save = PageTool("post", "_handle_identity_save")
    mcp_client_control = PageTool("post", "_handle_mcp_client_control")
    knowledge_sources = PageTool("post", "_handle_knowledge_sources", "action", "reminder_id")
    line_haul_company_rename = PageTool("post", "_handle_line_haul_company_rename")
    line_haul_contact_create = PageTool("post", "_handle_line_haul_contact_create")
    line_haul_contact_delete = PageTool("post", "_handle_line_haul_contact_delete", "path")
    line_haul_contact_import_paste = PageTool("post", "_handle_line_haul_contact_import_paste")
    line_haul_contact_update = PageTool("post", "_handle_line_haul_contact_update", "path")
    llm_settings_post = PageTool("post", "llm_settings.post", "action")
    logout = PageTool("post", "_handle_logout")
    manual_waybill = PageTool("post", "_handle_manual_waybill")
    manual_waybill_link = PageTool("post", "_handle_manual_waybill_link", "waybill_id")
    manual_waybill_update = PageTool("post", "_handle_manual_waybill_update", "waybill_id")
    mobile_navigation_save = PageTool("post", "_handle_mobile_navigation_save")
    original_page_action = PageTool("post", "_handle_original_page_action", "action")
    person_save = PageTool("post", "_handle_person_save")
    quote_options = PageTool("post", "_handle_quote_options")
    waybill_order_camera = PageTool("post", _waybill_order_camera)
    waybill_order = PageTool("post", "_handle_waybill_order")
    receipt_audit = PageTool("post", "_handle_receipt_audit", "path")
    receipt_share_action = PageTool("post", "_handle_receipt_share_action", "share_id", "action")
    receipt_share_create = PageTool("post", "_handle_receipt_share_create")
    receipt_share_customer = PageTool("post", "_handle_receipt_share_customer")
    receipt_share_preview = PageTool("post", "_handle_receipt_share_preview")
    receipts_sync = PageTool("post", "_handle_receipts_sync")
    reprocess = PageTool("post", "_handle_reprocess", "document_id")
    review = PageTool("post", "_handle_review", "document_id")
    review_action = PageTool("post", "_handle_review_action", "request_id", "action")
    scan_preview_confirmation = PageTool("post", "_handle_scan_preview_confirmation")
    selection_preview_confirmation = PageTool("post", "_handle_selection_preview_confirmation")
    selection_preview_start = PageTool("post", "_handle_selection_preview_start")
    template_save = PageTool("post", "_handle_template_save")
    template_select = PageTool("post", "_handle_template_select")
    tracking_query = PageTool("post", "_handle_tracking_query")
    upload = PageTool("post", "_handle_upload")
    waybill_entry_extension_invoke = PageTool("post", "_handle_waybill_entry_extension_invoke", "slot", "handle")
    waybill_platform_print_log = PageTool("post", "_handle_waybill_platform_print_log", "waybill_id", "query")
    waybill_source_refresh = PageTool("post", "_handle_waybill_source_refresh")
    waybill_status_update = PageTool("post", "_handle_waybill_status_update", "waybill_id")
    wechat_device_update = PageTool("post", "_handle_wechat_device_update", "device_id", "revoke")
    wechat_login_action = PageTool("post", "_handle_wechat_login_action", "login_id", "action")
    wechat_login_create = PageTool("post", "_handle_wechat_login_create")
    driver_delivery = PageTool("post", _driver_delivery, "path")
    driver_api = PageTool("post", _driver_api, "path")
    line_camera_signal = PageTool("post", _line_camera_signal)
    line_waybills = PageTool("post", _line_waybills_write, "path", "query")
    finance_pickups = PageTool("post", _finance_pickups_write, "path", "query")
    finance_workbench = PageTool("post", _finance_workbench_write, "path", "query")
