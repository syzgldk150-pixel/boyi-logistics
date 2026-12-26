"""Bind a single read-only 新湘对账 request to the current Yunda send account."""
from __future__ import annotations

import asyncio
from contextlib import closing
from time import monotonic

import requests

from agent.orchestration.models import OrchestrationError
from agent.tms_runtime import account_manager
from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.direct_execution import call_blocking
from agent.tms_runtime.errors import TMSAuthStateError
from agent.xinxiang_reconciliation import query_xinxiang_day
from plugin_core_adapters.waybill_query import prepare_waybill_sources
from plugin_core_adapters.waybill_query_scope import source_session
from shared.xinxiang_reconciliation import parse_day


def _target_date(params):
    if set(params) != {"target_date"}:
        raise DirectBusinessError("INVALID_BUSINESS_INPUT", "新湘对账只接受一个发件日期。")
    try:
        return parse_day(params["target_date"]).isoformat()
    except ValueError as exc:
        raise DirectBusinessError("INVALID_BUSINESS_INPUT", "请选择 YYYY-MM-DD 格式的有效发件日期。") from exc


def _read_day(day, account_id):
    # Use the same connection as the original platform query, without publishing a daily snapshot.
    manager = account_manager.get_account_manager()
    binding = dict(manager.require_active_binding_descriptor(account_id))
    if (binding.get("account_id") != account_id or binding.get("system") != "yunda"
            or binding.get("account_purpose") != "general" or not binding.get("session_profile")):
        raise DirectBusinessError("WAYBILL_ACCOUNT_BINDING_MISMATCH", "韵达寄件账号已变更，请重新查询。")
    session = source_session(binding)
    if session is None:
        raise DirectBusinessError("BLOCKED_LOGIN", "韵达寄件账号尚未登录。")
    with closing(session):
        result = query_xinxiang_day(day, session=session)
    # A default change can leave the original account enabled. Check both the
    # default selection and its exact active binding before exposing the rows.
    current, _ = prepare_waybill_sources(["yunda"])
    if current != (account_id,) or manager.require_active_binding_descriptor(account_id) != binding:
        raise DirectBusinessError("WAYBILL_ACCOUNT_BINDING_MISMATCH", "查询期间韵达寄件账号已变更，请重新查询。")
    if (not isinstance(result, dict) or set(result) != {"date", "rows", "errors"} or result["date"] != day
            or not isinstance(result["rows"], list) or not all(isinstance(row, dict) for row in result["rows"])
            or not isinstance(result["errors"], list)
            or not all(isinstance(item, str) and item.strip() for item in result["errors"])):
        raise DirectBusinessError("INVALID_BUSINESS_RESPONSE", "韵达返回的发件日期或对账明细无效。")
    return {**result, "account_id": account_id}


def build_xinxiang_read(invocations):
    async def read(params, timeout_sec):
        day = _target_date(params)
        deadline = monotonic() + timeout_sec
        try:
            accounts, _ = await call_blocking(prepare_waybill_sources, ["yunda"], timeout_sec=min(timeout_sec, 30))
            if len(accounts) != 1 or not isinstance(accounts[0], str) or not accounts[0].strip():
                raise DirectBusinessError("WAYBILL_ACCOUNT_BINDING_UNAVAILABLE", "请核对韵达默认寄件账号是否唯一且已启用。")

            async def work():
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                return await call_blocking(_read_day, day, accounts[0], timeout_sec=remaining)

            return await invocations.call_read(operation="xinxiang-yunda-day", account_ids=accounts, handler=work)
        except (DirectBusinessError, OrchestrationError):
            raise
        except TMSAuthStateError as exc:
            raise DirectBusinessError("BLOCKED_LOGIN", "韵达寄件账号不可用，请检查账号和登录状态。") from exc
        except (asyncio.TimeoutError, TimeoutError, requests.Timeout) as exc:
            raise DirectBusinessError("XINXIANG_QUERY_TIMEOUT", "韵达寄件查询超时，请重试。") from exc
        except requests.RequestException as exc:
            raise DirectBusinessError("PLATFORM_UNREACHABLE", "韵达寄件查询连接失败，请重试。") from exc
        except (ValueError, KeyError, TypeError) as exc:
            raise DirectBusinessError("PLATFORM_DATA_INVALID", "韵达寄件数据不完整或格式无效，请核对原平台。") from exc
        except Exception as exc:
            # Unknown provider exceptions may contain raw platform data.
            raise DirectBusinessError("XINXIANG_QUERY_FAILED", "读取韵达寄件数据失败，请稍后重试。") from exc

    return read
