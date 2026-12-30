"""Signed read-only entry. Each adapter resolves its exact menu on the current account."""
from __future__ import annotations

from datetime import datetime

import requests

from agent.tms_runtime.account_manager import get_account_manager
from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.direct_execution import call_blocking
from agent.tms_runtime.errors import TMSAuthStateError
from agent.tms_runtime.report_table import Budget, require, unique
from shared.platform_reports import ACCOUNTS, ZONE, checked


def _adapter(platform):
    if platform == "ronghui":
        from agent.tms_runtime import reports_ronghui as reports
    elif platform == "yunda":
        from agent.tms_runtime import reports_yunda as reports
    elif platform == "best":
        from agent.tms_runtime import reports_best as reports
    else:
        raise ValueError("请选择已授权的物流平台。")
    return reports


def _profile(params):
    descriptor = get_account_manager().require_active_binding_descriptor(params["account_id"])
    profile = descriptor.get("session_profile")
    if not profile or descriptor["system"] != params["platform"]:
        raise DirectBusinessError("ACCOUNT_PLATFORM_MISMATCH", "业务账号与平台绑定不一致。")
    return profile


def read_report(params, *, timeout_sec):
    try:
        query = checked(params)
        provider = _adapter(query["platform"])
        if query["action"] == "query":
            spec = unique(s for s in provider.REPORTS if s.name == query["report"])
            query = spec.prepare(query)
    except ValueError as error:
        raise DirectBusinessError("INVALID_BUSINESS_INPUT", str(error)) from None
    budget = Budget(timeout_sec)
    try:
        profile = _profile(query)
        with provider.open_reports(profile, budget) as reader:
            reports = reader.available()
            if query["action"] == "list":
                require(len(reports) == len({s.name for s in reports}), code="REPORT_NOT_ALLOWED")
                data = {"reports": [s.describe() for s in reports], "total": len(reports),
                        "status": "read" if reports else "no_data"}
            else:
                require(reports.count(spec) == 1, code="REPORT_NOT_ALLOWED")
                data = {**spec.describe(), **reader.read(spec, query)}
        if _profile(query) != profile:
            raise DirectBusinessError("ACCOUNT_PLATFORM_MISMATCH", "查询期间业务账号绑定已变更。")
        budget.remaining()
    except DirectBusinessError:
        raise
    except TMSAuthStateError:
        raise DirectBusinessError("AUTH_REQUIRED", "业务账号的登录状态不可用，请核对账号。") from None
    except requests.RequestException:
        raise DirectBusinessError("PLATFORM_UNREACHABLE", "原站请求失败，未能核对查询结果。") from None
    except (ValueError, KeyError, IndexError, AttributeError, TypeError, OverflowError):
        raise DirectBusinessError("PLATFORM_DATA_INVALID", "原站返回内容不完整或页面结构已变化。") from None
    return {**query, "account": dict(ACCOUNTS[query["platform"]])[query["account_id"]],
            "fetched_at": datetime.now(ZONE).strftime("%Y-%m-%d %H:%M:%S"), **data}


async def platform_reports_async(params, timeout_sec):
    return await call_blocking(lambda: read_report(params, timeout_sec=timeout_sec), timeout_sec=timeout_sec)
