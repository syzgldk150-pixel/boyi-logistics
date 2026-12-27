"""FastAPI routes for the embedded TMS runtime and session management."""

from __future__ import annotations

import copy
import threading
import time
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError

from agent.api_contracts import EnvelopedRoute
from agent.execution_boundary import EXECUTION_CAPABILITY_HEADER, authorize_tms_target
from agent.tms_runtime.account_contracts import PRICE_ACCOUNT_ID
from agent.tms_runtime.dispatch import TARGETS, TaskRequest, execute_target
from agent.tms_runtime.errors import TMSAuthStateError, auth_error_payload
from agent.tms_runtime.direct_business import DirectBusinessError, DirectBusinessService
from agent.tms_runtime.account_manager import get_account_manager
from agent.tms_runtime.monitoring import (
    build_complaint_cases,
    build_daily_sign_monitoring_snapshot,
    build_monitoring_detail_link,
    build_monitoring_items,
    build_monitoring_snapshot,
)
from shared import read_performance as read_metrics
from shared.mcp_business import BUSINESS_PREFIX, business_response, parse_business_request
from shared.redaction import redact_text
from shared.manual_entry_contracts import (
    manual_proxy_request_allowed,
)
router = APIRouter(route_class=EnvelopedRoute)

ACCOUNT_LIST_CACHE_TTL_SEC = 60
_ACCOUNT_LIST_CACHE: dict[str, Any] = {}
_ACCOUNT_LIST_CACHE_LOCK = threading.Lock()
_direct_business_service: DirectBusinessService | None = None


# Third-party active HTML/JS must not execute under the Console origin.  These
# targets remain registered only so old calls fail explicitly instead of
# falling through to another compatibility route.
DIRECT_MANUAL_TARGETS = frozenset()
DISABLED_ACTIVE_ORIGINAL_PAGE_TARGETS = frozenset(
    {"yunda_waybill_entry"}
)


COMPAT_TOOL_BY_TARGET: dict[str, str] = {
    "receipts_audit": "receipts_audit",
    "receipts_sync": "receipts_sync",
}

CUSTOMER_SERVICE_TOOL_BY_ACTION = {
    "query": "customer_service_problem_query",
    "detail": "customer_service_problem_detail",
    "fetch_attachment": "customer_service_problem_fetch_attachment",
    "mark_read": "customer_service_problem_mark_read",
    "reply": "customer_service_problem_reply",
    "publish": "customer_service_problem_publish",
    "upload_attachment": "customer_service_problem_upload_attachment",
    "process": "customer_service_problem_process",
    "lookup": "customer_service_problem_lookup",
}


COMPAT_READ_TARGETS = frozenset(
    {
        "delivery_status",
        "query_waybill_detail",
        "ronghui_tms_tracking",
        "tracking_query",
        "waybill_tracking",
        "yunda_waybill_tracking",
    }
)


def _compatibility_action_is_read(endpoint_name: str, params: dict[str, Any]) -> bool:
    if endpoint_name in COMPAT_READ_TARGETS:
        return True
    if endpoint_name == "customer_service_problem":
        return str(params.get("action") or "query").strip().lower() in {
            "query",
            "detail",
            "fetch_attachment",
            "lookup",
        }
    return False


def bind_direct_business_service(service: DirectBusinessService | None) -> None:
    global _direct_business_service
    _direct_business_service = service


async def _call_direct_business(operation: str, params: dict[str, Any], request: Request,
                                *, request_id: str, timeout_sec: int):
    service = _direct_business_service
    if service is None:
        return JSONResponse(status_code=503, content={"ok": False,
            "error_code": "BUSINESS_SERVICE_UNAVAILABLE", "error": "业务服务暂不可用。"})
    principal = getattr(getattr(request, "state", None), "console_principal", None)
    try:
        return await service.invoke(operation, params, principal=principal,
                                    request_id=request_id, timeout_sec=timeout_sec)
    except DirectBusinessError as exc:
        status = 403 if exc.code in {"TRUSTED_CONSOLE_ACTOR_REQUIRED", "BUSINESS_PERMISSION_REQUIRED"} else 422
        return JSONResponse(status_code=status, content={"ok": False, "error_code": exc.code, "error": str(exc)})
    except (ValueError, TypeError, KeyError):
        return JSONResponse(status_code=422, content={"ok": False,
            "error_code": "INVALID_BUSINESS_INPUT", "error": "业务请求字段不符合接口要求。"})


@router.post("/mcp/business/{operation}")
async def call_business_tool(operation: str, request: Request):
    # This router also has a deprecated, unversioned mount. Do not expose
    # the new transport there or reuse the separately authorized private MCP.
    if request.url.path != BUSINESS_PREFIX + operation:
        return JSONResponse(status_code=404, content={"ok": False, "error": "Not found"})
    service = _direct_business_service
    if service is None:
        return JSONResponse(status_code=503, content={"ok": False,
            "error_code": "BUSINESS_SERVICE_UNAVAILABLE", "error": "业务服务暂不可用。"})
    try:
        call, request_id, timeout = parse_business_request(operation, await request.json())
        result = await service.call_tool(
            call, principal=getattr(request.state, "console_principal", None),
            request_id=request_id, timeout_sec=timeout,
        )
    except DirectBusinessError as exc:
        status = 403 if exc.code in {"TRUSTED_CONSOLE_ACTOR_REQUIRED", "BUSINESS_PERMISSION_REQUIRED"} else 422
        return JSONResponse(status_code=status, content={"ok": False, "error_code": exc.code,
                                                         "error": redact_text(str(exc))})
    except (ValueError, TypeError, KeyError):
        return JSONResponse(status_code=422, content={"ok": False,
            "error_code": "INVALID_BUSINESS_INPUT", "error": "MCP 操作或参数无效。"})
    if result.get("ok") is False and not isinstance(result.get("error"), dict):
        result = {**result, "error": {"code": result.get("error_code") or "BUSINESS_CALL_FAILED",
                                      "message": redact_text(result.get("error") or "业务操作未成功。")}}
    return business_response(request_id, result)


@router.post("/business/{operation}")
async def direct_business_call(operation: str, request: Request):
    if operation == "waybill-order":
        return JSONResponse(status_code=404, content={"ok": False, "error": "Not found"})
    try:
        body = await request.json()
    except Exception:
        body = None
    if (not isinstance(body, dict) or set(body) - {"params", "request_id", "timeout_sec"}
            or not isinstance(body.get("params"), dict)):
        return JSONResponse(status_code=422, content={"ok": False,
            "error_code": "INVALID_BUSINESS_INPUT", "error": "业务请求格式无效。"})
    return await _call_direct_business(operation, body["params"], request,
        request_id=body.get("request_id", ""), timeout_sec=body.get("timeout_sec", 180))


def authorize_direct_manual_target(
    endpoint_name: str,
    params: dict[str, Any],
    *,
    console_principal_verified: bool = False,
) -> bool:
    """Allow only the reviewed isolated-origin original-page proxy contract."""

    if not console_principal_verified or endpoint_name not in {
        "ronghui_waybill_proxy",
        "yunda_waybill_proxy",
    }:
        return False
    provider = "ronghui" if endpoint_name == "ronghui_waybill_proxy" else "yunda"
    if str(params.get("proxy_prefix") or "") != f"/original/{provider}":
        return False
    return manual_proxy_request_allowed(provider, params)


class SubmitCodeRequest(BaseModel):
    code: str = ""


class CredentialsRequest(BaseModel):
    username: str = ""
    password: str = ""
    phone: str = ""


class AccountCreateRequest(BaseModel):
    account_id: str = ""
    system: str = ""
    name: str = ""
    account_purpose: str = ""


class AccountNameRequest(BaseModel):
    name: str = ""


class AccountActiveRequest(BaseModel):
    is_active: bool = True


class AccountAutoLoginRequest(BaseModel):
    enabled: bool = True


class MonitoringDetailLinkRequest(BaseModel):
    system: str = ""
    category_id: str = ""


def _success_response(payload: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, **payload}


def _account_manager():
    return get_account_manager()


def _account_list_payload(*, force: bool = False, validate: bool = True) -> dict[str, Any]:
    return {
        "accounts": _account_manager().list_accounts(
            include_status=True,
            validate=validate,
            force=force,
        )
    }


def _cache_age_sec(now: float, cached_at: float | None) -> int:
    if not cached_at:
        return 0
    return max(int(now - cached_at), 0)


def _account_list_cache_meta(
    *,
    cached: bool,
    stale: bool,
    refreshing: bool,
    cache_age_sec: int,
) -> dict[str, Any]:
    return {
        "cached": cached,
        "stale": stale,
        "refreshing": refreshing,
        "cache_age_sec": cache_age_sec,
    }


def _store_account_list_cache(payload: dict[str, Any]) -> None:
    with _ACCOUNT_LIST_CACHE_LOCK:
        _ACCOUNT_LIST_CACHE.clear()
        _ACCOUNT_LIST_CACHE.update(
            {
                "payload": copy.deepcopy(payload),
                "cached_at": time.time(),
            }
        )


def _invalidate_account_list_cache() -> None:
    with _ACCOUNT_LIST_CACHE_LOCK:
        _ACCOUNT_LIST_CACHE.clear()


def ensure_account_list_cache(accounts: list[dict[str, Any]]) -> bool:
    """Seed the shared account snapshot without replacing fresher monitor results."""
    with _ACCOUNT_LIST_CACHE_LOCK:
        if isinstance(_ACCOUNT_LIST_CACHE.get("payload"), dict):
            return False
        _ACCOUNT_LIST_CACHE.update(
            {
                "payload": {"accounts": copy.deepcopy(accounts)},
                "cached_at": time.time(),
            }
        )
        return True


def update_account_list_cache_status(status_payload: dict[str, Any]) -> bool:
    """Update one cached account row with a freshly checked status payload."""
    account_id = str(status_payload.get("account_id") or "").strip()
    if not account_id:
        return False

    with _ACCOUNT_LIST_CACHE_LOCK:
        payload = _ACCOUNT_LIST_CACHE.get("payload")
        if not isinstance(payload, dict):
            return False
        accounts = payload.get("accounts")
        if not isinstance(accounts, list):
            return False
        for account in accounts:
            if not isinstance(account, dict):
                continue
            if str(account.get("account_id") or "").strip() != account_id:
                continue
            account["status"] = copy.deepcopy(dict(status_payload))
            for key in (
                "auto_login_enabled",
                "auto_login_failure_count",
                "auto_login_failure_limit",
                "auto_login_blocked",
                "is_active",
            ):
                if key in status_payload:
                    account[key] = copy.deepcopy(status_payload[key])
            _ACCOUNT_LIST_CACHE["cached_at"] = time.time()
            return True
    return False


def _cached_account_list_response(*, force: bool = False, prefer_cached: bool = False) -> dict[str, Any]:
    now = time.time()
    with _ACCOUNT_LIST_CACHE_LOCK:
        cached_payload = copy.deepcopy(_ACCOUNT_LIST_CACHE.get("payload"))
        cached_at = _ACCOUNT_LIST_CACHE.get("cached_at")

    if prefer_cached and cached_payload:
        age = _cache_age_sec(now, cached_at if isinstance(cached_at, (int, float)) else None)
        return _success_response(
            {
                **cached_payload,
                **_account_list_cache_meta(
                    cached=True,
                    stale=age >= ACCOUNT_LIST_CACHE_TTL_SEC,
                    refreshing=False,
                    cache_age_sec=age,
                ),
            }
        )

    # Cached reads are deliberately passive. The Agent monitor owns periodic
    # validation and writes its final result into this shared snapshot.
    payload = _account_list_payload(
        force=False if prefer_cached else force,
        validate=not prefer_cached,
    )
    _store_account_list_cache(payload)
    return _success_response(
        {
            **payload,
            **_account_list_cache_meta(
                cached=False,
                stale=False,
                refreshing=False,
                cache_age_sec=0,
            ),
        }
    )


def _account_error_response(exc: TMSAuthStateError, *, status_code: int = 400) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=auth_error_payload(exc))


@router.get("/admin/accounts")
def automation_accounts(force: bool = False, prefer_cached: bool = False):
    return _cached_account_list_response(force=force, prefer_cached=prefer_cached)


@router.post("/admin/accounts")
def automation_account_create(req: AccountCreateRequest):
    try:
        account = _account_manager().create_account(
            account_id=req.account_id,
            system=req.system,
            name=req.name,
            account_purpose=req.account_purpose,
        )
        _invalidate_account_list_cache()
        return _success_response({"account": account})
    except TMSAuthStateError as exc:
        return _account_error_response(exc)


@router.get("/admin/accounts/{account_id}/status")
def automation_account_status(account_id: str, force: bool = False):
    try:
        status = _account_manager().check_status_with_auto_login(account_id, force=force)
        update_account_list_cache_status(status)
        return _success_response(status)
    except TMSAuthStateError as exc:
        return _account_error_response(exc)


@router.post("/admin/accounts/{account_id}/name")
def automation_account_update_name(account_id: str, req: AccountNameRequest):
    try:
        account = _account_manager().update_name(account_id, req.name)
        _invalidate_account_list_cache()
        return _success_response({"account": account})
    except TMSAuthStateError as exc:
        return _account_error_response(exc)


@router.post("/admin/accounts/{account_id}/credentials")
def automation_account_save_credentials(account_id: str, req: CredentialsRequest):
    try:
        credentials = _account_manager().save_credentials(
            account_id,
            username=req.username,
            password=req.password,
            phone=req.phone,
        )
        _invalidate_account_list_cache()
        return _success_response({"credentials": credentials})
    except TMSAuthStateError as exc:
        return _account_error_response(exc)


@router.post("/admin/accounts/{account_id}/credentials/clear")
def automation_account_clear_credentials(account_id: str):
    try:
        credentials = _account_manager().clear_credentials(account_id)
        _invalidate_account_list_cache()
        return _success_response({"credentials": credentials})
    except TMSAuthStateError as exc:
        return _account_error_response(exc)


@router.post("/admin/accounts/{account_id}/login")
def automation_account_login(account_id: str):
    try:
        status = _account_manager().login(account_id)
        update_account_list_cache_status(status)
        return _success_response(status)
    except TMSAuthStateError as exc:
        return JSONResponse(status_code=200, content=auth_error_payload(exc))


@router.post("/admin/accounts/{account_id}/submit-code")
def automation_account_submit_code(account_id: str, req: SubmitCodeRequest):
    try:
        status = _account_manager().submit_code(account_id, req.code)
        update_account_list_cache_status(status)
        return _success_response(status)
    except TMSAuthStateError as exc:
        return JSONResponse(status_code=200, content=auth_error_payload(exc))


@router.post("/admin/accounts/{account_id}/clear-session")
def automation_account_clear_session(account_id: str):
    try:
        status = _account_manager().clear_session(account_id)
        update_account_list_cache_status(status)
        return _success_response(status)
    except TMSAuthStateError as exc:
        return _account_error_response(exc)


@router.post("/admin/accounts/{account_id}/default")
def automation_account_set_default(account_id: str):
    try:
        account = _account_manager().set_default(account_id)
        _invalidate_account_list_cache()
        return _success_response({"account": account})
    except TMSAuthStateError as exc:
        return _account_error_response(exc)


@router.post("/admin/accounts/{account_id}/active")
def automation_account_set_active(account_id: str, req: AccountActiveRequest):
    try:
        account = _account_manager().set_active(account_id, req.is_active)
        _invalidate_account_list_cache()
        return _success_response({"account": account})
    except TMSAuthStateError as exc:
        return _account_error_response(exc)


@router.post("/admin/accounts/{account_id}/auto-login")
def automation_account_set_auto_login(account_id: str, req: AccountAutoLoginRequest):
    try:
        account = _account_manager().set_auto_login(account_id, req.enabled)
        _invalidate_account_list_cache()
        return _success_response({"account": account})
    except TMSAuthStateError as exc:
        return _account_error_response(exc)


@router.get("/admin/tms/session/status")
def tms_session_status(force: bool = False):
    return _success_response(_account_manager().describe_status("ronghui_default", validate=True, force=force))


@router.post("/admin/tms/session/send-code")
def tms_session_send_code():
    try:
        status = _account_manager().login("ronghui_default")
        update_account_list_cache_status(status)
        return _success_response(status)
    except TMSAuthStateError as exc:
        return JSONResponse(status_code=200, content=auth_error_payload(exc))


@router.get("/admin/tms/session/credentials")
def tms_session_credentials():
    return _success_response(_account_manager().public_credentials("ronghui_default"))


@router.post("/admin/tms/session/credentials")
def tms_session_save_credentials(req: CredentialsRequest):
    try:
        credentials = _account_manager().save_credentials(
            "ronghui_default",
            username=req.username,
            password=req.password,
            phone=req.phone,
        )
        _invalidate_account_list_cache()
        return _success_response(credentials)
    except TMSAuthStateError as exc:
        return JSONResponse(status_code=200, content=auth_error_payload(exc))


@router.post("/admin/tms/session/credentials/clear")
def tms_session_clear_credentials():
    credentials = _account_manager().clear_credentials("ronghui_default")
    _invalidate_account_list_cache()
    return _success_response(credentials)


@router.post("/admin/tms/session/submit-code")
def tms_session_submit_code(req: SubmitCodeRequest):
    try:
        status = _account_manager().submit_code("ronghui_default", req.code)
        update_account_list_cache_status(status)
        return _success_response(status)
    except TMSAuthStateError as exc:
        return JSONResponse(status_code=200, content=auth_error_payload(exc))


@router.post("/admin/tms/session/clear")
def tms_session_clear():
    status = _account_manager().clear_session("ronghui_default")
    update_account_list_cache_status(status)
    return _success_response(status)


@router.get("/admin/tms/price-session/status")
def tms_price_session_status(force: bool = False):
    return _success_response(_account_manager().describe_status(PRICE_ACCOUNT_ID, validate=True, force=force))


@router.post("/admin/tms/price-session/send-code")
def tms_price_session_send_code():
    try:
        status = _account_manager().login(PRICE_ACCOUNT_ID)
        update_account_list_cache_status(status)
        return _success_response(status)
    except TMSAuthStateError as exc:
        return JSONResponse(status_code=200, content=auth_error_payload(exc))


@router.get("/admin/tms/price-session/credentials")
def tms_price_session_credentials():
    return _success_response(_account_manager().public_credentials(PRICE_ACCOUNT_ID))


@router.post("/admin/tms/price-session/credentials")
def tms_price_session_save_credentials(req: CredentialsRequest):
    try:
        credentials = _account_manager().save_credentials(
            PRICE_ACCOUNT_ID,
            username=req.username,
            password=req.password,
            phone=req.phone,
        )
        _invalidate_account_list_cache()
        return _success_response(credentials)
    except TMSAuthStateError as exc:
        return JSONResponse(status_code=200, content=auth_error_payload(exc))


@router.post("/admin/tms/price-session/credentials/clear")
def tms_price_session_clear_credentials():
    credentials = _account_manager().clear_credentials(PRICE_ACCOUNT_ID)
    _invalidate_account_list_cache()
    return _success_response(credentials)


@router.post("/admin/tms/price-session/submit-code")
def tms_price_session_submit_code(req: SubmitCodeRequest):
    try:
        status = _account_manager().submit_code(PRICE_ACCOUNT_ID, req.code)
        update_account_list_cache_status(status)
        return _success_response(status)
    except TMSAuthStateError as exc:
        return JSONResponse(status_code=200, content=auth_error_payload(exc))


@router.post("/admin/tms/price-session/clear")
def tms_price_session_clear():
    status = _account_manager().clear_session(PRICE_ACCOUNT_ID)
    update_account_list_cache_status(status)
    return _success_response(status)


@router.get("/admin/tms/yunda-session/status")
def tms_yunda_session_status(force: bool = False):
    return _success_response(_account_manager().describe_status("yunda_default", validate=True, force=force))


@router.post("/admin/tms/yunda-session/send-code")
def tms_yunda_session_send_code():
    try:
        status = _account_manager().login("yunda_default")
        update_account_list_cache_status(status)
        return _success_response(status)
    except TMSAuthStateError as exc:
        return JSONResponse(status_code=200, content=auth_error_payload(exc))


@router.get("/admin/tms/yunda-session/credentials")
def tms_yunda_session_credentials():
    return _success_response(_account_manager().public_credentials("yunda_default"))


@router.post("/admin/tms/yunda-session/credentials")
def tms_yunda_session_save_credentials(req: CredentialsRequest):
    try:
        credentials = _account_manager().save_credentials(
            "yunda_default",
            username=req.username,
            password=req.password,
            phone=req.phone,
        )
        _invalidate_account_list_cache()
        return _success_response(credentials)
    except TMSAuthStateError as exc:
        return JSONResponse(status_code=200, content=auth_error_payload(exc))


@router.post("/admin/tms/yunda-session/credentials/clear")
def tms_yunda_session_clear_credentials():
    credentials = _account_manager().clear_credentials("yunda_default")
    _invalidate_account_list_cache()
    return _success_response(credentials)


@router.post("/admin/tms/yunda-session/submit-code")
def tms_yunda_session_submit_code(req: SubmitCodeRequest):
    try:
        status = _account_manager().submit_code("yunda_default", req.code)
        update_account_list_cache_status(status)
        return _success_response(status)
    except TMSAuthStateError as exc:
        return JSONResponse(status_code=200, content=auth_error_payload(exc))


@router.post("/admin/tms/yunda-session/clear")
def tms_yunda_session_clear():
    status = _account_manager().clear_session("yunda_default")
    update_account_list_cache_status(status)
    return _success_response(status)


@router.get("/admin/monitoring/snapshot")
def monitoring_snapshot(systems: str = "yunda,ronghui", force: bool = False, prefer_cached: bool = False,
                        first_pages: bool = False):
    selected = [item.strip() for item in str(systems or "").split(",") if item.strip()]
    read_metrics.worker_started()
    with read_metrics.stage("external_ms"):
        options = {"first_pages": True} if first_pages and force and not prefer_cached else {}
        return build_monitoring_snapshot(systems=selected, force=force, prefer_cached=prefer_cached, **options)


@router.get("/admin/monitoring/daily-sign")
def monitoring_daily_sign(force: bool = False, target_date: str = "", prefer_cached: bool = False):
    return build_daily_sign_monitoring_snapshot(force=force, target_date=target_date, prefer_cached=prefer_cached)


@router.get("/admin/monitoring/items")
def monitoring_items(
    system: Literal["ronghui", "yunda"],
    category_id: str = "",
    page: int = Query(default=1, ge=1, le=10_000),
    force: bool = False,
):
    read_metrics.worker_started()
    with read_metrics.stage("external_ms"):
        return build_monitoring_items(system=system, category_id=category_id, page=page, force=force)


@router.get("/admin/monitoring/cases")
def monitoring_cases(
    date_from: str,
    date_to: str,
    categories: str = "",
    keyword: str = Query(default="", max_length=64),
    open_only: bool = True,
):
    """投诉/仲裁页的完整列表（只读），与消息中心同一读取和条目。"""
    return build_complaint_cases(categories=[part for part in categories.split(",") if part], date_from=date_from,
                                 date_to=date_to, keyword=keyword, open_only=open_only)


@router.post("/admin/monitoring/detail-link")
def monitoring_detail_link(req: MonitoringDetailLinkRequest):
    if hasattr(req, "model_dump"):
        payload = req.model_dump()
    else:
        payload = req.dict()
    return build_monitoring_detail_link(payload)


def _normalize_task_request(raw_payload: Any) -> TaskRequest:
    if isinstance(raw_payload, dict) and (
        "params" in raw_payload
        or "timeout_sec" in raw_payload
    ):
        return TaskRequest(**raw_payload)
    if isinstance(raw_payload, dict):
        return TaskRequest(params=raw_payload)
    return TaskRequest(params={})


def _compat_idempotency_key(request: Request) -> str:
    return str(
        request.headers.get("Idempotency-Key")
        or request.headers.get("X-Idempotency-Key")
        or ""
    ).strip()


def _read_idempotency_key(endpoint_name: str, params: dict[str, Any]) -> str:
    del endpoint_name, params
    # Compatibility reads are safe to repeat and must observe fresh source
    # state.  Callers may still provide Idempotency-Key to dedupe their own
    # retry; without one, each read receives a new Run instead of reusing a
    # stale historical result forever.
    return f"legacy-tms-read:{uuid.uuid4()}"


def _without_empty_values(params: dict[str, Any]) -> dict[str, Any]:
    return {
        str(key): value
        for key, value in params.items()
        if value is not None and (not isinstance(value, str) or value.strip())
    }


def _coerce_compatibility_integer(params: dict[str, Any], key: str) -> None:
    value = params.get(key)
    if isinstance(value, str) and value.strip().isdigit():
        params[key] = int(value.strip())


def _normalize_receipts_sync_params(params: dict[str, Any]) -> dict[str, Any]:
    allowed = (
        "platform",
        "direction",
        "date_from",
        "date_to",
        "q",
        "receipt_status",
        "date_type",
        "code_type",
        "page_size",
        "max_pages",
        "timeout_sec",
        "source_workers",
    )
    normalized = _without_empty_values({key: params.get(key) for key in allowed})
    normalized["platform"] = str(normalized.get("platform") or "all").strip().lower()
    direction = str(normalized.get("direction") or "both").strip().lower()
    normalized["direction"] = "both" if direction == "all" else direction
    for key in ("page_size", "max_pages", "timeout_sec", "source_workers"):
        _coerce_compatibility_integer(normalized, key)
    return normalized


def _normalize_receipts_audit_params(params: dict[str, Any]) -> dict[str, Any]:
    # raw_payload can contain credentials and mutable third-party fields.  A
    # governed audit must locate the current external record again by one of
    # the explicit identifiers and fail if that lookup is not unique.
    allowed = (
        "receipt_id",
        "platform",
        "direction",
        "result",
        "reason",
        "waybill_no",
        "receipt_no",
        "return_waybill_no",
    )
    return _without_empty_values({key: params.get(key) for key in allowed})


def _normalize_customer_service_params(
    action: str,
    params: dict[str, Any],
) -> dict[str, Any]:
    """Flatten the deprecated wide payload into one precise tool contract."""

    item = params.get("item") if isinstance(params.get("item"), dict) else {}
    payload = params.get("payload") if isinstance(params.get("payload"), dict) else {}
    filters = params.get("filters") if isinstance(params.get("filters"), dict) else {}
    normalized: dict[str, Any] = {
        "platform": params.get("platform"),
        "account_id": params.get("account_id"),
        "account_label": params.get("account_label"),
    }
    if action == "query":
        for key in (
            "direction",
            "q",
            "waybill_no",
            "date_from",
            "date_to",
            "page",
            "rows",
            "page_size",
        ):
            normalized[key] = filters.get(key, params.get(key))
        for key in ("page", "rows", "page_size"):
            _coerce_compatibility_integer(normalized, key)
    elif action == "detail":
        for key in ("external_id", "source_direction", "waybill_no", "status"):
            normalized[key] = item.get(key, params.get(key))
    elif action == "mark_read":
        normalized["external_id"] = item.get("external_id", params.get("external_id"))
    elif action == "reply":
        for key in ("external_id", "source_direction", "waybill_no", "status", "registered_at"):
            normalized[key] = item.get(key, params.get(key))
        for key in ("reply_text", "prob_status", "old_prob_status", "review_entry_status", "pick_type", "pickup_day",
                      "pickup_hour", "return_opinion", "drivers", "attachments"):
            normalized[key] = payload.get(key, params.get(key))
    elif action == "fetch_attachment":
        normalized["source_url"] = payload.get("source_url", params.get("source_url"))
    elif action == "publish":
        normalized["payload"] = payload
    elif action == "upload_attachment":
        normalized["file_path"] = payload.get("file_path", params.get("file_path"))
    return _without_empty_values(normalized)


def _normalize_compatibility_params(
    endpoint_name: str,
    params: dict[str, Any],
) -> dict[str, Any]:
    if endpoint_name == "receipts_sync":
        return _normalize_receipts_sync_params(params)
    if endpoint_name == "receipts_audit":
        return _normalize_receipts_audit_params(params)
    if endpoint_name == "customer_service_problem":
        action = str(params.get("action") or "query").strip().lower()
        return _normalize_customer_service_params(action, params)
    return dict(params)


def _build_handler(endpoint_name: str):
    async def _handler(request: Request):
        try:
            raw_payload = await request.json()
        except Exception:
            return JSONResponse(
                status_code=400,
                content={
                    "ok": False,
                    "error_code": "INVALID_JSON_BODY",
                    "error": "request body must be valid JSON",
                },
            )
        if not isinstance(raw_payload, dict):
            return JSONResponse(
                status_code=400,
                content={
                    "ok": False,
                    "error_code": "INVALID_REQUEST_BODY",
                    "error": "request body must be a JSON object",
                },
            )
        try:
            req = _normalize_task_request(raw_payload)
        except ValidationError:
            return JSONResponse(
                status_code=422,
                content={
                    "ok": False,
                    "error_code": "INVALID_TASK_REQUEST",
                    "error": "request does not match the task contract",
                },
            )
        if endpoint_name in DISABLED_ACTIVE_ORIGINAL_PAGE_TARGETS:
            return JSONResponse(
                status_code=410,
                content={
                    "ok": False,
                    "error_code": "ACTIVE_ORIGINAL_PAGE_DISABLED",
                    "error": "third-party active original pages are disabled under the Console origin",
                },
            )
        execution_capability = str(
            request.headers.get(EXECUTION_CAPABILITY_HEADER) or ""
        ).strip()
        if authorize_tms_target(
            execution_capability,
            endpoint_name,
            request_params=req.params,
        ):
            lifecycle = (_direct_business_service.invocation_service if _direct_business_service is not None
                and _compatibility_action_is_read(endpoint_name, req.params) else None)
            options = {"read_lifecycle": lifecycle} if lifecycle is not None else {}
            status_code, payload = await execute_target(endpoint_name, req, **options)
            if status_code != 200:
                return JSONResponse(status_code=status_code, content=payload)
            return payload
        if authorize_direct_manual_target(
            endpoint_name,
            req.params,
            console_principal_verified=isinstance(
                getattr(getattr(request, "state", None), "console_principal", None),
                dict,
            ),
        ):
            status_code, payload = await execute_target(endpoint_name, req)
            if status_code != 200:
                return JSONResponse(status_code=status_code, content=payload)
            return payload
        if endpoint_name in COMPAT_READ_TARGETS:
            return await _call_direct_business(endpoint_name, req.params, request,
                request_id=str(uuid.uuid4()), timeout_sec=req.timeout_sec)
        if endpoint_name == "customer_service_problem":
            action = str(req.params.get("action") or "query").strip().lower()
            return await _call_direct_business(
                "customer-service-" + action.replace("_", "-"),
                _normalize_customer_service_params(action, req.params), request,
                request_id=str(uuid.uuid4()) if action in {"query", "detail", "fetch_attachment", "lookup"}
                    else str(req.idempotency_key or "").rsplit(":", 1)[-1],
                timeout_sec=req.timeout_sec,
            )
        if endpoint_name == "receipts_audit":
            return await _call_direct_business("receipts-audit", _normalize_receipts_audit_params(req.params), request,
                request_id=str(req.idempotency_key or "").rsplit(":", 1)[-1], timeout_sec=req.timeout_sec)
        if endpoint_name in {"ronghui_waybill_proxy", "yunda_waybill_proxy"}:
            if not isinstance(getattr(getattr(request, "state", None), "console_principal", None), dict):
                return JSONResponse(status_code=403, content={"ok": False,
                    "error_code": "TRUSTED_CONSOLE_ACTOR_REQUIRED", "error": "需要真实管理员会话。"})
            return JSONResponse(status_code=410, content={"ok": False,
                "error_code": "DIRECT_TMS_ENTRY_DISABLED", "error": "该原平台接口未开放。"})
        return JSONResponse(status_code=410, content={"ok": False,
            "error_code": "PLUGIN_ENTRY_REQUIRED",
            "error": "请通过已安装插件的明确入口执行此操作。"})

    return _handler


for _endpoint_name in TARGETS:
    router.add_api_route(
        f"/tms/{_endpoint_name}",
        _build_handler(_endpoint_name),
        methods=["POST"],
        name=f"tms_{_endpoint_name}",
    )
