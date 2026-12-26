"""One read-only original-page site search. No generic lookup or account selection."""
from __future__ import annotations

import re
from uuid import uuid4

from jsonschema import Draft202012Validator

from agent.boyi_mcp import ToolProblem, after_sales, queries
from agent.tms_runtime.direct_execution import call_blocking
from shared.identity_permissions import CONSOLE
from shared.identity_routes import business_permission
from shared.original_page_actions import site_search_key

NAME = "query_carrier_sites"
OPERATION = "customer-service-lookup"
PLATFORMS = ("ronghui", "yunda")
TOOL = queries._tool(NAME, "在融辉或韵达的原站网点候选列表按名称或编号查网点，每账号最多 20 个。"
                     "合并相同网点，不自动选站。没有可核实的总数或超过一页时范围不完整。"
                     "三平台按详细地址匹配用 request_route_quotes。",
                     keyword={"type": "string", "minLength": 1, "maxLength": 30})
TOOL["inputSchema"]["properties"]["platform"]["enum"] = list(PLATFORMS)
_SCHEMA = Draft202012Validator(TOOL["inputSchema"])


def _key(value):
    try:
        return (isinstance(value, str) and value == site_search_key(value)
                and not re.search(r"[0-9]{11}|[\r\n]", value))
    except ValueError:
        return False


def permitted(params):
    """Also enforce the exact adapter, field set and non-editing operation at the final boundary."""
    if not isinstance(params, dict) or set(params) != {"account_id", "platform", "kind", "operation", "payload", "item"}:
        return False
    body, account = params["payload"], params["account_id"]
    return (params["platform"] in PLATFORMS and params["kind"] == "site" and params["operation"] == "search"
            and isinstance(account, str) and 0 < len(account) <= 128 and account.strip() == account
            and isinstance(body, dict) and set(body) == {"key"} and _key(body["key"])
            and params["item"] == {"external_id": body["key"]})


def allowed(access):
    return (after_sales.allowed(access, after_sales.PROBLEMS)
            and access.for_channel(CONSOLE).allows(business_permission(OPERATION)))


def _page(data, platform, account):
    if not (isinstance(data, dict) and data.get("ok") is True and not data.get("error")
            and data.get("platform") == platform and data.get("account_id") == account
            and data.get("action") == "lookup" and isinstance(data.get("sites"), list) and len(data["sites"]) <= 20):
        raise ValueError
    items = data["sites"]
    count = data.get("source_total")
    if (count is not None and (type(count) is not int or count < 0 or len(items) != min(count, 20))
            or data.get("complete") is not (count == len(items))):
        raise ValueError
    result = {}
    for row in items:
        code, name = row["SITE_CODE"], row["SITE_NAME"]
        if (not isinstance(code, str) or not re.fullmatch("[a-zA-Z0-9_-]{1,32}", code)
                or not isinstance(name, str) or not re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9（）()· -]{1,64}", name)
                or not name.strip() or name != name.strip() or re.search("[0-9]{7}", name) or code in result):
            raise ValueError
        result[code] = name
    return result, data["complete"]


async def execute(args, station, live):
    keyword, platform = args.get("keyword"), args.get("platform")
    if not _SCHEMA.is_valid(args) or not _key(keyword):
        raise ToolProblem("请输入网点名称或编号，不能使用地址、电话或指令。")
    try:
        accounts = await call_blocking(after_sales._accounts, station.connection_factory, platform, timeout_sec=8)
        seen, complete, conflicts = {}, True, set()
        for account in accounts:
            access = await live.refresh_access()
            if not allowed(access):
                raise ToolProblem("当前人员无权读取网点。")
            params = {"platform": platform, "account_id": account, "kind": "site", "operation": "search",
                      "item": {"external_id": keyword}, "payload": {"key": keyword}}
            if not permitted(params):
                raise ValueError
            result = await live.case_business.invoke(OPERATION, params, principal=live.principal,
                                                     request_id=str(uuid4()), timeout_sec=60)
            if result.get("ok") is not True or result.get("error"):
                raise queries.query_failure(result.get("error_code"))
            rows, full = _page(result["data"], platform, account)
            complete = complete and full
            for code, name in rows.items():
                if code in seen and name not in seen[code]:
                    conflicts.add(code)
                seen.setdefault(code, set()).add(name)
        if not accounts or not allowed(await live.refresh_access()):
            raise ValueError
        sites = [{"code": code, "name": name, "exact": keyword in (code, name), "conflict": code in conflicts}
                 for code, names in sorted(seen.items()) for name in sorted(names)]
        exact = sum(s["exact"] for s in sites)
        status = ("ambiguous" if conflicts or exact > 1 else "incomplete" if not complete else
                  "read" if sites else "no_data")
        return {"status": status, "executed": False, "platform": platform, "complete": complete,
                "returned": len(sites), "sites": sites, "exact_matches": exact,
                "selected": None, "notice": "网点候选仅供查找，不证明地址覆盖范围、可派送或适用价格。"}
    except ToolProblem:
        raise
    except Exception:
        raise ToolProblem("原站网点响应或账号范围无法核实，未合并不完整数据。") from None
