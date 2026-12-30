"""FastAPI entrypoint for the logistics agent service."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import signal
import socket
import sys
import time
import uuid
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from logging.handlers import TimedRotatingFileHandler
from typing import Any

import psutil
from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr


PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
from shared.finance import FinanceRepository
from shared import read_performance as read_metrics
from agent.release_timing import MeasuredConnection, release_phase
from agent.read_performance import ReadMiddleware, sample_loop
from agent.release_activity import activity, admission, scheduled
from release_composition import AgentRelease, SlotAdmission
from shared.release_slot import SlotIdentity
from agent.ai_tasks import AITaskGateway
from agent.customer_service_ai import CustomerServiceAIService
from agent.plugin_flow_editor import PluginFlowEditor, PluginFlowEditorError
from shared.customer_service_ai import CustomerServiceAIRepository
from customer_service_ai_composition import build_customer_service_ai
from receipt_share_composition import ReceiptShareRuntime, build_receipt_share_runtime
from wechat_bot_composition import WeChatBotRuntime
from plugin_core_adapters.customer_auto_reply import bind_customer_service_ai
from shared.customer_service_ai import CustomerServiceAIError
from shared.ai_tasks.audit import AITaskAuditRepository
from shared.redaction import redact_text
from shared.contracts import api_failure, api_success
from agent.tms_runtime.routes import bind_direct_business_service
from business_composition import build_business_service
from agent.orchestration.page_extensions import PageExtensionHost
from plugin_core_adapters.warehouse import warehouse_status
from agent.boyi_mcp.client_controls import Controls as MCPClientControls
from agent.boyi_mcp.http import PrivateMCP, configure as configure_private_mcp
from plugin_core_adapters.waybill_query import prepare_waybill_sources, waybill_connection
from shared.runtime_events import (
    register_account_session_restored,
    register_finance_alert,
    register_tms_session_alert,
)
from shared.service_identity import (
    ConsoleIdentityError,
    ConsoleIdentityVerifier,
    validate_service_identity_secrets,
)


LOG_DIR = os.path.join(PROJECT_ROOT, "logs")

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
LOG_FORMAT = "%(asctime)s %(levelname)-5s %(name)-16s | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

WEBHOOK_TOKEN_HEADER = "X-Agent-Webhook-Token"


class RedactingFilter(logging.Filter):
    """Remove credentials from every message before it reaches a handler."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact_text(record.getMessage())
        record.args = ()
        return True


class RedactingFormatter(logging.Formatter):
    """Ensure exception tracebacks receive the same redaction policy."""

    def formatException(self, exc_info) -> str:  # noqa: N802
        return redact_text(super().formatException(exc_info))


def _configure_handler(handler: logging.Handler) -> logging.Handler:
    handler.addFilter(RedactingFilter())
    handler.setFormatter(RedactingFormatter(LOG_FORMAT, datefmt=DATE_FORMAT))
    return handler


def _make_handler(filename: str) -> TimedRotatingFileHandler:
    handler = TimedRotatingFileHandler(
        filename=os.path.join(LOG_DIR, filename),
        when="midnight",
        interval=1,
        backupCount=30,
        encoding="utf-8",
    )
    return _configure_handler(handler)


_logging_initialized = False


def setup_logging() -> None:
    global _logging_initialized
    if _logging_initialized:
        return
    _logging_initialized = True
    os.makedirs(LOG_DIR, exist_ok=True)

    root = logging.getLogger()
    root.setLevel(os.getenv("LOG_LEVEL", LOG_LEVEL).upper())

    console = _configure_handler(logging.StreamHandler(sys.stdout))
    root.addHandler(console)

    for logger_name, filename in (
        ("agent", "agent.log"),
        ("tools", "tools.log"),
        ("feishu", "feishu.log"),
    ):
        module_logger = logging.getLogger(logger_name)
        module_logger.addHandler(_make_handler(filename))
        module_logger.addHandler(console)
        module_logger.propagate = False

    for uvicorn_logger in ("uvicorn", "uvicorn.access", "uvicorn.error"):
        logging.getLogger(uvicorn_logger).addHandler(_make_handler("agent.log"))


logger = logging.getLogger("agent")


from agent.core import AgentCore
from agent.business_query import (
    AutomationOperationsQueryService,
    BusinessFinanceQueryService,
    MySQLAutomationOperationsRepository,
)
from agent.business_modules_api import create_business_module_router
from agent.fee_drafts_api import create_fee_drafts_router
from agent.fee_rules_api import create_fee_quotes_router, create_fee_rules_router
from agent.delivery_bills_api import balance_types_reader_for, create_delivery_bills_router, settlement_reader_for
from agent.handbook_api import create_handbook_router
from agent.ai_service.api import router as voice_router
from agent.handbook_try_api import create_handbook_try_router
from agent.knowledge_watch_api import create_knowledge_watch_router
from agent.review_api import create_review_router
from agent.automation_plugins.production import (
    ProductionAutomationPluginRuntime,
)
from agent.automation_plugins.management_api import create_automation_plugin_management_router
from agent.harness import HarnessError
from agent.harness_api import create_harness_router, harness_error_response
from agent.orchestration.automation_project_api import create_automation_project_router
from agent.orchestration.automation_project_entrypoints import (
    AutomationProjectEntrypoints,
    ServiceV2FeishuDispatcher,
    TrustedDynamicArgumentResolver,
)
from agent.orchestration.automation_project_policy_service import AutomationProjectPolicyService
from agent.orchestration.feishu_binding_service import FeishuBindingService
from agent.orchestration.service_v2_waybill_entry_extension_host import ServiceV2WaybillEntryExtensionHost
from agent.orchestration.models import (
    Actor,
    ActorType,
    OrchestrationError,
)
from agent.llm_settings import (
    LLMCompatibilityService,
    LLMSettingsError,
    LLMSettingsRepository,
)
from agent.http_security import INTERNAL_API_TOKEN_HEADER, authenticate_internal_request
from agent.execution_boundary import EXECUTION_CAPABILITY_HEADER, authorize_tms_target
from agent.phase7_resource_import import (
    import_phase7_resources,
    sync_reviewed_phase7_resource_metadata,
)
from agent.runtime_config import load_agent_environment
from harness_composition import build_read_only_harness_gateway, build_chat_text_queries
from shared.async_work import drain_future, drain_thread
from channel_composition import bind_dispatchers, prepare_gateway, start_channels
from database_composition import open_database
from plugin_composition import start_direct, start_plugins
from scheduler_composition import prepare_scheduler
from shared.identity_repository import IdentityRepository
from agent.identity_access import authorize_console_request
from agent.service_v2_process_runtime import (
    ServiceV2ProcessRuntime,
    service_v2_harness_conversations,
    service_v2_harness_status,
    service_v2_harness_tools,
)
from agent.scheduler import (
    begin_scheduler_release_activation,
    consume_scheduler_release_hold,
    hold_scheduler_for_slot,
    pause_scheduler_for_release,
    reload_scheduler,
    scheduler_release_hold_requested,
    scheduler_runtime_status,
)
from agent.tms_runtime import router as tms_router
from agent.api_contracts import validation_failure
from agent.tms_runtime.account_manager import get_account_manager
from agent.tms_runtime.errors import TMSAuthStateError
from agent.tms_runtime.monitoring import configure_feishu_operation
from agent.tms_runtime.routes import ensure_account_list_cache
from agent.tms_runtime.routes import update_account_list_cache_status
from agent.tms_runtime.session_broker import get_session_broker
from agent.workflow_resource_store import list_workflow_resources
from feishu.bot import (
    feishu_event_mode,
    gateway_enabled,
    websocket_enabled,
    websocket_lease_active,
)
from feishu.message_handler import (
    queue_bot_menu_payload,
    queue_im_message_payload,
)
from feishu.notify import (
    send_finance_anomaly_alert,
    send_tms_session_disconnected_alert,
)
from tools.feishu_cli_tool import feishu_operation
from tools.track_waybill_tool import run_track_waybill
from shared.orchestration_repository import (
    OrchestrationPersistenceError,
)
from shared.business_module_repository import BusinessModuleLifecycleService, BusinessModuleRepository


agent_core: AgentCore | None = None
customer_service_ai: "CustomerServiceAIService | None" = None
plugin_flow_editor: "PluginFlowEditor | None" = None
agent_handbook_service = None
fee_rule_repository = None
fee_draft_service = None
fee_quote_waybill_reader = None
delivery_bill_finance = None
delivery_settlement_reader = None
delivery_balance_types_reader = None
handbook_try_runtime = None
knowledge_watch_service = None
agent_review_service = None
receipt_share_runtime: "ReceiptShareRuntime | None" = None
wechat_bot_runtime: "WeChatBotRuntime | None" = None
automation_project_policy_service: AutomationProjectPolicyService | None = None
automation_plugin_runtime: ProductionAutomationPluginRuntime | None = None
automation_project_entrypoints: AutomationProjectEntrypoints | None = None
feishu_binding_service: FeishuBindingService | None = None
_start_time = time.time()
INSTANCE_ID = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
AGENT_INTERNAL_API_TOKEN = ""
CONSOLE_IDENTITY_VERIFIER: ConsoleIdentityVerifier | None = None
RELEASE_ACTIVATION_LOCK = asyncio.Lock()
TMS_SESSION_ALERT_STATUSES = {"pending_code", "expired", "logged_out", "error"}
TMS_SESSION_TRANSITION_ALERT_STATUSES = {"expired", "logged_out", "error"}
TRANSIENT_TMS_SESSION_ERROR_MARKERS = (
    "read timed out",
    "connect timeout",
    "connection timed out",
    "connection aborted",
    "connection reset",
    "connection refused",
    "failed to establish a new connection",
    "max retries exceeded",
    "name resolution",
    "network is unreachable",
    "remote disconnected",
    "temporarily unavailable",
    "temporary failure",
)
# A platform-side HTTP 5xx/429 while checking a saved session says nothing about
# whether the login itself expired; only alert once it persists for several rounds.
TMS_SESSION_SERVER_ERROR_PATTERN = re.compile(r"\b(?:5\d\d server error|429 client error)\b")
TMS_SESSION_SERVER_ERROR_ALERT_ROUNDS = 5


def _runtime() -> AgentCore:
    if agent_core is None:
        raise RuntimeError("Agent runtime is not initialized")
    return agent_core


def _automation_project_policies() -> AutomationProjectPolicyService:
    if automation_project_policy_service is None:
        raise RuntimeError("Automation project policy service is not initialized")
    return automation_project_policy_service


def _automation_project_entrypoint_service() -> AutomationProjectEntrypoints:
    if automation_project_entrypoints is None:
        raise RuntimeError("Automation project entrypoints are not initialized")
    return automation_project_entrypoints


def _feishu_bindings() -> FeishuBindingService:
    if feishu_binding_service is None:
        raise RuntimeError("Feishu binding service is not initialized")
    return feishu_binding_service


def _automation_plugins() -> ProductionAutomationPluginRuntime:
    if automation_plugin_runtime is None:
        raise RuntimeError("Automation plugin runtime is not initialized")
    return automation_plugin_runtime


def _automation_plugin_health() -> dict[str, Any]:
    runtime = automation_plugin_runtime
    if runtime is None:
        return {
            "ok": False,
            "broker": {"state": "stopped"},
            "catalog": {"ok": False},
            "generations": {"healthy": False},
            "error_code": "AUTOMATION_PLUGIN_RUNTIME_UNAVAILABLE",
        }
    try:
        if scheduler_release_hold_requested():
            return runtime.health_snapshot()
        return runtime.health()
    except Exception as exc:
        logger.error(
            "Automation plugin health failed error=%s",
            redact_text(exc),
        )
        return {
            "ok": False,
            "broker": {"state": "running" if runtime.started else "stopped"},
            "catalog": {"ok": False},
            "generations": {"healthy": False},
            "error_code": getattr(exc, "code", type(exc).__name__.upper())[:64],
        }


def _orchestration_connection(*, lease: bool = False):
    """Return a transaction-scoped MySQL connection; runtime never runs DDL."""

    import pymysql
    from shared.mysql_connection import mysql_tls_options

    return MeasuredConnection(
        host=os.getenv("AGENT_DB_HOST", "127.0.0.1"),
        port=int(os.getenv("AGENT_DB_PORT", "3306")),
        user=os.getenv("AGENT_DB_USER", "agent"),
        password=os.getenv("AGENT_DB_PASS", ""),
        database=os.getenv("AGENT_DB_NAME", "agent_db"),
        charset="utf8mb4",
        autocommit=False,
        **({"read_timeout": 10, "write_timeout": 10} if lease else {}),
        cursorclass=pymysql.cursors.DictCursor,
        **mysql_tls_options(os.getenv("AGENT_DB_SSL_CA")),
    )


def _actor_from_payload(
    payload: dict | None,
    actor_roles: list[str] | None,
    source: str,
    *,
    fallback_id: str = "legacy-api",
) -> Actor:
    values = payload if isinstance(payload, dict) else {}
    source_value = str(source or "legacy_api").strip()
    default_types = {
        "console": ActorType.CONSOLE_ADMIN,
        "feishu": ActorType.FEISHU_USER,
        "scheduler": ActorType.SCHEDULER,
        "webhook": ActorType.WEBHOOK,
        "system": ActorType.SYSTEM,
    }
    raw_type = str(values.get("actor_type") or default_types.get(source_value, ActorType.LEGACY_API).value)
    try:
        actor_type = ActorType(raw_type)
    except ValueError as exc:
        raise OrchestrationError("INVALID_ACTOR", "Unknown actor_type") from exc
    expected_type = default_types.get(source_value)
    if expected_type is not None and actor_type is not expected_type:
        raise OrchestrationError("ACTOR_SOURCE_MISMATCH", "Actor type does not match command source")
    roles_value = values.get("roles") if isinstance(values.get("roles"), list) else actor_roles or []
    return Actor(
        actor_type=actor_type,
        actor_id=str(values.get("actor_id") or fallback_id),
        roles=tuple(str(role) for role in roles_value),
        display_name=str(values.get("display_name") or ""),
        authenticated_by=str(values.get("authenticated_by") or ""),
    )


def _tms_session_monitor_interval_sec() -> int:
    raw = str(os.getenv("TMS_SESSION_MONITOR_INTERVAL_SEC") or "60").strip()
    try:
        return max(15, int(raw))
    except ValueError:
        return 60


def _tms_session_alert_key(status_payload: dict) -> str:
    profile = str(status_payload.get("profile") or "default").strip()
    account_id = str(status_payload.get("account_id") or "ronghui_default").strip()
    status = str(status_payload.get("status") or "").strip()
    reason = str(status_payload.get("last_error_summary") or "").strip()
    if not reason and status == "pending_code":
        reason = str(status_payload.get("pending_since") or "").strip()
    return f"{profile}:{account_id}:{status}:{reason[:200]}"


def _tms_session_alert_state_key(status_payload: dict) -> str:
    profile = str(status_payload.get("profile") or "default").strip()
    account_id = str(status_payload.get("account_id") or "ronghui_default").strip()
    status = str(status_payload.get("status") or "").strip()
    reason = str(status_payload.get("last_error_summary") or "").strip()
    if not reason and status == "pending_code":
        reason = str(status_payload.get("pending_since") or "").strip()
    return f"{profile}:{account_id}:{status}:{reason[:200]}"


def _is_transient_tms_session_error_text(text: str) -> bool:
    normalized = str(text or "").strip().lower()
    if not normalized:
        return False
    return any(marker in normalized for marker in TRANSIENT_TMS_SESSION_ERROR_MARKERS)


def _is_transient_tms_session_status(status_payload: dict) -> bool:
    status = str(status_payload.get("status") or "").strip()
    if status != "error":
        return False
    reason = str(status_payload.get("last_error_summary") or "").strip()
    return _is_transient_tms_session_error_text(reason)


def _is_upstream_server_error_status(status_payload: dict) -> bool:
    if str(status_payload.get("status") or "").strip() != "error":
        return False
    # 百世没有自动登录，“异常”只表示这次菜单接口没能确认登录态（掉线是 expired）；2026-12-04
    # 晚间接口时好时坏，每次“已登录→异常”都推一条“请扫码重新登录”，实际登录态一直有效。
    if str(status_payload.get("system") or "").strip() == "best":
        return True
    reason = str(status_payload.get("last_error_summary") or "").strip().lower()
    return bool(TMS_SESSION_SERVER_ERROR_PATTERN.search(reason))


def _should_alert_tms_session_status(status_payload: dict) -> bool:
    if status_payload.get("auto_login_retryable"):
        return False
    if status_payload.get("auto_login_enabled") is False:
        return False
    if bool(status_payload.get("account_disabled")):
        return False
    status = str(status_payload.get("status") or "").strip()
    if status not in TMS_SESSION_ALERT_STATUSES:
        return False
    if _is_transient_tms_session_status(status_payload):
        return False
    return True


def _default_ronghui_status_payload(status_payload: dict) -> dict:
    payload = dict(status_payload)
    payload.setdefault("profile", "default")
    payload.setdefault("account_id", "ronghui_default")
    payload.setdefault("account_name", "TMS融辉默认账号")
    payload.setdefault("system", "ronghui")
    payload.setdefault("system_label", "TMS融辉")
    return payload


def _status_payload_with_account_context(account: dict, status_payload: dict) -> dict:
    payload = dict(status_payload or {})
    payload.setdefault("account_id", str(account.get("account_id") or "").strip())
    payload.setdefault(
        "account_name",
        str(account.get("account_name") or account.get("name") or payload.get("account_id") or "").strip(),
    )
    payload.setdefault("system", str(account.get("system") or "").strip())
    payload.setdefault("system_label", str(account.get("system_label") or payload.get("system") or "").strip())
    payload.setdefault("session_profile", str(account.get("session_profile") or "").strip())
    payload.setdefault("session_capable", bool(account.get("session_capable", False)))
    return payload


def _error_status_payload_for_account(account: dict, exc: Exception) -> dict:
    return _status_payload_with_account_context(
        account,
        {
            "status": "error",
            "label": "异常",
            "status_tone": "error",
            "authenticated": False,
            "pending_code": False,
            "last_validation_at": "",
            "last_error_summary": redact_text(exc)[:300],
            "authenticated_at": "",
            "pending_since": "",
            "expires_at": "",
        },
    )


def _account_alert_identity(status_payload: dict) -> str:
    account_id = str(status_payload.get("account_id") or "").strip()
    if account_id:
        return f"account:{account_id}"
    profile = str(status_payload.get("profile") or "default").strip()
    return f"profile:{profile}"


def _should_start_tms_session_alert_monitor() -> bool:
    if not websocket_enabled():
        return True
    return websocket_lease_active()


def _check_tms_account_session(
    account_manager,
    account: dict,
    account_list_snapshot: list[dict] | None = None,
) -> dict:
    if (
        not bool(account.get("is_active", True))
        or not bool(account.get("session_capable", False))
        or not bool(account.get("auto_login_enabled", False))
        or bool(account.get("auto_login_blocked", False))
    ):
        return {"monitored": False, "should_alert": False, "status_payload": {}, "previous": {}}

    account_id = str(account.get("account_id") or "").strip()
    if not account_id:
        return {"monitored": False, "should_alert": False, "status_payload": {}, "previous": {}}

    previous: dict = {}
    try:
        previous = account_manager.describe_status(account_id, validate=False)
        status_payload = account_manager.check_status_with_auto_login(account_id, force=True)
        status_payload = _status_payload_with_account_context(account, status_payload)
        with suppress(Exception):
            if account_list_snapshot is not None:
                ensure_account_list_cache(account_list_snapshot)
            update_account_list_cache_status(status_payload)
        status = str(status_payload.get("status") or "").strip()

        if status == "authenticated":
            return {
                "monitored": True,
                "should_alert": False,
                "status_payload": status_payload,
                "previous": previous,
            }

        return {
            "monitored": True,
            "should_alert": _should_alert_tms_session_status(status_payload),
            "status_payload": status_payload,
            "previous": previous,
        }
    except Exception as exc:
        if isinstance(exc, TMSAuthStateError) and exc.code == "BLOCKED_LOGIN":
            logger.info(
                "TMS session check skipped because the account is already being checked: account=%s",
                account_id,
            )
            return {
                "monitored": True,
                "check_skipped": True,
                "should_alert": False,
                "status_payload": _status_payload_with_account_context(account, previous),
                "previous": previous,
            }
        status_payload = _error_status_payload_for_account(account, exc)
        with suppress(Exception):
            if account_list_snapshot is not None:
                ensure_account_list_cache(account_list_snapshot)
            update_account_list_cache_status(status_payload)
        should_alert = _should_alert_tms_session_status(status_payload)
        if not should_alert:
            logger.info(
                "TMS session transient check error suppressed: account=%s reason=%s",
                status_payload.get("account_id") or "-",
                status_payload.get("last_error_summary") or "",
            )
        return {
            "monitored": True,
            "should_alert": should_alert,
            "status_payload": status_payload,
            "previous": previous,
        }


async def _monitor_tms_session_alerts(stop_event: asyncio.Event) -> None:
    """Poll enabled automation accounts and alert Feishu only when login needs attention."""
    last_alert_key_by_account: dict[str, str] = {}
    last_alert_state_key_by_account: dict[str, str] = {}
    server_error_rounds_by_account: dict[str, int] = {}
    interval_sec = _tms_session_monitor_interval_sec()

    while not stop_event.is_set():
        if not admission.enter("tms_monitor"):
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=interval_sec)
            continue
        try:
            account_manager = get_account_manager()
            accounts = await asyncio.to_thread(
                account_manager.list_accounts,
                include_status=True,
                validate=False,
                force=False,
            )
            for account in accounts:
                if not isinstance(account, dict):
                    continue
                check_result = await asyncio.to_thread(
                    _check_tms_account_session,
                    account_manager,
                    account,
                    accounts,
                )
                if not check_result.get("monitored"):
                    continue
                if check_result.get("check_skipped"):
                    continue
                status_payload = check_result.get("status_payload") or {}
                previous = check_result.get("previous") or {}
                status = str(status_payload.get("status") or "").strip()
                identity = _account_alert_identity(status_payload)

                if not _is_upstream_server_error_status(status_payload):
                    server_error_rounds_by_account.pop(identity, None)
                if status == "authenticated":
                    last_alert_key_by_account.pop(identity, None)
                    last_alert_state_key_by_account.pop(identity, None)
                    continue
                if not check_result.get("should_alert"):
                    continue
                if _is_upstream_server_error_status(status_payload):
                    rounds = server_error_rounds_by_account.get(identity, 0) + 1
                    server_error_rounds_by_account[identity] = rounds
                    if rounds < TMS_SESSION_SERVER_ERROR_ALERT_ROUNDS:
                        logger.info(
                            "TMS session server error deferred: account=%s rounds=%d/%d reason=%s",
                            status_payload.get("account_id") or "-",
                            rounds,
                            TMS_SESSION_SERVER_ERROR_ALERT_ROUNDS,
                            redact_text(str(status_payload.get("last_error_summary") or ""))[:200],
                        )
                        continue
                    if rounds > TMS_SESSION_SERVER_ERROR_ALERT_ROUNDS:
                        # Already alerted for this outage; the saved session still
                        # reads as authenticated, so transition checks would repeat it.
                        continue
                    status_payload = {**status_payload, "consecutive_server_errors": rounds}

                alert_key = _tms_session_alert_key(status_payload)
                alert_state_key = _tms_session_alert_state_key(status_payload)
                transition_alert_started = (
                    str(previous.get("status") or "").strip() == "authenticated"
                    and status in TMS_SESSION_TRANSITION_ALERT_STATUSES
                )
                if transition_alert_started or (
                    alert_key != last_alert_key_by_account.get(identity)
                    and alert_state_key != last_alert_state_key_by_account.get(identity)
                ):
                    sent = await asyncio.to_thread(send_tms_session_disconnected_alert, status_payload)
                    if sent:
                        logger.info(
                            "TMS session alert sent: account=%s status=%s reason=%s",
                            status_payload.get("account_id") or "-",
                            status,
                            redact_text(str(status_payload.get("last_error_summary") or ""))[:200],
                        )
                        last_alert_key_by_account[identity] = alert_key
                        last_alert_state_key_by_account[identity] = alert_state_key
                    else:
                        logger.warning(
                            "TMS session alert skipped or failed: account=%s status=%s",
                            status_payload.get("account_id") or "-",
                            status,
                        )
        except Exception:
            logger.warning("TMS session alert monitor failed", exc_info=True)
        finally:
            admission.leave("tms_monitor")

        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(stop_event.wait(), timeout=interval_sec)


async def _cancel_task(task: asyncio.Task) -> None:
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


def _clear_services() -> None:
    global AGENT_INTERNAL_API_TOKEN, CONSOLE_IDENTITY_VERIFIER, agent_core
    global automation_plugin_runtime, automation_project_policy_service, customer_service_ai
    global plugin_flow_editor, receipt_share_runtime, wechat_bot_runtime, agent_handbook_service, agent_review_service, fee_rule_repository
    global fee_quote_waybill_reader, fee_draft_service, delivery_bill_finance, delivery_settlement_reader
    global delivery_balance_types_reader
    global handbook_try_runtime, knowledge_watch_service
    global automation_project_entrypoints
    global feishu_binding_service
    AGENT_INTERNAL_API_TOKEN = ""
    CONSOLE_IDENTITY_VERIFIER = agent_core = None
    automation_plugin_runtime = automation_project_policy_service = customer_service_ai = None
    plugin_flow_editor = receipt_share_runtime = wechat_bot_runtime = agent_handbook_service = None
    agent_review_service = fee_rule_repository = fee_quote_waybill_reader = fee_draft_service = None
    delivery_bill_finance = delivery_settlement_reader = delivery_balance_types_reader = None
    handbook_try_runtime = knowledge_watch_service = None
    automation_project_entrypoints = feishu_binding_service = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Drain admitted work while its dependencies are still available. ExitStack
    # continues running the other callbacks even if one component cannot stop.
    services, calls = AsyncExitStack(), AsyncExitStack()
    identity = SlotIdentity.from_env("agent")
    app.state.release = release = AgentRelease(identity) if identity else None
    try:
        if release:
            services.callback(hold_scheduler_for_slot, False)
        await _start_agent(services, calls)
        logger.info("Agent service started instance_id=%s", INSTANCE_ID)
        read_metrics.start_writer(LOG_DIR)
        sampler = asyncio.create_task(sample_loop(), name="read-performance")
        services.push_async_callback(_cancel_task, sampler)
        yield
    finally:
        try:
            if release:
                await drain_thread(release.control.close)
            await drain_future(asyncio.create_task(calls.aclose()))
        finally:
            await drain_future(asyncio.create_task(services.aclose()))
            app.state.release = None
        logger.info("Agent service stopped")


async def _start_agent(services: AsyncExitStack, calls: AsyncExitStack) -> None:
    global AGENT_INTERNAL_API_TOKEN, CONSOLE_IDENTITY_VERIFIER, agent_core
    global automation_plugin_runtime, automation_project_policy_service, customer_service_ai
    global plugin_flow_editor, receipt_share_runtime, wechat_bot_runtime, agent_handbook_service, agent_review_service, fee_rule_repository
    global fee_quote_waybill_reader, fee_draft_service, delivery_bill_finance, delivery_settlement_reader
    global delivery_balance_types_reader
    global handbook_try_runtime, knowledge_watch_service
    global automation_project_entrypoints
    global feishu_binding_service
    load_agent_environment()
    setup_logging()
    internal_token = str(os.getenv("AGENT_INTERNAL_API_TOKEN", "") or "").strip()
    console_signing_secret = str(
        os.getenv("CONSOLE_AGENT_SIGNING_SECRET", "") or ""
    ).strip()
    validate_service_identity_secrets(
        internal_api_token=internal_token,
        console_signing_secret=console_signing_secret,
    )
    release = getattr(app.state, "release", None)
    standby = bool(release and release.standby)
    if release and release.identity.sha != _release_sha():
        raise RuntimeError("Managed Agent SHA does not match the release")
    with release_phase("open_database"):
        orchestration_connections, repository, lease = await open_database(
            services, _orchestration_connection, lambda: signal.raise_signal(signal.SIGTERM),
            standby=standby if release else None,
        )
    services.callback(_clear_services)
    AGENT_INTERNAL_API_TOKEN = internal_token
    CONSOLE_IDENTITY_VERIFIER = ConsoleIdentityVerifier(console_signing_secret)
    for bind, callback in (
        (register_tms_session_alert, send_tms_session_disconnected_alert),
        (register_finance_alert, send_finance_anomaly_alert),
        (configure_feishu_operation, feishu_operation),
    ):
        bind(callback)
        services.callback(bind, None)
    agent_core = AgentCore(
        direct_tool_runners={
            "track_waybill": run_track_waybill,
        }
    )
    runtime = _runtime()
    loop = asyncio.get_running_loop()
    logger.info("Agent service starting instance_id=%s pid=%s", INSTANCE_ID, os.getpid())

    services.push_async_callback(runtime.close)
    if release:
        release.bind_database(orchestration_connections, lease, runtime)
        if standby:
            await release.before_preparation(get_account_manager())
    with release_phase("runtime_init"):
        await runtime.init()
    runtime.memory.bind_schedule_reads(repository)
    core_catalog = runtime.registry
    with release_phase("start_plugins"):
        plugin_runtime, account_manager = await start_plugins(
            services, runtime, repository, _release_sha(), release=release, connection_factory=orchestration_connections,
            notify_wechat=lambda text: _wechat_bot().channel.send_admin_notice(text),
        )
    automation_plugin_runtime = plugin_runtime
    finance = FinanceRepository(orchestration_connections)
    business_finance_query = BusinessFinanceQueryService(finance)
    ai_task_gateway = AITaskGateway(runtime.llm, AITaskAuditRepository(runtime.memory.connection_factory))
    # Quote from a screenshot (Feishu/WeChat): the active model reads the address through the same gateway.
    from agent.screenshot_quote import ScreenshotQuoteService
    from feishu.screenshot_quote import bind_screenshot_quote
    screenshots = ScreenshotQuoteService(ai_task_gateway)
    bind_screenshot_quote(screenshots)
    services.callback(bind_screenshot_quote, None)
    customer_service_ai = build_customer_service_ai(runtime, ai_task_gateway)
    bind_customer_service_ai(customer_service_ai)
    services.callback(bind_customer_service_ai, None)
    customer_service_ai_repository = CustomerServiceAIRepository(runtime.memory.connection_factory)
    plugin_flow_editor = PluginFlowEditor(ai_task_gateway, sample_providers={
        "customer_problem_auto_reply_v2": lambda: customer_service_ai_repository.flow_samples(limit=200),
    })
    automation_operations_query = AutomationOperationsQueryService(
        MySQLAutomationOperationsRepository(runtime.memory.connection_factory)
    )
    runtime.configure_direct_readers({
        "query_business_finance": business_finance_query.run,
        "query_automation_operations": automation_operations_query.run,
    })
    with release_phase("direct_recovery"):
        direct_invocations = await start_direct(
            services, calls, repository, plugin_runtime, account_manager, lease, recover=not standby)
    runtime.configure_direct_readers({}, invocations=direct_invocations)
    business_service = build_business_service(
        catalog=core_catalog, plugin_catalog=plugin_runtime.catalog, invocations=direct_invocations)
    bind_direct_business_service(business_service)
    services.callback(bind_direct_business_service, None)
    # Customer share links: off unless the deployment's share settings file exists.
    receipt_share_runtime = build_receipt_share_runtime(
        connect=orchestration_connections.unpooled, business=business_service, loop=loop)
    if receipt_share_runtime is not None:
        services.push_async_callback(receipt_share_runtime.stop)
        if not release:
            receipt_share_runtime.start()
    project_policy_service = AutomationProjectPolicyService(
        repository,
        plugin_runtime.catalog,
        dynamic_resolver=TrustedDynamicArgumentResolver(),
        release_hold_provider=scheduler_release_hold_requested,
        contribution_registry=plugin_runtime.contribution_registry,
        direct_invocations=direct_invocations,
    )
    with release_phase("scheduler_prepare"):
        scheduler, release_hold = await prepare_scheduler(
            services, runtime, project_policy_service, plugin_runtime, prewarm=standby)
    automation_project_policy_service = project_policy_service
    project_policy_service.identity_access = IdentityRepository(orchestration_connections)
    agent_core.identity_access = project_policy_service.identity_access
    PageExtensionHost(
        policy=project_policy_service, registry=plugin_runtime.contribution_registry, status_reader=warehouse_status,
    ).register(business_service)
    app.state.boyi_mcp = configure_private_mcp(
        host=os.getenv("BOYI_MCP_HOST", ""), clients=os.getenv("BOYI_MCP_CLIENTS", ""),
        identities=project_policy_service.identity_access, business=business_service, plugin_policy=project_policy_service,
        client_controls=MCPClientControls(orchestration_connections),
        waybill_connection=waybill_connection, invocations=direct_invocations,
        day_sources=lambda providers: prepare_waybill_sources(providers, catalog=plugin_runtime.catalog, fresh=True),
        connection_factory=runtime.memory.connection_factory,
        receipt_archive_store=receipt_share_runtime.archive_store if receipt_share_runtime else None,
        label_source_account=os.getenv("BOYI_MCP_LABEL_SOURCE_ACCOUNT", ""),
        label_printer_revision=os.getenv("BOYI_MCP_LABEL_PRINTER_REVISION", ""),
    )
    services.callback(setattr, app.state, "boyi_mcp", None)
    feishu_binding_service = FeishuBindingService(
        repository,
        identity_access=project_policy_service.identity_access,
    )
    from agent.plugin_conversations import PluginConversationService
    plugin_conversations = PluginConversationService(project_policy_service)
    agent_core.configure_plugin_conversations(plugin_conversations)
    from agent.orchestration.automation_project_entrypoints import ServiceV2WebhookDispatcher
    plugin_runtime.fixed_entrypoints.bind_webhook_resolver(
        plugin_runtime.contribution_registry.resolve_active_webhook_route
    )
    automation_project_entrypoints = AutomationProjectEntrypoints(
        project_policy_service,
        feishu_actor_resolver=feishu_binding_service.resolve_actor,
        fixed_entrypoints=plugin_runtime.fixed_entrypoints,
        service_v2_webhook_dispatcher=ServiceV2WebhookDispatcher(
            policy_service=project_policy_service,
            contribution_registry=plugin_runtime.contribution_registry,
        ),
    )
    service_v2_feishu_dispatcher = ServiceV2FeishuDispatcher(
        policy_service=project_policy_service,
        contribution_registry=plugin_runtime.contribution_registry,
        resolve_actor=feishu_binding_service.resolve_actor,
    )
    bind_dispatchers(services, automation_project_entrypoints, feishu_binding_service, service_v2_feishu_dispatcher)
    from waybill_order_composition import bind_orders
    bind_orders(services, business_service, project_policy_service, feishu_binding_service, screenshots)
    harness_gateway = build_read_only_harness_gateway(runtime, finance_summary=business_finance_query.run, invocations=direct_invocations)
    from agent.agent_actions.recorder import TurnRecorder
    from agent.agent_actions.trial import HandbookTrial
    from agent.handbook import HandbookService
    from shared.agent_action_audit import AgentActionAuditRepository
    from shared.agent_handbook import HandbookCatalog
    from shared.agent_handbook_repository import AgentHandbookRepository
    agent_turn_recorder = TurnRecorder(AgentActionAuditRepository(runtime.memory.connection_factory),
                                       identity_access=project_policy_service.identity_access)

    def handbook_catalog(actor):
        _tools, _names, titles, _clock = process_service_v2_runtime.selection_tools(actor)
        return HandbookCatalog(actions={key: value for key, value in titles.items()
                                        if not key.startswith("plugin:") and key != "ask_user"},
                               plugins={key: value for key, value in titles.items() if key.startswith("plugin:")})

    def notify_handbook_maintainers(open_ids, text):
        from feishu.notify import send_text_sync
        for open_id in open_ids:
            send_text_sync(open_id, text, receive_id_type="open_id")

    agent_handbook_service = HandbookService(
        AgentHandbookRepository(runtime.memory.connection_factory), ai_task_gateway, catalog_provider=handbook_catalog,
        trial_runner=HandbookTrial(runtime.llm, lambda actor: process_service_v2_runtime.selection_tools(actor),
                                   active=lambda: agent_handbook_service.snapshot()),
        notify_maintainers=notify_handbook_maintainers)
    from shared.fee_rule_repository import FeeRuleRepository
    fee_rule_repository = FeeRuleRepository(runtime.memory.connection_factory)
    from feishu.review_requests import bind_review_service
    agent_review_service = _agent_review_service(runtime, project_policy_service, business_service)
    services.callback(bind_review_service, None)
    knowledge_watch_service = _knowledge_watch_service(runtime, fee_rule_repository)
    fee_draft_service = _fee_draft_service(runtime, fee_rule_repository, ai_task_gateway)
    fee_quote_waybill_reader = _fee_quote_waybill_reader(business_service)
    # 财务 → 派件账单：融辉结算明细经普通业务接口读取，派件记录在 finance_db（迁移 093）。
    delivery_settlement_reader = settlement_reader_for(business_service)
    delivery_balance_types_reader = balance_types_reader_for(business_service)
    delivery_bill_finance = FinanceRepository(orchestration_connections, capability="delivery")
    agent_business_actions = _agent_business_actions(business_service, runtime, asyncio.get_running_loop(),
                                                     project_policy_service.identity_access)
    agent_business_actions.reviews = agent_review_service
    process_service_v2_runtime = ServiceV2ProcessRuntime(
        turn_recorder=agent_turn_recorder,
        handbook_provider=agent_handbook_service.snapshot,
        review_service=agent_review_service,
        business_actions=agent_business_actions,
        plugin_conversations=plugin_conversations,
        text_queries=build_chat_text_queries(runtime, business_actions=agent_business_actions,
                                             handbook_provider=agent_handbook_service.snapshot),
        policy_service=project_policy_service, contribution_registry=plugin_runtime.contribution_registry,
        backend_availability=plugin_runtime.contribution_backend_availability,
        llm_client=runtime.llm, harness_fixed_handlers=harness_gateway.handlers(),
        instance_name_resolver=lambda automation_id: plugin_runtime.catalog.require(
            automation_id
        ).display_name,
    )
    handbook_try_runtime = process_service_v2_runtime
    services.callback(process_service_v2_runtime.stop)
    with release_phase("assistant"):
        harness_runtime_status = await drain_thread(process_service_v2_runtime.start)
    runtime.configure_conversations(process_service_v2_runtime.conversations)
    logger.info("AI assistant runtime status=%s availability=%s", harness_runtime_status.status, harness_runtime_status.availability)
    runtime.configure_execution_runtime(plugin_runtime.execution_router)

    restored_tasks: set[asyncio.Task] = set()
    closing = False

    async def reconcile_account(account_id: str) -> None:
        try:
            await drain_thread(plugin_runtime.reconcile_after_dependency_change, account_id=account_id)
        except Exception:
            logger.exception("Session restoration reconciliation failed")

    def reconcile(account_id: str) -> None:
        if not closing:
            task = asyncio.create_task(reconcile_account(account_id))
            restored_tasks.add(task)
            task.add_done_callback(restored_tasks.discard)
            task.add_done_callback(lambda _: admission.leave("account_restoration"))
        else:
            admission.leave("account_restoration")

    def on_session_restored(payload: dict) -> bool:
        account_id = str((payload or {}).get("account_id") or "").strip()
        if not account_id or closing:
            return False
        if not admission.enter("account_restoration"):
            return False
        try:
            loop.call_soon_threadsafe(reconcile, account_id)
        except BaseException:
            admission.leave("account_restoration")
            raise
        return True

    async def stop_reconciliation() -> None:
        nonlocal closing
        closing = True
        register_account_session_restored(None)
        if restored_tasks:
            await asyncio.gather(*restored_tasks, return_exceptions=True)

    register_account_session_restored(on_session_restored)
    services.push_async_callback(stop_reconciliation)

    from shared.runtime_events import publish_finance_alert
    from shared.finance.daily import ZONE
    import datetime as finance_clock

    def check_finance_day():
        with activity("finance") as allowed:
            if allowed and not scheduler_release_hold_requested():
                for book in finance.scheduled_books():
                    book.run_daily(finance_clock.datetime.now(ZONE), publish_finance_alert)

    # A clock tick also covers missed runs after a hold. The DB admits one scheduled check per business day.
    scheduler.add_job(check_finance_day, "cron", minute="0,15,30,45", id="finance.daily-check",
                      coalesce=True, max_instances=1, replace_existing=True, misfire_grace_time=900)
    from agent.driver_worker import install as install_driver_delivery

    install_driver_delivery(
        scheduler, runtime.memory.connection_factory, direct_invocations, delivery_bill_finance,
        _station_code_arrivals, scheduler_release_hold_requested, poll_factory=orchestration_connections,
    )
    from voice_composition import create_voice

    app.state.voice = create_voice(runtime.memory.connection_factory, ai_task_gateway,
                                   project_policy_service.identity_access, scheduler_release_hold_requested)
    if not standby:
        await asyncio.to_thread(app.state.voice.store.recover)
    services.push_async_callback(app.state.voice.shutdown)
    scheduler.add_job(scheduled("voice_clock")(app.state.voice.clock), "cron", minute="*", id="voice.pickup-preview",
                      coalesce=True, max_instances=1, replace_existing=True, misfire_grace_time=35)
    if release:
        release.observe_scheduler(scheduler)
    scheduler.start(paused=release_hold or bool(release))
    logger.info(
        "APScheduler started with %d jobs state=%s",
        len(scheduler.get_jobs()),
        "paused_for_release" if release_hold or release else "running",
    )

    gateway = await prepare_gateway(services, runtime, orchestration_connections, lease)

    async def prepare_wechat():
        with release_phase("channels"):
            return await start_channels(
                services, runtime, orchestration_connections, project_policy_service.identity_access,
                prepare_only=bool(release), candidate=standby, agent_lease=lease)

    def start_managed_business(wechat):
        global wechat_bot_runtime
        wechat_bot_runtime = wechat
        wechat.start()
        if gateway is not None:
            gateway.start()
        if receipt_share_runtime:
            receipt_share_runtime.start()
        _start_background(services, customer_service_ai, knowledge_watch_service)

    if release:
        await release.ready(accounts=account_manager, plugins=plugin_runtime, direct=direct_invocations,
                            voice=app.state.voice, receipts=receipt_share_runtime, restored=restored_tasks,
                            activate=start_managed_business, prepare_wechat=prepare_wechat)
    else:
        wechat_bot_runtime = await prepare_wechat()
        if gateway is not None:
            gateway.start()
        _start_background(services, customer_service_ai, knowledge_watch_service)


async def _monitor_llm_balance():
    check = scheduled("llm_balance")(_runtime().llm.recover_balance)
    while True:
        try:
            if not scheduler_release_hold_requested():
                await check()
        except Exception:
            logger.warning("模型余额复查未完成，将在下一轮重试。")
        await asyncio.sleep(60)


def _start_background(services, customer_service_ai, knowledge_watch_service):
    balance_task = asyncio.create_task(_monitor_llm_balance(), name="llm-balance")
    services.push_async_callback(_cancel_task, balance_task)
    tms_session_alert_stop = asyncio.Event()
    if _should_start_tms_session_alert_monitor():
        tms_session_alert_task = asyncio.create_task(_monitor_tms_session_alerts(tms_session_alert_stop))
        services.push_async_callback(_cancel_task, tms_session_alert_task)
        services.callback(tms_session_alert_stop.set)
    else:
        logger.info("TMS session alert monitor skipped because this instance does not hold the Feishu lease.")

    def warm_workflow_resource_catalog() -> None:
        try:
            from agent.workflow_resource_store import list_workflow_resource_descriptors

            with activity("resource_metadata") as allowed:
                if not allowed:
                    return
                updated_metadata = sync_reviewed_phase7_resource_metadata()
                list_workflow_resource_descriptors()
            if updated_metadata:
                logger.info(
                    "Workflow resource metadata synchronized count=%d",
                    len(updated_metadata),
                )
        except Exception:
            logger.warning("Workflow resource catalog warm-up failed")

    resource_catalog_warm_task = asyncio.create_task(
        drain_thread(warm_workflow_resource_catalog),
        name="workflow-resource-catalog-warm-up",
    )

    services.push_async_callback(_cancel_task, resource_catalog_warm_task)

    from agent.knowledge_watch import run_daily as run_daily_knowledge_scan
    knowledge_watch_task = asyncio.create_task(run_daily_knowledge_scan(knowledge_watch_service),
                                               name="knowledge-sources-daily-scan")
    services.push_async_callback(_cancel_task, knowledge_watch_task)
    # 学习扫描（2026-12-04）：每天把同事在原站直接回复的问题件存成案例。
    from agent.customer_service_ai import run_daily_learning
    customer_learning_task = asyncio.create_task(run_daily_learning(customer_service_ai),
                                                 name="customer-service-learning-scan")
    services.push_async_callback(_cancel_task, customer_learning_task)


app = FastAPI(title="Logistics Agent", version="0.1.0", lifespan=lifespan)
app.include_router(voice_router(
    lambda request: _require_console_admin_request(request),
    lambda actor, permission: _automation_project_policies().identity_access.allows(actor, permission),
))
app.include_router(tms_router, deprecated=True)
app.include_router(tms_router, prefix="/internal/v1")
app.include_router(
    create_automation_project_router(
        service_provider=_automation_project_policies,
        actor_provider=lambda request: _require_console_admin_request(request),
        module_slot_host_provider=lambda: ServiceV2WaybillEntryExtensionHost(
            policy_service=_automation_project_policies(),
            contribution_registry=_automation_plugins().contribution_registry,
        ),
    )
)
app.include_router(
    create_business_module_router(
        service_provider=lambda: BusinessModuleLifecycleService(
            BusinessModuleRepository(_runtime().memory.connection_factory),
            release_sha=_release_sha(),
        ),
        admin_actor_provider=lambda request: _require_console_admin_request(request),
    )
)
app.include_router(
    create_automation_plugin_management_router(
        service_provider=lambda: _automation_plugins().management,
        actor_provider=lambda request: _require_console_admin_request(request),
        scheduler_refresh_provider=lambda: _automation_plugins().service_effect_driver.refresh_contribution_projection(),
        policy_service_provider=_automation_project_policies,
        scheduler_project_sync_provider=lambda automation_id: (
            _automation_plugins().service_effect_driver.refresh_project_schedule(automation_id)
        ),
    )
)
app.include_router(
    create_knowledge_watch_router(
        service_provider=lambda: knowledge_watch_service,
        admin_provider=lambda request: _require_console_admin_request(request),
    )
)
app.include_router(
    create_handbook_try_router(
        runtime_provider=lambda: handbook_try_runtime,
        admin_provider=lambda request: _require_console_admin_request(request),
    )
)
app.include_router(
    create_fee_rules_router(
        repository_provider=lambda: fee_rule_repository,
        admin_provider=lambda request: _require_console_admin_request(request),
        super_admin_provider=lambda request: _require_console_super_admin_request(request),
        source_page_provider=lambda title, page: _fee_source_pages().page(title, page),
    )
)
app.include_router(
    create_fee_drafts_router(
        service_provider=lambda: fee_draft_service,
        admin_provider=lambda request: _require_console_admin_request(request),
    )
)
app.include_router(
    create_fee_quotes_router(
        repository_provider=lambda: fee_rule_repository,
        admin_provider=lambda request: _require_console_admin_request(request),
        waybill_reader=lambda tracking, actor: fee_quote_waybill_reader(tracking, actor),
    )
)
app.include_router(
    create_delivery_bills_router(
        finance_provider=lambda: delivery_bill_finance,
        arrivals_reader=lambda start, end, through: _station_arrivals(start, end, through),
        delivery_suggestions=lambda codes: _delivery_suggestions(codes),
        code_arrivals_reader=lambda codes, through: _station_code_arrivals(codes, through),
        settlement_reader=lambda codes, actor, **options: delivery_settlement_reader(codes, actor, **options),
        admin_provider=lambda request: _require_console_admin_request(request),
        super_admin_provider=lambda request: _require_console_super_admin_request(request),
        handbook_fees_provider=lambda: fee_rule_repository.approved() if fee_rule_repository is not None else [],
        balance_types_reader=lambda actor: delivery_balance_types_reader(actor),
    )
)
app.include_router(
    create_handbook_router(
        service_provider=lambda: agent_handbook_service,
        admin_provider=lambda request: _require_console_admin_request(request),
        super_admin_provider=lambda request: _require_console_super_admin_request(request),
    )
)
app.include_router(
    create_review_router(
        service_provider=lambda: agent_review_service,
        super_admin_provider=lambda request: _require_console_super_admin_request(request),
    )
)
app.include_router(
    create_harness_router(
        conversation_provider=service_v2_harness_conversations,
        tools_provider=service_v2_harness_tools,
        actor_provider=lambda request: _require_console_admin_request(request),
        availability_provider=service_v2_harness_status,
        page_image_provider=lambda document_id, page: _knowledge_page_image(document_id, page),
    )
)


@app.exception_handler(RequestValidationError)
async def internal_validation_error(request: Request, exc: RequestValidationError):
    if request.url.path.startswith("/internal/v1/"):
        return JSONResponse(status_code=422, content=validation_failure(exc))
    return await request_validation_exception_handler(request, exc)


@app.exception_handler(HTTPException)
async def internal_http_error(request: Request, exc: HTTPException):
    if request.url.path.startswith("/internal/v1/"):
        return JSONResponse(
            status_code=exc.status_code,
            content=api_failure(f"http_{exc.status_code}", redact_text(exc.detail)),
            headers=exc.headers,
        )
    return await http_exception_handler(request, exc)


@app.exception_handler(OrchestrationError)
async def orchestration_error_handler(request: Request, exc: OrchestrationError):
    is_internal = request.url.path.startswith("/internal/v1/")
    is_verified_webhook = request.url.path.startswith("/webhook/")
    if not is_internal and not is_verified_webhook:
        raise exc
    status_by_code = {
        "RUN_NOT_FOUND": 404,
        "WORK_ITEM_NOT_FOUND": 404,
        "APPROVAL_NOT_FOUND": 404,
        "APPROVAL_FORBIDDEN": 403,
        "SUPER_ADMIN_REQUIRED": 403,
        "FEISHU_BINDING_FORBIDDEN": 403,
        "ACTION_FORBIDDEN": 403,
        "TOOL_PERMISSION_DENIED": 403,
        "OPERATION_DISABLED": 403,
        "APPROVAL_EXPIRED": 409,
        "APPROVAL_REJECTED": 409,
        "APPROVAL_NOT_PENDING": 409,
        "PLAN_STALE": 409,
        "POLICY_VERSION_CONFLICT": 409,
        "TASK_CONFIGURATION_VERSION_CONFLICT": 409,
        "ACCOUNT_CREDENTIAL_CHANGE_IN_PROGRESS": 409,
        "ACCOUNT_EXECUTION_IN_PROGRESS": 409,
        "ACCOUNT_CREDENTIAL_ACTIVE_RUN": 409,
        "ACCOUNT_POLICY_REVOCATION_CONFLICT": 409,
        "AUTOMATION_ALREADY_RUNNING": 409,
        "ACCOUNT_ACTIVE_RUN_CHECK_FAILED": 503,
        "ACCOUNT_EXECUTION_GUARD_UNAVAILABLE": 503,
        "IDEMPOTENCY_CONFLICT": 409,
        "SCHEDULE_TASK_NOT_FOUND": 404,
        "ILLEGAL_RUN_TRANSITION": 409,
        "PROJECT_ROUTE_NOT_FOUND": 404,
        "PROJECT_ROUTE_AMBIGUOUS": 409,
        "PROJECT_ROUTE_STALE": 409,
        "PROJECT_RUNTIME_RECONCILING": 409,
        "PROJECT_RUNTIME_PROJECTION_STALE": 409,
        "PROJECT_ENTRYPOINT_DISABLED": 409,
        "PROJECT_ACCOUNT_OVERRIDE_FORBIDDEN": 422,
        "PROJECT_ARGUMENT_OVERRIDE_FORBIDDEN": 422,
        "PROJECT_DYNAMIC_INPUT_CONFLICT": 422,
        "STABLE_EVENT_ID_REQUIRED": 422,
    }
    status_code = status_by_code.get(exc.code, 422)
    return JSONResponse(
        status_code=status_code,
        content=api_failure(
            exc.code,
            redact_text(exc.message),
            data=exc.details or None if is_internal else None,
        ),
    )


@app.exception_handler(OrchestrationPersistenceError)
async def orchestration_state_conflict_handler(
    request: Request,
    exc: OrchestrationPersistenceError,
):
    if not request.url.path.startswith("/internal/v1/"):
        raise exc
    return JSONResponse(
        status_code=409,
        content=api_failure(
            "STATE_CONFLICT",
            redact_text(exc)[:500] or "Control-plane state changed concurrently",
        ),
    )


@app.exception_handler(HarnessError)
async def harness_error_handler(request: Request, exc: HarnessError):
    return harness_error_response(request, exc)


@app.exception_handler(LLMSettingsError)
async def llm_settings_error(request: Request, exc: LLMSettingsError):
    return JSONResponse(
        status_code=422,
        content=api_failure("llm_settings_invalid", redact_text(exc)),
    )


@app.exception_handler(Exception)
async def internal_unhandled_error(request: Request, exc: Exception):
    if request.url.path.startswith("/internal/v1/"):
        logger.error("Internal API request failed path=%s error=%s", request.url.path, redact_text(exc))
        return JSONResponse(
            status_code=500,
            content=api_failure("internal_server_error", "Internal server error"),
        )
    raise exc


@app.middleware("http")
async def require_internal_api_token(request: Request, call_next):
    with read_metrics.stage("auth_ms"):
        rejection = await _verify_request(request)
    if rejection is not None:
        return rejection
    read_metrics.mark_dispatch()
    return await call_next(request)


app.add_middleware(PrivateMCP)
app.add_middleware(ReadMiddleware)
app.add_middleware(SlotAdmission)


async def _verify_request(request: Request):
    request.state.console_principal = None
    execution_capability = str(
        request.headers.get(EXECUTION_CAPABILITY_HEADER) or ""
    ).strip()
    if execution_capability and await _execution_capability_authorizes_request(
        request,
        execution_capability,
    ):
        return None

    failure = authenticate_internal_request(
        path=request.url.path,
        expected_token=AGENT_INTERNAL_API_TOKEN,
        provided_token=request.headers.get(INTERNAL_API_TOKEN_HEADER, ""),
    )
    if failure:
        return JSONResponse(
            status_code=failure.status_code,
            content={
                "ok": False,
                "data": None,
                "error": {"code": "internal_auth_failed", "message": failure.message},
            },
        )
    verifier = CONSOLE_IDENTITY_VERIFIER
    if verifier is not None:
        try:
            request.state.console_principal = verifier.verify(
                headers=request.headers,
                method=request.method,
                request_target=_request_target(request),
                body=await request.body(),
            )
        except ConsoleIdentityError as exc:
            status_code = 401
            if exc.code == "CONSOLE_SIGNING_SECRET_NOT_CONFIGURED":
                status_code = 503
            elif exc.code == "CONSOLE_SIGNATURE_REPLAYED":
                status_code = 409
            return JSONResponse(
                status_code=status_code,
                content=api_failure(exc.code, str(exc)),
            )
    if _admin_request_requires_console_principal(request.url.path):
        principal = getattr(request.state, "console_principal", None)
        roles = {
            str(role or "").strip().lower()
            for role in (
                principal.get("roles", [])
                if isinstance(principal, dict)
                else []
            )
        }
        if (
            not isinstance(principal, dict)
            or principal.get("actor_type") != "console_admin"
            or principal.get("authenticated_by") != "mysql_admin_session"
            or not {"admin", "super_admin"}.intersection(roles)
        ):
            return JSONResponse(
                status_code=403,
                content=api_failure(
                    "ACTION_FORBIDDEN",
                    "This Agent administration request requires an authenticated Console administrator",
                ),
            )
    principal = getattr(request.state, "console_principal", None)
    if principal and automation_project_policy_service is not None:
        access = getattr(automation_project_policy_service, "identity_access", None)
        if access is not None:
            try:
                read_metrics.mark_dispatch()
                request.state.authorized_invocation = await asyncio.to_thread(
                    authorize_console_request, access, automation_project_policy_service,
                    principal, request.method, request.url.path,
                )
            except OrchestrationError as exc:
                return JSONResponse(status_code=403, content=api_failure(exc.code, str(exc)))
    return None


def _admin_request_requires_console_principal(path: str) -> bool:
    """Keep service authentication separate from administrator authority."""

    normalized = "/" + str(path or "").lstrip("/")
    return (
        normalized == "/internal/v1/scheduled-task-approval-policies"
        or normalized == "/internal/v1/automation-project-policies"
        or normalized.startswith("/internal/v1/harness/")
        or normalized.startswith("/internal/v1/automation-projects/")
        or normalized.startswith("/internal/v1/automation-invocations/")
        or normalized.startswith(("/internal/v1/business/", "/internal/v1/mcp/business/"))
        or normalized.startswith("/internal/v1/automation/")
        or normalized in {"/admin", "/internal/v1/admin"}
        or normalized.startswith(
            ("/admin/", "/internal/v1/admin/")
        )
    )


def _request_target(request: Request) -> str:
    target = request.url.path or "/"
    if request.url.query:
        target += f"?{request.url.query}"
    return target


async def _execution_capability_authorizes_request(
    request: Request,
    capability: str,
) -> bool:
    """Allow a capability to reach only its exact legacy ``/tms/<target>``."""

    path = str(request.url.path or "")
    if request.method.upper() != "POST" or not path.startswith("/tms/"):
        return False
    target_name = path.removeprefix("/tms/")
    if not target_name or "/" in target_name:
        return False
    try:
        payload = await request.json()
    except Exception:
        return False
    params = payload.get("params") if isinstance(payload, dict) else None
    if not isinstance(params, dict):
        return False
    return authorize_tms_target(
        capability,
        target_name,
        request_params=params,
    )


def _webhook_token() -> str:
    return str(
        os.getenv("DOCFLOW_AGENT_WEBHOOK_TOKEN", "") or os.getenv("AGENT_WEBHOOK_TOKEN", "")
    ).strip()


async def _verify_webhook_token(request: Request) -> None:
    expected_token = _webhook_token()
    if not expected_token:
        raise HTTPException(
            status_code=503,
            detail="Webhook token not configured. Set DOCFLOW_AGENT_WEBHOOK_TOKEN or AGENT_WEBHOOK_TOKEN.",
        )

    provided_token = str(request.headers.get(WEBHOOK_TOKEN_HEADER, "") or "").strip()
    if not provided_token:
        raise HTTPException(
            status_code=401,
            detail=f"Missing webhook token header: {WEBHOOK_TOKEN_HEADER}",
        )

    if not secrets.compare_digest(provided_token, expected_token):
        raise HTTPException(status_code=401, detail="Invalid webhook token")


async def _webhook_envelope(request: Request) -> dict[str, dict]:
    """Read transport metadata without merging it into governed arguments."""

    body: dict = {}
    raw_body = await request.body()
    if raw_body.strip():
        try:
            parsed = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON webhook payload") from exc
        if not isinstance(parsed, dict):
            raise HTTPException(status_code=400, detail="Webhook JSON payload must be an object")
        body = dict(parsed)
    return {"body": body, "query": dict(request.query_params)}


def _extract_webhook_preview_run_id(
    envelope: dict[str, dict],
) -> tuple[dict[str, dict], Any | None]:
    """Remove the reserved scan confirmation field from governed arguments."""

    body = dict(envelope.get("body") or {})
    query = dict(envelope.get("query") or {})
    body_has = "preview_run_id" in body
    query_has = "preview_run_id" in query
    body_value = body.get("preview_run_id")
    query_value = query.get("preview_run_id")
    if body_has and query_has and body_value != query_value:
        raise HTTPException(
            status_code=422,
            detail="Conflicting webhook scan preview identifier",
        )
    body.pop("preview_run_id", None)
    query.pop("preview_run_id", None)
    preview_run_id = body_value if body_has else query_value if query_has else None
    if (body_has or query_has) and preview_run_id is None:
        preview_run_id = ""
    return {"body": body, "query": query}, preview_run_id


def _feishu_verification_token() -> str:
    return str(
        os.getenv("FEISHU_EVENT_VERIFICATION_TOKEN", "") or os.getenv("FEISHU_VERIFICATION_TOKEN", "")
    ).strip()


def _verify_feishu_event_token(payload: dict) -> None:
    expected_token = _feishu_verification_token()
    if not expected_token:
        raise HTTPException(
            status_code=503,
            detail="Feishu event verification token is not configured",
        )

    header = payload.get("header") or {}
    provided_token = str(payload.get("token") or header.get("token") or "").strip()
    if not provided_token:
        raise HTTPException(status_code=401, detail="Missing Feishu verification token")

    if not secrets.compare_digest(provided_token, expected_token):
        raise HTTPException(status_code=401, detail="Invalid Feishu verification token")


def _feishu_event_type(payload: dict) -> str:
    header = payload.get("header") or {}
    return str(header.get("event_type") or payload.get("type") or "").strip()


@app.post("/feishu/webhook/event")
async def feishu_event_webhook(request: Request):
    if gateway_enabled():
        raise HTTPException(status_code=409, detail="Feishu gateway owns ingress")
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Feishu webhook payload must be a JSON object")

    _verify_feishu_event_token(payload)

    event_type = _feishu_event_type(payload)
    if event_type == "url_verification":
        challenge = str(payload.get("challenge", "") or "").strip()
        if not challenge:
            raise HTTPException(status_code=400, detail="Missing challenge in Feishu webhook payload")
        return {"challenge": challenge}

    if payload.get("encrypt") and not payload.get("event"):
        raise HTTPException(
            status_code=400,
            detail="Encrypted Feishu webhook payload is not supported. Disable Encrypt Key for this webhook.",
        )

    event_body = payload.get("event")
    if not isinstance(event_body, dict):
        logger.info("Ignored Feishu webhook payload without event body: type=%s", event_type or "unknown")
        return {"code": 0, "msg": "ignored"}

    header = payload.get("header") if isinstance(payload.get("header"), dict) else {}
    event_id = str(header.get("event_id") or "").strip()
    if event_type == "card.action.trigger":
        from feishu.order_events import webhook
        return webhook(event_body, event_id)
    if event_type == "im.message.receive_v1":
        accepted = queue_im_message_payload(event_body, event_id=event_id)
    elif event_type == "application.bot.menu_v6":
        accepted = queue_bot_menu_payload(event_body, event_id=event_id)
    else:
        logger.info("Ignored unsupported Feishu webhook event: %s", event_type or "unknown")
        return {"code": 0, "msg": "ignored"}

    return {"code": 0, "msg": "ok" if accepted else "ignored"}


@app.post("/webhook/sign-status")
async def webhook_sign_status(request: Request):
    await _verify_webhook_token(request)
    envelope = await _webhook_envelope(request)
    source_event_id = _stable_webhook_event_id(envelope)
    envelope, preview_run_id = _extract_webhook_preview_run_id(envelope)
    route_key = request.url.path.strip("/")
    return await _automation_project_entrypoint_service().invoke_webhook(
        route_key=route_key,
        source_event_id=source_event_id,
        webhook_path=route_key,
        envelope=envelope,
        preview_invocation_id=preview_run_id,
    )


@app.post("/webhook/{path:path}")
async def webhook_handler(path: str, request: Request):
    await _verify_webhook_token(request)
    envelope = await _webhook_envelope(request)
    source_event_id = _stable_webhook_event_id(envelope)
    envelope, preview_run_id = _extract_webhook_preview_run_id(envelope)
    route_key = request.url.path.strip("/")
    logger.info("Verified automation project Webhook route hit: /%s", path)
    return await _automation_project_entrypoint_service().invoke_webhook(
        route_key=route_key,
        source_event_id=source_event_id,
        webhook_path=route_key,
        envelope=envelope,
        preview_invocation_id=preview_run_id,
    )


def _stable_webhook_event_id(envelope: dict) -> str:
    body = envelope.get("body") if isinstance(envelope.get("body"), dict) else {}
    query = envelope.get("query") if isinstance(envelope.get("query"), dict) else {}
    for field in ("source_event_id", "event_id", "id"):
        body_value = str(body.get(field) or "").strip()
        query_value = str(query.get(field) or "").strip()
        if body_value and query_value and body_value != query_value:
            raise HTTPException(
                status_code=422,
                detail=f"Conflicting webhook event identifier: {field}",
            )
        value = body_value or query_value
        if str(value or "").strip():
            return str(value).strip()
    raise HTTPException(status_code=422, detail="Webhook command requires a stable source event ID")


@app.get("/health")
async def health():
    """Minimal unauthenticated liveness response."""

    return {"ok": True, "status": "ok", "release_sha": _release_sha()}


def _release_sha() -> str:
    configured = str(os.getenv("AGENT_RELEASE_SHA", "") or "").strip()
    if configured:
        return configured
    release_file = os.path.join(PROJECT_ROOT, "runtime", "release_sha")
    try:
        with open(release_file, encoding="utf-8") as handle:
            value = handle.read(128).strip()
    except OSError:
        value = ""
    return value or "development"


def _internal_health_payload() -> dict[str, Any]:
    runtime = _runtime()
    process = psutil.Process()
    mem_mb = process.memory_info().rss / 1024 / 1024

    uptime_sec = int(time.time() - _start_time)
    days, rem = divmod(uptime_sec, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    uptime_str = f"{days}d {hours}h {minutes}m"

    return (
        {
            "status": "ok",
            "release_sha": _release_sha(),
            "instance_id": INSTANCE_ID,
            "direct_invocations": {
                "active_count": len(automation_project_policy_service.direct_invocations.active_invocations())
                + automation_project_policy_service.direct_invocations.active_read_count()
                if automation_project_policy_service is not None else 0,
            },
            "uptime": uptime_str,
            "memory_mb": round(mem_mb, 1),
            "components": {
                "feishu_mode": feishu_event_mode(),
                "feishu_ws": runtime.feishu_status(),
                "deepseek": runtime.llm_status("deepseek"),
                "glm": runtime.llm_status("glm"),
                "mysql": runtime.db_status(),
                "scheduler": scheduler_runtime_status(),
                "automation_plugins": _automation_plugin_health(),
                "tms_session": get_session_broker().health_snapshot(),
            },
            "last_tool_run": runtime.last_tool_info(),
            "heavy_task_lock": runtime.heavy_lock_held(),
        }
    )


@app.get("/internal/v1/health")
async def internal_health():
    # Component probes may touch MySQL, plugin catalogs, and SDK state. Keep
    # every such probe off the Uvicorn event loop; public /health stays a
    # constant-time liveness response with no business locks.
    return api_success(await asyncio.to_thread(_internal_health_payload))


def _http_request_actor(
    request: Request,
    *,
    requested_source: str,
) -> tuple[Actor, str]:
    """Derive an HTTP actor from verified caller scope, never from JSON fields."""

    if requested_source in {"scheduler", "system"}:
        raise OrchestrationError(
            "TRUSTED_IN_PROCESS_SOURCE_REQUIRED",
            "Scheduler and system commands may only originate in process through in-process trusted adapters",
        )

    principal = getattr(request.state, "console_principal", None)
    if isinstance(principal, dict):
        if requested_source != "console":
            raise OrchestrationError(
                "ACTOR_SOURCE_MISMATCH",
                "Signed Console principals may only submit Console requests",
            )
        return (
            _actor_from_payload(
                principal,
                list(principal.get("roles") or []),
                "console",
            ),
            "console",
        )
    if requested_source == "console":
        raise OrchestrationError(
            "TRUSTED_CONSOLE_ACTOR_REQUIRED",
            "A signed Console administrator principal is required",
        )
    return (
        Actor(
            ActorType.LEGACY_API,
            "internal-api",
            roles=(),
            authenticated_by="internal_api_token",
        ),
        "legacy_api",
    )


def _require_console_admin_request(request: Request) -> Actor:
    """Require a verified Console principal for control-plane reads."""

    actor, _source = _http_request_actor(request, requested_source="console")
    if (
        actor.actor_type is not ActorType.CONSOLE_ADMIN
        or not {"admin", "super_admin"}.intersection(actor.roles)
    ):
        raise OrchestrationError(
            "ACTION_FORBIDDEN",
            "This control-plane request requires an authenticated Console administrator",
        )
    return actor


def _agent_review_service(runtime, policy_service, business_service):
    """“需他人复核” (agent layer P4): requests, super-admin notifications and the per-kind executors."""
    from uuid import NAMESPACE_URL, uuid5

    from agent.agent_actions.business_actions import reply_outcome
    from agent.agent_actions.review import ReviewService
    from feishu.notify import send_text_sync
    from feishu.review_requests import bind_review_service, execute_feishu_plan
    from shared.agent_review_repository import AgentReviewRepository
    from shared.automation_project_authorization import AutomationEntrypoint
    from shared.wechat_bot import is_wechat_actor_id

    repository = AgentReviewRepository(runtime.memory.connection_factory)

    def notify_reviewers(text):
        for open_id in repository.super_admin_open_ids():
            send_text_sync(open_id, text, receive_id_type="open_id")

    def notify_requester(text, request):
        requester = request["requester"]
        if requester.get("actor_type") == "feishu_user" and not is_wechat_actor_id(requester.get("actor_id")):
            send_text_sync(str(requester["actor_id"]), text, receive_id_type="open_id")

    async def run_console_plugin(request, actor):
        plan = request["plan"]
        dynamic = ({"dry_run": True, "selected_bill_codes": [], "preview_fingerprint": ""} if plan.get("selection_tool")
                   else plan.get("inputs") or None)
        result = await asyncio.to_thread(
            policy_service.invoke_trusted, plan["automation_id"], entrypoint=AutomationEntrypoint.CONSOLE,
            request_id=str(uuid5(NAMESPACE_URL, f"agent-review:{request['request_id']}")), actor=actor,
            expected_automation_generation=plan["generation"],
            expected_project_configuration_version=plan["configuration_version"],
            contribution_id=plan["contribution_id"], require_full_auto=True,
            trusted_context={"dynamic_inputs": dynamic} if dynamic is not None else None)
        return True, "已发起执行，状态见后台自动化记录。", result.get("invocation_id")

    async def run_cs_reply(request, actor):
        arguments = request["plan"]["arguments"]
        result = await business_service.invoke(
            "customer-service-reply", dict(arguments), principal={"actor_id": actor.actor_id, "roles": list(actor.roles)},
            request_id=str(uuid5(NAMESPACE_URL, f"agent-review:{request['request_id']}")), timeout_sec=120)
        ok, text = reply_outcome(result, request["summary"])
        return ok, text, result.get("invocation_id")

    service = ReviewService(repository, identity_access=policy_service.identity_access,
                            executors={"plugin.console": run_console_plugin, "plugin.feishu": execute_feishu_plan,
                                       "cs.reply": run_cs_reply},
                            notify_reviewers=notify_reviewers, notify_requester=notify_requester)
    bind_review_service(service)
    return service


def _agent_business_actions(business_service, runtime, loop, identity_access):
    """Back-office actions for conversations (agent layer P3) over the same direct business service."""
    from agent.agent_actions.business_actions import BusinessActions
    from agent.tms_runtime.direct_business import DirectBusinessError
    from shared.customer_problem_policy import CUSTOMER_SERVICE_RESOURCE_KEY
    from shared.runtime_repositories import WorkflowResourceRepository

    def invoke(operation, params, principal, request_id):
        try:
            return asyncio.run_coroutine_threadsafe(business_service.invoke(
                operation, params, principal=principal, request_id=request_id, timeout_sec=120), loop).result(timeout=150)
        except DirectBusinessError as exc:
            return {"ok": False, "error_code": exc.code, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - reported to the person without internals
            return {"ok": False, "error_code": type(exc).__name__, "error": "业务接口暂时不可用"}

    def cs_accounts():
        """Accounts chosen in the Console customer-service settings, named as in 业务账号."""
        import pymysql
        record = WorkflowResourceRepository(runtime.memory.connection_factory, cursor_factory=pymysql.cursors.DictCursor).get_record(
            CUSTOMER_SERVICE_RESOURCE_KEY) or {}
        config = record.get("config") if isinstance(record.get("config"), dict) else {}
        chosen = {("ronghui", str(item)) for item in config.get("ronghui_account_ids") or []}
        chosen |= {("yunda", str(item)) for item in config.get("yunda_account_ids") or []}
        rows = get_account_manager().list_accounts(include_status=False)
        return [{"platform": str(row["system"]), "account_id": str(row["account_id"]),
                 "name": str(row.get("name") or row["account_id"])}
                for row in sorted(rows, key=lambda item: (str(item["system"]), str(item["account_id"])))
                if (str(row["system"]), str(row["account_id"])) in chosen]

    from shared.fee_rule_repository import FeeRuleRepository
    fee_rules = FeeRuleRepository(runtime.memory.connection_factory)
    return BusinessActions(invoke=invoke, cs_accounts=cs_accounts, identity_access=identity_access,
                           fee_rules=fee_rules.approved, fee_quote_recorder=fee_rules.record_quote)


def _station_arrivals(start, end, through):
    """派件账单：全部原目的站的首次到货日期，本站归属由融辉派费确定（tools 只能由组合根注入）。"""
    from tools.daily_sign_store import list_station_arrivals

    return list_station_arrivals(start, end, through=through)


def _delivery_suggestions(codes):
    from agent.driver_worker import suggestions

    return suggestions(_runtime().memory.connection_factory, codes)


def _station_code_arrivals(codes, through):
    """派件账单按单号查询：这些单在每日到货表里第一次出现的日期（不限日期范围）。"""
    from tools.daily_sign_store import list_station_arrivals_for_codes

    return list_station_arrivals_for_codes(codes, through=through)


def _fee_quote_waybill_reader(business_service):
    """业务手册 → 报价: prefill from one live Ronghui waybill read under the person's own identity."""
    from agent.agent_actions.fee_actions import FeeActionError, waybill_facts
    from agent.tracking_number_validation import infer_tracking_provider
    from shared.handbook_fee_rules import FeeRuleError

    async def read(tracking_number, actor):
        if infer_tracking_provider(tracking_number) != "ronghui":
            raise FeeRuleError("FEE_QUOTE_PLATFORM_UNSUPPORTED", "运单预填目前只支持融辉运单，其他单号请手动填写。")
        result = await business_service.invoke(
            "query_waybill_detail", {"bill_codes": [tracking_number], "decrypt_masked": False},
            principal={"actor_id": actor.actor_id, "roles": list(actor.roles)}, request_id=str(uuid.uuid4()),
            timeout_sec=60)
        if not result.get("ok"):
            raise FeeRuleError("WAYBILL_QUERY_FAILED",
                               f"查询运单失败：{redact_text(str(result.get('error') or '原平台未返回'))[:160]}")
        try:
            facts = waybill_facts(tracking_number, result.get("data"))
        except FeeActionError as exc:
            raise FeeRuleError(exc.code, str(exc)) from exc
        return {"tracking_number": facts.tracking_number, "billing_date": facts.billing_date.isoformat(),
                "settlement_weight": str(facts.settlement_weight), "pieces": facts.pieces,
                "actual_weight": None if facts.actual_weight is None else str(facts.actual_weight)}

    return read


def _knowledge_watch_service(runtime, fee_rules):
    """业务手册 → 知识来源: daily scan of the authorized spaces; reminders go to super administrators' Feishu."""
    from agent.knowledge_watch import KnowledgeWatchService
    from feishu.notify import send_text_sync
    from shared.agent_review_repository import AgentReviewRepository
    from shared.knowledge_watch_repository import KnowledgeWatchRepository
    from tools.feishu_knowledge import FeishuKnowledgeSource

    reviewers = AgentReviewRepository(runtime.memory.connection_factory)

    def notify(text):
        for open_id in reviewers.super_admin_open_ids():
            send_text_sync(open_id, text, receive_id_type="open_id")

    return KnowledgeWatchService(repository=KnowledgeWatchRepository(runtime.memory.connection_factory),
                                 list_documents=FeishuKnowledgeSource().list_documents,
                                 rule_versions=fee_rules.list_versions, notify=notify)


def _fee_draft_service(runtime, fee_rules, gateway):
    """业务手册 → 计算规则 → 从手册起草: knowledge-base PDFs, page pictures and the shared AI gateway."""
    from agent.fee_drafting import FeeDraftService
    from shared.knowledge_watch_repository import KnowledgeWatchRepository
    from tools.feishu_knowledge import FeishuKnowledgeSource

    knowledge = FeishuKnowledgeSource()
    return FeeDraftService(documents=KnowledgeWatchRepository(runtime.memory.connection_factory).documents,
                           read_pdf=knowledge.pdf_document, page_images=knowledge.pdf_page_images,
                           gateway=gateway, repository=fee_rules)


_FEE_SOURCE_PAGES = None


def _fee_source_pages():
    """业务手册 → 计算规则 → 核对: manual pages cited by 收费表 lines, as pictures."""
    global _FEE_SOURCE_PAGES
    if _FEE_SOURCE_PAGES is None:
        from agent.fee_source_pages import FeeSourcePages
        from tools.feishu_knowledge import FeishuKnowledgeSource

        knowledge = FeishuKnowledgeSource()
        _FEE_SOURCE_PAGES = FeeSourcePages(list_documents=knowledge.list_documents, render_page=knowledge.page_image)
    return _FEE_SOURCE_PAGES


def _knowledge_page_image(document_id: str, page: int) -> bytes:
    """Table page pictures for the AI assistant page; the renderer is bound by the harness composition."""
    from feishu.reply_images import render_page
    return render_page(document_id, page)


def _require_console_super_admin_request(request: Request) -> Actor:
    actor = _require_console_admin_request(request)
    if "super_admin" not in actor.roles:
        raise OrchestrationError(
            "SUPER_ADMIN_REQUIRED",
            "This action requires a Console super administrator",
        )
    return actor


@app.get("/internal/v1/admin/mcp-clients")
async def internal_mcp_clients(request: Request):
    _require_console_super_admin_request(request)
    endpoint = getattr(request.app.state, "boyi_mcp", None)
    if endpoint is None:
        return api_success({"configured": False, "clients": []})
    return api_success(await drain_thread(endpoint.client_controls.overview, endpoint))


@app.post("/internal/v1/admin/mcp-clients")
async def internal_mcp_client_control(request: Request):
    actor = _require_console_super_admin_request(request)
    endpoint = getattr(request.app.state, "boyi_mcp", None)
    if endpoint is None:
        raise OrchestrationError("INVALID_INPUT", "私网工具入口未启用。")
    try:
        body = await request.json()
    except ValueError:
        raise OrchestrationError("INVALID_INPUT", "客户端操作格式错误。") from None
    return api_success(await drain_thread(endpoint.client_controls.change, endpoint, int(actor.actor_id), body))


@app.post("/internal/v1/driver/scan-lookup")
async def driver_scan_lookup(request: Request):
    """A one-use DB permit binds every service read to an authenticated scan or open office report."""
    from agent.driver_scan import lookup
    from shared.driver_dispatch import DriverError

    if automation_project_policy_service is None or scheduler_release_hold_requested():
        return JSONResponse(status_code=503, content=api_failure("DRIVER_UNAVAILABLE", "派送服务尚未就绪"))
    try:
        result = await lookup(_orchestration_connection, automation_project_policy_service.direct_invocations,
                              await request.json())
    except DriverError as exc:
        return JSONResponse(status_code=409, content=api_failure("DRIVER_SCAN", str(exc)))
    except (ValueError, TypeError):
        return JSONResponse(status_code=400, content=api_failure("INVALID_INPUT", "查货参数有误"))
    return api_success(result)


@app.post("/internal/v1/driver/print-ready")
async def driver_print_ready():
    """Service notification only. The worker checks the committed job and its owner."""
    from agent.driver_worker import wake_print
    from agent.scheduler import get_scheduler

    return api_success({"notified": wake_print(get_scheduler(), scheduler_release_hold_requested())})


@app.post("/internal/v1/admin/driver-printer/{action}")
async def internal_driver_printer(action: str, request: Request):
    actor = _require_console_super_admin_request(request)
    from agent.driver_printer_admin import manage
    from shared.driver_dispatch import DriverError

    if automation_project_policy_service is None:
        return JSONResponse(status_code=503, content=api_failure("DRIVER_UNAVAILABLE", "派送服务尚未就绪"))
    try:
        data = await request.json()
        result = await manage(automation_project_policy_service.direct_invocations, actor.actor_id, action, data)
    except DriverError as exc:
        return JSONResponse(status_code=409, content=api_failure("DRIVER_PRINTER", str(exc)))
    except ValueError:
        return JSONResponse(status_code=400, content=api_failure("INVALID_INPUT", "打印设置参数有误"))
    return api_success(result)


@app.get("/internal/v1/admin/feishu-approval-binding")
async def get_feishu_binding(request: Request):
    actor = _require_console_super_admin_request(request)
    return api_success(await asyncio.to_thread(_feishu_bindings().binding_status, int(actor.actor_id)))


@app.post("/internal/v1/admin/feishu-approval-binding/challenge")
async def create_feishu_binding_challenge(request: Request):
    actor = _require_console_super_admin_request(request)
    payload = await request.json()
    if not isinstance(payload, dict) or set(payload) - {"person_id", "label"}:
        raise OrchestrationError("INVALID_INPUT", "绑定对象格式无效")
    return api_success(
        await asyncio.to_thread(
            _feishu_bindings().create_binding_challenge,
            int(actor.actor_id),
            **payload,
        )
    )


@app.delete("/internal/v1/admin/feishu-approval-binding")
async def revoke_feishu_binding(request: Request):
    actor = _require_console_super_admin_request(request)
    await asyncio.to_thread(_feishu_bindings().revoke_binding, int(actor.actor_id))
    return api_success({"revoked": True})


def _wechat_bot() -> WeChatBotRuntime:
    if wechat_bot_runtime is None:
        raise RuntimeError("WeChat bot runtime is not initialized")
    return wechat_bot_runtime


async def _wechat_call(call, *args, **kwargs):
    from agent.wechat_bot.service import WeChatBotError

    try:
        result = call(*args, **kwargs)
        return await result if asyncio.iscoroutine(result) else result
    except WeChatBotError as exc:
        raise OrchestrationError(exc.code, str(exc)) from exc


@app.post("/internal/v1/admin/wechat-bot/logins")
async def create_wechat_bot_login(request: Request):
    actor = _require_console_super_admin_request(request)
    payload = await request.json()
    if not isinstance(payload, dict) or set(payload) - {"person_id", "label", "permissions"}:
        raise OrchestrationError("INVALID_INPUT", "微信设备绑定参数格式无效")
    return api_success(await _wechat_call(_wechat_bot().service.start_login, int(actor.actor_id), **payload))


@app.get("/internal/v1/admin/wechat-bot/logins/{login_id}")
async def get_wechat_bot_login(login_id: str, request: Request):
    actor = _require_console_super_admin_request(request)
    return api_success(await _wechat_call(_wechat_bot().service.login_status, login_id, int(actor.actor_id)))


@app.post("/internal/v1/admin/wechat-bot/logins/{login_id}/verify-code")
async def submit_wechat_bot_verify_code(login_id: str, request: Request):
    actor = _require_console_super_admin_request(request)
    payload = await request.json()
    if not isinstance(payload, dict) or set(payload) != {"code"}:
        raise OrchestrationError("INVALID_INPUT", "请输入手机微信上显示的数字")
    return api_success(await _wechat_call(
        _wechat_bot().service.submit_verify_code, login_id, int(actor.actor_id), payload["code"]))


@app.delete("/internal/v1/admin/wechat-bot/logins/{login_id}")
async def cancel_wechat_bot_login(login_id: str, request: Request):
    actor = _require_console_super_admin_request(request)
    await _wechat_call(_wechat_bot().service.cancel_login, login_id, int(actor.actor_id))
    return api_success({"cancelled": True})


@app.delete("/internal/v1/admin/wechat-bot/devices/{device_id}")
async def revoke_wechat_bot_device(device_id: str, request: Request):
    _require_console_super_admin_request(request)
    from shared.wechat_bot import parse_wechat_actor_id

    if parse_wechat_actor_id("wechat:" + device_id) is None:
        raise OrchestrationError("INVALID_INPUT", "微信设备编号格式无效")
    return api_success({"revoked": await _wechat_bot().service.revoke(device_id)})


class ChatRequest(BaseModel):
    message: str
    user_id: str = "console"
    conversation_id: str | None = None
    request_id: str | None = None
    actor: dict | None = None
    actor_roles: list[str] = Field(default_factory=list)
    source: str = "console"


@app.post("/chat", deprecated=True)
async def chat(req: ChatRequest, request: Request):
    actor, source = _http_request_actor(request, requested_source=req.source)
    return await _runtime().handle_message(
        message=req.message,
        user_id=req.user_id,
        conversation_id=req.conversation_id,
        actor=actor,
        source=source,
        request_id=req.request_id,
    )


@app.post("/internal/v1/chat")
async def internal_chat(req: ChatRequest, request: Request):
    return api_success(await chat(req, request))


class ToolRequest(BaseModel):
    tool_name: str
    params: dict = Field(default_factory=dict)
    idempotency_key: str | None = None
    actor: dict | None = None
    actor_roles: list[str] = Field(default_factory=list)
    source: str = "legacy_api"
    correlation_id: str | None = None


@app.post("/run-tool", deprecated=True)
async def run_tool(req: ToolRequest, request: Request):
    actor, source = _http_request_actor(request, requested_source=req.source)
    return await _runtime().execute_tool(
        req.tool_name,
        req.params,
        actor=actor,
        source=source,
        idempotency_key=req.idempotency_key,
        correlation_id=req.correlation_id,
    )


class CancelToolRequest(BaseModel):
    tool_name: str
    started_at: str = ""


@app.post("/cancel-tool", deprecated=True)
async def cancel_tool(req: CancelToolRequest):
    del req
    return JSONResponse(
        status_code=410,
        content={
            "ok": False,
            "error_code": "RUN_ID_REQUIRED",
            "error": "tool-name cancellation is disabled; cancel the plugin invocation by its invocation ID",
        },
    )


class KnowledgeRequest(BaseModel):
    content: str
    category: str | None = None
    source: str | None = None


class LLMConfigCandidateRequest(BaseModel):
    provider: str
    model_id: str
    api_key: SecretStr | None = None
    actor: str


class LLMConfigActionRequest(BaseModel):
    config_id: int
    actor: str


class LLMRollbackRequest(BaseModel):
    actor: str
    config_id: int | None = None


class LLMClearCredentialRequest(BaseModel):
    provider: str
    actor: str


@app.get("/tools", deprecated=True)
async def list_tools():
    return {"tools": _runtime().registry.list_tools()}


@app.get("/internal/v1/tools")
async def internal_list_tools():
    return api_success({"tools": _runtime().registry.list_tools()})


@app.post("/internal/v1/tools/run")
async def internal_run_tool(req: ToolRequest, request: Request):
    result = await run_tool(req, request)
    if isinstance(result, dict) and result.get("success") is False:
        return api_failure(
            str(result.get("error_code") or "tool_execution_failed"),
            str(result.get("error") or "Tool execution failed"),
            data=result,
        )
    return api_success(result)


@app.post("/internal/v1/tools/cancel")
async def internal_cancel_tool(req: CancelToolRequest):
    del req
    return JSONResponse(
        status_code=410,
        content=api_failure(
            "RUN_ID_REQUIRED",
            "tool-name cancellation is disabled; cancel the plugin invocation by its invocation ID",
        ),
    )


@app.post("/admin/reload", deprecated=True)
async def reload_runtime():
    runtime = _runtime()
    result = runtime.reload_runtime_config()
    logger.info("Runtime configuration reloaded")
    scheduler = reload_scheduler(runtime)
    return {"status": "ok", **result, "scheduler": scheduler}


@app.post("/internal/v1/admin/reload")
async def internal_reload_runtime():
    return api_success(await reload_runtime())


@app.post("/internal/v1/admin/scheduler/activate-after-release")
async def internal_activate_scheduler_after_release(request: Request):
    _require_console_admin_request(request)
    async with RELEASE_ACTIVATION_LOCK:
        try:
            release_marker_present = scheduler_release_hold_requested()
            plugin_runtime = _automation_plugins()
            with release_phase("activate_reconcile"):
                await asyncio.to_thread(plugin_runtime.reconcile)
            with release_phase("activate_health"):
                plugin_status = await asyncio.to_thread(plugin_runtime.health)
            if plugin_status.get("ok") is not True:
                raise RuntimeError("Automation plugin service integrity check failed")
            scheduler_status = begin_scheduler_release_activation(_release_sha())
            if (
                scheduler_status.get("state") != "running"
                or bool(scheduler_status.get("release_hold"))
                != release_marker_present
                or plugin_status.get("ok") is not True
            ):
                raise RuntimeError("Release runtimes did not enter the running state")
            # Marker consumption is the final mutation. Explicitly unavailable
            # projects remain blocked by their own runtime status; they do not
            # prevent healthy projects or the scheduler from being activated.
            scheduler_status = consume_scheduler_release_hold(_release_sha())
        except RuntimeError as exc:
            if scheduler_release_hold_requested():
                try:
                    pause_scheduler_for_release()
                except RuntimeError:
                    logger.exception("Scheduler could not be re-held after activation failure")
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    status = {
        **scheduler_status,
        "automation_plugins": plugin_status,
    }
    logger.info(
        "Release hold consumed after all in-scope server runtimes activated"
    )
    return api_success(status)


def _llm_settings_repository() -> LLMSettingsRepository:
    return LLMSettingsRepository(_runtime().memory.connection_factory)


@app.get("/internal/v1/admin/llm/config")
async def internal_llm_config_status():
    repository = _llm_settings_repository()
    payload = await asyncio.to_thread(repository.public_status)
    payload["runtime"] = _runtime().llm.public_status()
    return api_success(payload)


@app.post("/internal/v1/admin/llm/balance/refresh")
async def internal_refresh_llm_balance(request: Request):
    actor = _require_console_admin_request(request)
    if "super_admin" not in actor.roles:
        raise OrchestrationError("ACTION_FORBIDDEN", "仅超级管理员可刷新模型余额。")
    result = await _runtime().llm.refresh_balance(actor=actor.actor_id)
    return api_success(result)


@app.get("/internal/v1/admin/llm/audit")
async def internal_llm_config_audit(limit: int = 200):
    rows = await asyncio.to_thread(_llm_settings_repository().audit_logs, limit=limit)
    return api_success({"items": rows})


class CustomerServiceProblemRef(BaseModel):
    """A problem as the original platform knows it (2026-12-04: read live, no collected copy)."""
    model_config = ConfigDict(extra="forbid")

    account_id: str = Field(min_length=1, max_length=191)
    external_id: str = Field(min_length=1, max_length=256)
    source_direction: str = Field(min_length=1, max_length=32)
    waybill_no: str = Field(default="", max_length=100)
    registered_at: str = Field(default="", max_length=40)


class CustomerServiceAISuggestRequest(CustomerServiceProblemRef):
    request_id: uuid.UUID
    force_regenerate: bool = Field(default=False, strict=True)


class CustomerServiceAICaseRequest(CustomerServiceProblemRef):
    request_id: uuid.UUID
    reply_text: str = Field(min_length=1, max_length=2000)
    prob_status: str = Field(default="", max_length=32)
    suggestion_id: uuid.UUID | None = None


class CustomerServiceAIStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    problems: list[CustomerServiceProblemRef] = Field(max_length=200)


_CUSTOMER_SERVICE_AI_STATUS = {"PROBLEM_NOT_FOUND": 404, "TEMPLATE_NOT_FOUND": 404, "AUTO_REPLY_NOT_FOUND": 404,
                               "CS_AI_UNAVAILABLE": 503, "PROBLEM_READ_FAILED": 502,
                               "CS_AI_FAILED": 502}


def _customer_service_ai_failure(exc: CustomerServiceAIError) -> JSONResponse:
    return JSONResponse(status_code=_CUSTOMER_SERVICE_AI_STATUS.get(exc.code, 409),
                        content=api_failure(exc.code, redact_text(exc.message)))


class ReceiptShareRefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    share_id: int = Field(ge=1)


@app.post("/internal/v1/admin/receipt-shares/refresh")
async def internal_receipt_share_refresh(req: ReceiptShareRefreshRequest, request: Request):
    """Start one share link's refresh in the background; the link row reports the result."""

    _require_console_admin_request(request)
    if receipt_share_runtime is None:
        return JSONResponse(status_code=503, content=api_failure(
            "RECEIPT_SHARE_UNAVAILABLE", "客户共享尚未配置图片存储，暂时不能刷新。"))
    receipt_share_runtime.request_refresh(req.share_id)
    return api_success({"share_id": req.share_id, "accepted": True})


@app.post("/internal/v1/admin/customer-service/ai/suggest")
async def internal_customer_service_ai_suggest(req: CustomerServiceAISuggestRequest, request: Request):
    """AI scenario and drafted reply for one published problem; advice only, never sent."""

    principal = _require_console_admin_request(request)
    if customer_service_ai is None:
        return JSONResponse(status_code=503, content=api_failure("CS_AI_UNAVAILABLE", "客服 AI 当前不可用"))
    try:
        result = await customer_service_ai.suggest(req.account_id, req.external_id, req.source_direction,
                                                   waybill_no=req.waybill_no, registered_at=req.registered_at,
                                                   actor_id=principal.actor_id, force_regenerate=req.force_regenerate,
                                                   request_id=str(req.request_id))
    except CustomerServiceAIError as exc:
        return _customer_service_ai_failure(exc)
    return api_success(result)


@app.post("/internal/v1/admin/customer-service/ai/cases")
async def internal_customer_service_ai_record_case(req: CustomerServiceAICaseRequest, request: Request):
    """Record a reply a person already sent as a learning case (idempotent by request id)."""

    principal = _require_console_admin_request(request)
    if customer_service_ai is None:
        return JSONResponse(status_code=503, content=api_failure("CS_AI_UNAVAILABLE", "客服 AI 当前不可用"))
    try:
        result = await customer_service_ai.record_case(
            request_id=str(req.request_id), account_id=req.account_id, external_id=req.external_id,
            source_direction=req.source_direction, reply_text=req.reply_text, prob_status=req.prob_status,
            suggestion_id=str(req.suggestion_id) if req.suggestion_id else None, actor_id=principal.actor_id,
            waybill_no=req.waybill_no, registered_at=req.registered_at,
        )
    except CustomerServiceAIError as exc:
        return _customer_service_ai_failure(exc)
    return api_success(result)


class CustomerServiceTemplateReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: uuid.UUID
    action: str = Field(pattern="^(approve|reject|retire|confirm|authorize|revoke)$")
    reply_template: str | None = Field(default=None, max_length=300)
    conditions: list[str] | None = Field(default=None, max_length=6)
    reason: str = Field(default="", max_length=500)


@app.get("/internal/v1/admin/customer-service/ai/templates")
async def internal_customer_service_ai_templates(request: Request):
    """Draft, active and to-be-reviewed handling templates with the cases they came from."""

    _require_console_admin_request(request)
    if customer_service_ai is None:
        return JSONResponse(status_code=503, content=api_failure("CS_AI_UNAVAILABLE", "客服 AI 当前不可用"))
    return api_success(await customer_service_ai.templates())


@app.post("/internal/v1/admin/customer-service/ai/templates/{template_id}/review")
async def internal_customer_service_ai_review_template(template_id: uuid.UUID, req: CustomerServiceTemplateReviewRequest,
                                                       request: Request):
    """A person approves (optionally edited), rejects, retires or re-confirms a template."""

    principal = _require_console_admin_request(request)
    if customer_service_ai is None:
        return JSONResponse(status_code=503, content=api_failure("CS_AI_UNAVAILABLE", "客服 AI 当前不可用"))
    edits = req.action == "approve"
    try:
        result = await customer_service_ai.review_template(
            str(template_id), action=req.action, actor_id=principal.actor_id,
            reply_template=req.reply_template if edits else None, conditions=req.conditions if edits else None,
            reason=req.reason)
    except CustomerServiceAIError as exc:
        return _customer_service_ai_failure(exc)
    return api_success(result)


class CustomerServiceAutoReplyFlagRequest(CustomerServiceProblemRef):
    request_id: uuid.UUID
    reason: str = Field(default="", max_length=500)


@app.post("/internal/v1/admin/customer-service/ai/auto-replies/flag")
async def internal_customer_service_ai_flag_auto_reply(req: CustomerServiceAutoReplyFlagRequest, request: Request):
    """A person marks an automatic reply wrong; its template stops replying automatically at once."""

    principal = _require_console_admin_request(request)
    if customer_service_ai is None:
        return JSONResponse(status_code=503, content=api_failure("CS_AI_UNAVAILABLE", "客服 AI 当前不可用"))
    try:
        result = await customer_service_ai.flag_auto_reply(req.account_id, req.external_id, req.source_direction,
                                                           actor_id=principal.actor_id, reason=req.reason)
    except CustomerServiceAIError as exc:
        return _customer_service_ai_failure(exc)
    return api_success(result)


@app.get("/internal/v1/admin/customer-service/ai/stats")
async def internal_customer_service_ai_stats(request: Request):
    """Learning progress per scenario: maturity and how advice was used in the last 30 days."""

    _require_console_admin_request(request)
    if customer_service_ai is None:
        return JSONResponse(status_code=503, content=api_failure("CS_AI_UNAVAILABLE", "客服 AI 当前不可用"))
    return api_success(await customer_service_ai.stats())


@app.post("/internal/v1/admin/customer-service/ai/status")
async def internal_customer_service_ai_status(req: CustomerServiceAIStatusRequest, request: Request):
    """Latest AI scenario per listed problem, for the list's AI column."""

    _require_console_admin_request(request)
    if customer_service_ai is None:
        return JSONResponse(status_code=503, content=api_failure("CS_AI_UNAVAILABLE", "客服 AI 当前不可用"))
    try:
        rows = await customer_service_ai.status(
            [(item.account_id, item.external_id, item.source_direction) for item in req.problems])
    except CustomerServiceAIError as exc:
        return _customer_service_ai_failure(exc)
    return api_success({"problems": rows})


class PluginFlowEditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: uuid.UUID
    instruction: str = Field(min_length=1, max_length=300)


class PluginFlowDryRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    flow: dict[str, Any]


def _plugin_flow_entry(automation_id: str):
    try:
        return _automation_plugins().catalog.require(automation_id)
    except Exception as exc:  # noqa: BLE001 - unknown or unreadable instance
        raise PluginFlowEditorError("PLUGIN_INSTANCE_NOT_FOUND", "没有找到这个插件实例。") from exc


def _plugin_flow_failure(exc: PluginFlowEditorError) -> JSONResponse:
    status = {"PLUGIN_INSTANCE_NOT_FOUND": 404, "FLOW_NOT_SUPPORTED": 409, "FLOW_AI_UNAVAILABLE": 503}.get(exc.code, 422)
    return JSONResponse(status_code=status, content=api_failure(exc.code, redact_text(exc.message)))


@app.get("/internal/v1/automation/instances/{automation_id}/flow")
async def internal_plugin_flow(automation_id: str, request: Request):
    """The instance's flow, its declared blocks and a plain-language description."""

    _require_console_admin_request(request)
    if plugin_flow_editor is None:
        return JSONResponse(status_code=503, content=api_failure("FLOW_UNAVAILABLE", "流程调整当前不可用"))
    try:
        return api_success(plugin_flow_editor.describe(await asyncio.to_thread(_plugin_flow_entry, automation_id)))
    except PluginFlowEditorError as exc:
        return _plugin_flow_failure(exc)


@app.post("/internal/v1/automation/instances/{automation_id}/flow/ai-edit")
async def internal_plugin_flow_ai_edit(automation_id: str, req: PluginFlowEditRequest, request: Request):
    """AI proposes a flow from the plugin's own blocks; nothing is saved."""

    principal = _require_console_admin_request(request)
    if plugin_flow_editor is None:
        return JSONResponse(status_code=503, content=api_failure("FLOW_UNAVAILABLE", "流程调整当前不可用"))
    try:
        entry = await asyncio.to_thread(_plugin_flow_entry, automation_id)
        return api_success(await plugin_flow_editor.propose(entry, req.instruction, actor_id=principal.actor_id))
    except PluginFlowEditorError as exc:
        return _plugin_flow_failure(exc)


@app.post("/internal/v1/automation/instances/{automation_id}/flow/dry-run")
async def internal_plugin_flow_dry_run(automation_id: str, req: PluginFlowDryRunRequest, request: Request):
    """Replay recent history through a flow's conditions; no block runs and nothing is written."""

    _require_console_admin_request(request)
    if plugin_flow_editor is None:
        return JSONResponse(status_code=503, content=api_failure("FLOW_UNAVAILABLE", "流程调整当前不可用"))
    try:
        entry = await asyncio.to_thread(_plugin_flow_entry, automation_id)
        return api_success(await plugin_flow_editor.dry_run(entry, req.flow))
    except PluginFlowEditorError as exc:
        return _plugin_flow_failure(exc)


@app.post("/internal/v1/admin/llm/candidates")
async def internal_save_llm_candidate(req: LLMConfigCandidateRequest, request: Request):
    repository = _llm_settings_repository()
    key = req.api_key.get_secret_value() if req.api_key is not None else None
    actor_id = _require_console_admin_request(request).actor_id
    config_id = await asyncio.to_thread(
        repository.save_candidate,
        provider=req.provider,
        model_id=req.model_id,
        api_key=key,
        actor=actor_id,
    )
    return api_success({"config_id": config_id})


@app.post("/internal/v1/admin/llm/models/refresh")
async def internal_refresh_llm_models(req: LLMConfigActionRequest):
    service = LLMCompatibilityService(_llm_settings_repository())
    models = await service.refresh_models(req.config_id)
    return api_success({"config_id": req.config_id, "models": models})


@app.post("/internal/v1/admin/llm/test")
async def internal_test_llm_candidate(req: LLMConfigActionRequest):
    service = LLMCompatibilityService(_llm_settings_repository())
    result = await service.test_candidate(req.config_id)
    return api_success(result)


@app.post("/internal/v1/admin/llm/activate")
async def internal_activate_llm_config(req: LLMConfigActionRequest, request: Request):
    repository = _llm_settings_repository()
    actor_id = _require_console_admin_request(request).actor_id
    await asyncio.to_thread(repository.activate, req.config_id, actor=actor_id)
    runtime_status = await _runtime().reload_llm_config()
    return api_success({"config_id": req.config_id, "runtime": runtime_status})


@app.post("/internal/v1/admin/llm/rollback")
async def internal_rollback_llm_config(req: LLMRollbackRequest, request: Request):
    repository = _llm_settings_repository()
    actor_id = _require_console_admin_request(request).actor_id
    config_id = await asyncio.to_thread(
        repository.rollback,
        actor=actor_id,
        config_id=req.config_id,
    )
    runtime_status = await _runtime().reload_llm_config()
    return api_success({"config_id": config_id, "runtime": runtime_status})


@app.post("/internal/v1/admin/llm/credentials/clear")
async def internal_clear_llm_credential(req: LLMClearCredentialRequest, request: Request):
    actor_id = _require_console_admin_request(request).actor_id
    await asyncio.to_thread(
        _llm_settings_repository().clear_credentials,
        req.provider,
        actor=actor_id,
    )
    runtime_status = await _runtime().reload_llm_config()
    return api_success(
        {"provider": req.provider, "configured": False, "runtime": runtime_status}
    )


@app.post("/knowledge", deprecated=True)
async def add_knowledge(req: KnowledgeRequest):
    record_id = _runtime().memory.add_knowledge(
        content=req.content,
        category=req.category,
        source=req.source,
    )
    return {"status": "ok", "id": record_id}


@app.post("/internal/v1/knowledge")
async def internal_add_knowledge(req: KnowledgeRequest):
    return api_success(await add_knowledge(req))


@app.get("/knowledge/search", deprecated=True)
async def search_knowledge(q: str, limit: int = 5):
    rows = _runtime().memory.search_knowledge(q, limit=max(1, min(limit, 20)))
    return {"query": q, "results": rows}


@app.get("/internal/v1/knowledge/search")
async def internal_search_knowledge(q: str, limit: int = 5):
    return api_success(await search_knowledge(q, limit))


@app.get("/tool-output/{tool_name}", deprecated=True)
async def get_tool_output(
    tool_name: str,
    request: Request,
    offset: int = 0,
    started_at: str = "",
):
    """获取工具的实时 shell 输出"""
    _require_console_admin_request(request)
    execution_runtime = _runtime()._execution_runtime
    if execution_runtime is None:
        raise HTTPException(status_code=503, detail="Execution runtime is unavailable")
    return execution_runtime.get_running_output(
        tool_name,
        offset=max(0, offset),
        started_at=started_at,
    )


@app.get("/internal/v1/tool-output/{tool_name}")
async def internal_get_tool_output(
    tool_name: str,
    request: Request,
    offset: int = 0,
    started_at: str = "",
):
    _require_console_admin_request(request)
    execution_runtime = _runtime()._execution_runtime
    if execution_runtime is None:
        raise HTTPException(status_code=503, detail="Execution runtime is unavailable")
    return api_success(
        execution_runtime.get_running_output(
            tool_name,
            offset=max(0, offset),
            started_at=started_at,
        )
    )


@app.get("/tool-logs", deprecated=True)
async def get_tool_logs(
    request: Request,
    limit: int = 20,
    tool_name: str | None = None,
    success: bool | None = None,
):
    _require_console_admin_request(request)
    rows = _runtime().memory.get_tool_logs(
        limit=max(1, min(limit, 100)),
        tool_name=tool_name,
        success=success,
    )
    return {
        "limit": max(1, min(limit, 100)),
        "tool_name": tool_name,
        "success": success,
        "rows": rows,
    }


@app.get("/internal/v1/tool-logs")
async def internal_get_tool_logs(
    request: Request,
    limit: int = 20,
    tool_name: str | None = None,
    success: bool | None = None,
):
    _require_console_admin_request(request)
    rows = _runtime().memory.get_tool_logs(
        limit=max(1, min(limit, 100)),
        tool_name=tool_name,
        success=success,
    )
    return api_success(
        {
            "limit": max(1, min(limit, 100)),
            "tool_name": tool_name,
            "success": success,
            "rows": rows,
        }
    )


@app.get("/scheduled-tasks", deprecated=True)
async def scheduled_tasks():
    return {"rows": _runtime().memory.list_scheduled_tasks()}


@app.get("/internal/v1/scheduled-tasks")
async def internal_scheduled_tasks(request: Request):
    _require_console_admin_request(request)
    return api_success({"rows": _runtime().memory.list_scheduled_tasks()})


@app.get("/workflow-resources", deprecated=True)
async def workflow_resources():
    return {"rows": list_workflow_resources()}


@app.get("/internal/v1/workflow-resources")
async def internal_workflow_resources():
    return api_success({"rows": list_workflow_resources()})


@app.post("/admin/import-phase7-resources", deprecated=True)
async def import_phase7_resource_configs():
    imported = import_phase7_resources()
    logger.info("Imported Phase 7 workflow resources into MySQL: %s", ", ".join(imported))
    return {"status": "ok", "imported": imported}


@app.post("/internal/v1/admin/import-phase7-resources")
async def internal_import_phase7_resource_configs():
    return api_success(await import_phase7_resource_configs())


if __name__ == "__main__":
    import uvicorn

    load_agent_environment()
    uvicorn.run(
        "main:app",
        host=os.getenv("AGENT_HOST", "127.0.0.1"),
        port=int(os.getenv("BOYI_RELEASE_PORT") or os.getenv("AGENT_PORT", "9000")),
        log_level=LOG_LEVEL.lower(),
        access_log=False,
    )
