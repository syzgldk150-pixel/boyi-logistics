"""Compatibility dispatcher for legacy http_service endpoints."""

from __future__ import annotations

import asyncio
import importlib
import logging
import os
import sys
import threading
import time
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, Field

from agent.tms_runtime.errors import TMSAuthStateError, auth_error_payload
from agent.tms_runtime.direct_execution import call_blocking
from agent.orchestration.models import OrchestrationError
from agent.tms_runtime.account_manager import resolve_account_params, resolve_role_account_params


logger = logging.getLogger("agent")

MODULE_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = MODULE_DIR / "scripts"
SCRIPTS_PACKAGE = "agent.tms_runtime.scripts"


class TaskRequest(BaseModel):
    params: dict[str, Any] = Field(default_factory=dict)
    timeout_sec: int = Field(default=600, ge=1, le=24 * 60 * 60)
    actor: dict[str, Any] | None = None
    actor_roles: list[str] = Field(default_factory=list)
    source: str = "legacy_api"
    idempotency_key: str | None = None


@dataclass(frozen=True)
class Target:
    module: str
    func: str
    max_concurrency: int = 3


SCAN_NEXT_CONCURRENCY = max(1, int(os.getenv("SCAN_NEXT_CONCURRENCY", "3")))

TARGETS: dict[str, Target] = {
    "delivery_status": Target(module=f"{SCRIPTS_PACKAGE}.Delivery_status", func="run_once"),
    "ronghui_tms_tracking": Target(module="agent.tms_runtime.scripts.ronghui_tms_tracking", func="run_once"),
    "yunda_waybill_tracking": Target(module=f"{SCRIPTS_PACKAGE}.yunda_waybill_tracking", func="run_once"),
    "tracking_query": Target(module=f"{SCRIPTS_PACKAGE}.tracking_query", func="run_once"),
    "get_qianshou": Target(module=f"{SCRIPTS_PACKAGE}.get_qianshou", func="run_once"),
    "get_sign_records": Target(
        module="agent.tms_runtime.scripts.get_sign_records",
        func="run_once",
    ),
    "yunda_waybill_entry": Target(module="agent.tms_runtime.scripts.yunda_waybill_entry", func="run_once"),
    "yunda_waybill_proxy": Target(module="agent.tms_runtime.scripts.yunda_waybill_proxy", func="run_once"),
    "receipts_sync": Target(module="agent.tms_runtime.scripts.receipts_sync", func="run_once"),
    "receipts_audit": Target(module="agent.tms_runtime.scripts.receipts_audit", func="run_once", max_concurrency=1),
    "customer_service_problem": Target(
        module="agent.tms_runtime.scripts.customer_service_problem",
        func="run_once",
        max_concurrency=6,
    ),
    "ronghui_waybill_proxy": Target(
        module="agent.tms_runtime.scripts.ronghui_waybill_proxy",
        func="run_once",
        max_concurrency=12,
    ),
    "waybill_tracking": Target(module=f"{SCRIPTS_PACKAGE}.waybill_tracking", func="run_once"),
    "query_waybill_detail": Target(module=f"{SCRIPTS_PACKAGE}.query_waybill_detail", func="run_once"),
}

TARGET_ACCOUNT_SYSTEMS: dict[str, str] = {
    "delivery_status": "ronghui",
    "get_qianshou": "r13",
    "get_sign_records": "ronghui",
    "ronghui_tms_tracking": "ronghui",
    "waybill_tracking": "ronghui",
    "query_waybill_detail": "ronghui",
    "yunda_waybill_tracking": "yunda",
    "yunda_waybill_entry": "yunda",
    "yunda_waybill_proxy": "yunda",
    "receipts_sync": "ronghui",
    "ronghui_waybill_proxy": "ronghui",
}

TARGET_ACCOUNT_PURPOSES: dict[str, str] = {
    "receipts_sync": "price",
    "ronghui_waybill_proxy": "price",
}

TARGET_REQUIRED_ACCOUNT_FIELDS: dict[str, str] = {
    "get_qianshou": "r13_account_id",
}

TARGET_PRIMARY_ACCOUNT_ROLE_FIELDS: dict[str, dict[str, str]] = {
    "get_qianshou": {
        "account_field": "r13_account_id",
        "output_account_field": "r13_account_id",
        "output_session_profile_field": "",
    },
}

TARGET_ACCOUNT_ROLE_FIELDS: dict[str, list[dict[str, str]]] = {}

_SEMAPHORES: dict[str, asyncio.Semaphore] = {
    name: asyncio.Semaphore(max(1, target.max_concurrency))
    for name, target in TARGETS.items()
}


def _sanitize_params_for_log(value: Any) -> Any:
    if isinstance(value, dict):
        sanitized = {}
        for key, item in value.items():
            if str(key).lower() in {
                "account",
                "aurora-token",
                "code",
                "mobile",
                "pass",
                "passwd",
                "password",
                "phone",
                "token",
                "user",
                "username",
                "validatecode",
            }:
                sanitized[str(key)] = "***"
            else:
                sanitized[str(key)] = _sanitize_params_for_log(item)
        return sanitized
    if isinstance(value, list):
        return [_sanitize_params_for_log(item) for item in value]
    return value


def _load_callable(target: Target) -> Callable[[dict[str, Any]], Any]:
    mod = importlib.import_module(target.module)
    if target.module.startswith(f"{SCRIPTS_PACKAGE}.") and _script_auth_is_stale(mod):
        # A legacy bare import can leave a script module cached with a TMSAuth
        # class from outside the packaged runtime.  Do not execute that mixed
        # module; rebuild it from the canonical package modules instead.
        _discard_stale_script_modules(target.module)
        mod = importlib.import_module(target.module)
    fn = getattr(mod, target.func, None)
    if fn is None or not callable(fn):
        raise AttributeError(f"{target.module}.{target.func} not found or not callable")
    return fn


def _module_is_from_scripts(module: object) -> bool:
    module_file = getattr(module, "__file__", None)
    if not isinstance(module_file, str):
        return False
    try:
        Path(module_file).resolve().relative_to(SCRIPTS_DIR.resolve())
    except ValueError:
        return False
    return True


def _script_auth_is_stale(module: object) -> bool:
    """Return whether a runtime script cached an auth class from outside its package."""

    auth = getattr(module, "TMSAuth", None)
    if auth is None:
        return False
    auth_module_name = getattr(auth, "__module__", "")
    expected_module_name = f"{SCRIPTS_PACKAGE}.login_manager"
    if auth_module_name != expected_module_name:
        return True
    return not _module_is_from_scripts(sys.modules.get(expected_module_name))


def _discard_stale_script_modules(module_name: str) -> None:
    """Remove only the cached runtime script/auth modules that failed isolation."""

    login_manager_name = f"{SCRIPTS_PACKAGE}.login_manager"
    for stale_name in (module_name, login_manager_name):
        stale_module = sys.modules.pop(stale_name, None)
        child_name = stale_name.rsplit(".", 1)[-1]
        package = sys.modules.get(SCRIPTS_PACKAGE)
        if stale_module is not None and getattr(package, child_name, None) is stale_module:
            delattr(package, child_name)


def _run_sync(fn: Callable[[dict[str, Any]], Any], params: dict[str, Any]) -> Any:
    return fn(params)


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    return str(value)


def _error_payload(exc: BaseException, *, override_type: str | None = None, override_error: str | None = None) -> dict[str, Any]:
    return {
        "ok": False,
        "error_type": override_type or type(exc).__name__,
        "error": override_error or str(exc),
    }


# The stale import repair in _load_callable can replace package-level modules.
_MODULE_LOAD_LOCK = threading.RLock()


def _prepare_target(name: str, params: dict[str, Any], require_account: bool):
    """Resolve local account state and load scripts away from the ASGI event loop."""
    target = TARGETS[name]
    input_params = dict(params)
    required_account_field = TARGET_REQUIRED_ACCOUNT_FIELDS.get(name, "")
    required_account_parts = required_account_field.split("_")
    required_account_alias = required_account_parts[0] + "".join(
        part.title() for part in required_account_parts[1:]
    )
    if required_account_field and not str(
        input_params.get(required_account_field)
        or input_params.get(required_account_alias)
        or ""
    ).strip():
        raise TMSAuthStateError(
            "AUTH_REQUIRED",
            "该自动化必须由项目设置显式传入绑定账号，禁止选择默认账号。",
        )
    primary_role_binding = TARGET_PRIMARY_ACCOUNT_ROLE_FIELDS.get(name)
    if primary_role_binding is not None:
        effective_params = resolve_role_account_params(
            input_params,
            account_field=primary_role_binding["account_field"],
            output_account_field=primary_role_binding["output_account_field"],
            output_session_profile_field=primary_role_binding[
                "output_session_profile_field"
            ],
        )
    else:
        default_system = TARGET_ACCOUNT_SYSTEMS.get(name, "")
        if name == "tracking_query":
            from agent.tms_runtime.scripts.tracking_query import _resolve_tracking_number, detect_tracking_provider
            provider = detect_tracking_provider(_resolve_tracking_number(input_params), input_params.get("provider"))
            default_system = provider if provider in {"ronghui", "yunda", "best"} else ""
            if provider == "best" and any(input_params.get(key) for key in (
                "session_profile", "account_id", "accountId", "account_purpose", "accountPurpose",
            )):
                raise TMSAuthStateError("ACCOUNT_BINDING_INVALID", "百世查单使用后台默认账号，不能指定其他会话。")
        elif name == "customer_service_problem":
            default_system = str(input_params.get("platform") or "")
        effective_params = resolve_account_params(
            input_params,
            default_system=default_system,
            default_purpose=TARGET_ACCOUNT_PURPOSES.get(name, ""),
        )
        if default_system == "best" and not effective_params.get("account_id"):
            raise TMSAuthStateError("ACCOUNT_NOT_FOUND", "请先在后台业务账号中启用百世快运账号并扫码登录。")
        if require_account and default_system and not effective_params.get("account_id"):
            raise TMSAuthStateError("AUTH_REQUIRED", "该业务查询未能确定实际业务账号，请检查账号设置。")
    for role_binding in TARGET_ACCOUNT_ROLE_FIELDS.get(name, []):
        effective_params = resolve_role_account_params(
            effective_params,
            account_field=role_binding["account_field"],
            output_session_profile_field=role_binding.get("output_session_profile_field", "session_profile"),
        )
    with _MODULE_LOAD_LOCK:
        fn = _load_callable(target)
    return fn, effective_params


async def execute_target(name: str, req: TaskRequest, *, wait_for_stop: bool = False,
                         read_lifecycle: Any = None) -> tuple[int, dict[str, Any]]:
    semaphore = _SEMAPHORES[name]
    if (wait_for_stop or read_lifecycle is not None) and semaphore.locked():
        return 409, {"ok": False, "error_code": "BUSINESS_RESOURCE_BUSY",
                     "error": "当前业务接口正在处理请求，请稍后重新操作。"}
    async with semaphore:
        logger.info(
            "tms start %s timeout_sec=%s params=%s",
            name,
            req.timeout_sec,
            _sanitize_params_for_log(req.params),
        )
        started = time.time()
        original_page_cancelled = None
        try:
            fn, effective_params = await call_blocking(
                _prepare_target, name, req.params, read_lifecycle is not None, timeout_sec=req.timeout_sec,
            )
            if name == "yunda_waybill_proxy":
                # to_thread survives wait_for cancellation. A queued raw page
                # request must not start network I/O after this caller expires.
                original_page_cancelled = threading.Event()
                effective_params["_original_page_deadline_monotonic"] = time.monotonic() + req.timeout_sec
                effective_params["_original_page_cancelled"] = original_page_cancelled
            if read_lifecycle is not None:
                account_ids = tuple(sorted({str(value) for key, value in effective_params.items()
                    if (key == "account_id" or key.endswith("_account_id")) and value}))
                result = await read_lifecycle.call_read(operation=f"tms.{name}", account_ids=account_ids,
                    handler=lambda: call_blocking(_run_sync, fn, effective_params, timeout_sec=req.timeout_sec))
            elif wait_for_stop:
                # A direct call must retain its execution scope while a real
                # synchronous platform request is still running. Cancelling a
                # coroutine alone cannot stop that HTTP request.
                result = await call_blocking(_run_sync, fn, effective_params, timeout_sec=req.timeout_sec)
            else:
                result = await asyncio.wait_for(
                    asyncio.to_thread(_run_sync, fn, effective_params),
                    timeout=req.timeout_sec,
                )
            cost = round(time.time() - started, 3)
            payload = _jsonable(result)
            task_ok = True
            if isinstance(payload, dict) and "ok" in payload:
                task_ok = bool(payload.get("ok"))
            logger.info("tms done %s cost_sec=%.3f", name, cost)
            return 200, {
                "ok": task_ok,
                "cost_sec": cost,
                "data": payload,
            }
        except TMSAuthStateError as exc:
            cost = round(time.time() - started, 3)
            logger.warning("tms auth %s code=%s cost_sec=%.3f", name, exc.code, cost)
            return 200, {
                **auth_error_payload(exc),
                "cost_sec": cost,
                "data": {},
            }
        except OrchestrationError as exc:
            return 409, {"ok": False, "error_code": exc.code, "error": str(exc)}
        except (asyncio.TimeoutError, TimeoutError) as exc:
            logger.warning("tms timeout %s after=%ss", name, req.timeout_sec)
            return 504, _error_payload(exc, override_type="Timeout", override_error=f"Task timeout after {req.timeout_sec}s")
        except Exception as exc:
            logger.error("tms error %s %s\n%s", name, exc, traceback.format_exc())
            return 500, _error_payload(exc)
        finally:
            if original_page_cancelled is not None:
                original_page_cancelled.set()
