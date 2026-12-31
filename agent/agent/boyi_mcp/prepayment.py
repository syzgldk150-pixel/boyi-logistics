"""Read and reconcile prepayment tables through the signed business adapters."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
import re
from uuid import uuid4
from zoneinfo import ZoneInfo

from jsonschema import Draft202012Validator

from agent.boyi_mcp import ToolProblem
from shared.finance.prepayment_detail import amount as _number, entry_key, movement
from shared.finance.platform_bills import (
    BEST_ACTIONS, MAX_SPAN_DAYS, PLATFORM_BILL_ACCOUNTS, RONGHUI_ACTIONS, YUNDA_ACTIONS,
    YUNDA_FILTER_KEYS, bill_account_ids,
)
from shared.identity_permissions import AGENT, CONSOLE, chat_scope
from shared.redaction import redact_text

NAME = "query_prepayment_bills"
OPERATION = "platform-prepay-bills"
LABELS = {"ronghui": "融辉", "yunda": "韵达", "best": "百世"}
_DATE = {"type": "string", "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", "maxLength": 10}
_SCHEMA = {
    "type": "object", "additionalProperties": False, "properties": {
        "platform": {"type": "string", "enum": list(LABELS)},
        "account_id": {"type": "string", "enum": [key for p in LABELS for key in bill_account_ids(p)],
                       "description": "、".join(f"{label}={key}" for p in LABELS for key, label in PLATFORM_BILL_ACCOUNTS[p])},
        "action": {"type": "string", "enum": ["summary", "detail", "balance", "daily"], "default": "summary"},
        "date_from": _DATE, "date_to": _DATE,
        "date_type": {"type": "string", "enum": ["BALANCE_DATE", "FINANCE_DATE"],
                      "description": "仅融辉。默认结算日期，明确指定账单日期才用 FINANCE_DATE。"},
        "head_only": {"type": "boolean", "const": True, "description": "仅在查韵达一级网点汇总时传 true，不查分部。"},
        "branch": {"type": "string", "minLength": 1, "maxLength": 64, "description": "韵达分部名称或编码，精确匹配。"},
        "page": {"type": "integer", "minimum": 1, "maximum": 10000},
    },
}
TOOL = {"name": NAME, "inputSchema": _SCHEMA, "description": (
    "实时读取预付款账单。默认北京时间今天，日期成对提供，最多31天。全平台授权时可省略平台，"
    "按账号分别返回汇总和明细入口，韵达一级和分部不能相加。detail 要指定平台和账号，"
    "每页20条。balance 查当前余额（韵达查二级网点），daily 仅韵达按日和费用项目列出。"
    "汇总页和逐笔流水可能在不同时间更新，未经逐笔核对不得视为已对账。只读，不能记账、充值、支付。")}
_VALID = Draft202012Validator(_SCHEMA)
_ACTIONS = {"ronghui": RONGHUI_ACTIONS, "yunda": YUNDA_ACTIONS, "best": BEST_ACTIONS}
_CLOCK = ZoneInfo("Asia/Shanghai")
_ALLOWED_FIELDS = {
    "ronghui": set(("CENTER_NAME SITE_NAME BALANCE_TYPE BALANCE_CUR_MONEY BALANCE_ORDER BILL_CODE "
                     "BALANCE_DATE FINANCE_DATE BALANCE_PRE_CONFIRM_MONEY BALANCE_CUR_MONEY_TEXT "
                     "BALANCE_BACK_CONFIRM_MONEY SOURCE_TYPE PIECE_NUMBER SETTLEMENT_WEIGHT "
                     "RANGE_COMPANY TOTAL_BALANCE CUR_MONEY CONFIRM_MONEY WATCH_MONEY CLOSE_MONEY "
                     "EARNEST_MONEY BL_OPEN BL_LOCK START_DATE").split()),
    "yunda": set(("trade_time_zones trade_time trade_date super_branch_name branch_name branch_code "
                   "income expend balance_inc_exp parent_project_name project_name_sub project_name "
                   "sub_project_name department_name account_type_name super_group_name old_amount new_amount "
                   "serial_no data_source_name appkey_name uses_amount freezing_amount close_amount amount "
                   "branch_status send_status account_status open_time account_type").split()),
    "best": set(("tradeName franchiseeCode franchisee priceType balanceType balanceBefore money balanceAfter "
                  "code bSource serialNumber settle createdTime calTime licensees siteStatus receiveMoney deposit "
                  "orangeBoxDeposit alertMoney1 alertMoney2 masterOrderQuantity subOrderQuantity accountType "
                  "payLimit paymentCycle count income expend net").split()),
}


def restrict_schema(schema, platforms):
    accounts = [item for p in LABELS if p in platforms for item in PLATFORM_BILL_ACCOUNTS[p]]
    schema["properties"]["account_id"] = {
        "type": "string", "enum": [key for key, _ in accounts],
        "description": "、".join(f"{name}={key}" for key, name in accounts),
    }
    if not set(LABELS) <= platforms:
        schema["required"] = ["platform"]


def allowed(access):
    if not access or not access.active or not access.person_id:
        return False
    with chat_scope("private"):
        agent = access.for_channel(AGENT)
        return (agent.allows("business.query") and agent.allows("finance.read")
                and access.for_channel(CONSOLE).allows("finance:view"))


def permitted(params):
    """No arbitrary report, date interpretation, raw user ID or external account selector."""
    if not isinstance(params, dict):
        return False
    platform, action = params.get("platform"), params.get("action")
    if (platform not in _ACTIONS or action not in _ACTIONS[platform] or action == "summary_detail"
            or params.get("account_id") not in bill_account_ids(platform)):
        return False
    permitted_keys = {"platform", "account_id", "action", "page", "page_size", "start", "end"}
    if platform == "ronghui":
        permitted_keys.add("date_type")
    if platform == "yunda" and "filters" in params:
        permitted_keys.add("filters")
        f = params["filters"]
        if not (isinstance(f, dict) and f.keys() <= YUNDA_FILTER_KEYS and f.get("workType") == "branch"
                and set(f) <= {"account", "workType", "time_selsect", "sub_data_display"} and f.get("account")):
            return False
    return params.keys() <= permitted_keys


def _check(ok):
    if not ok:
        raise ValueError("unverified bill response")


def _row_totals(platform, rows):
    if not rows:
        return None
    income = expense = net = Decimal(0)
    for row in rows:
        if platform == "ronghui":
            delta = _number(row["BALANCE_CUR_MONEY"])
            income += max(delta, 0)
            expense += max(-delta, 0)
        else:
            inc, exp = row["income"], row["expend"]
            delta = _number(row["balance_inc_exp" if platform == "yunda" else "net"])
            if inc == exp == "":
                # Yunda leaves both sides of a fully offset project blank. Preserve the original
                # cells and use only its explicit net. Individual transactions still require a side.
                _check(platform == "yunda" and delta == 0 and isinstance(row.get("parent_project_name"), str)
                       and row["parent_project_name"].strip() and type(row.get("branch_code")) in (str, int)
                       and str(row["branch_code"]).strip())
                net += delta
                continue
            plus = _number(inc) if inc != "" else Decimal(0)
            minus = _number(exp) if exp != "" else Decimal(0)
            _check(plus >= 0 and minus >= 0)
            _check(plus - minus == delta)
            income += plus
            expense += minus
        net += delta
    _check(net == income - expense)
    return income, expense, net


def _format_totals(values):
    return dict(zip(("income", "expense", "net"), (format(v, "f") for v in values))) if values else None


def _totals(platform, rows, footer):
    values = _row_totals(platform, rows)
    if values is None:
        return None
    income, expense, net = values
    if platform == "yunda":
        _check(isinstance(footer, list) and len(footer) == 6)
        _check(all(str(footer[i]).startswith(title) for i, title in ((0, "收入"), (2, "支出"), (4, "收支差"))))
        _check([_number(v) for v in footer[1::2]] == [income, expense, net])
    if platform == "ronghui" and isinstance(footer, dict) and "BALANCE_CUR_MONEY" in footer:
        _check(_number(footer["BALANCE_CUR_MONEY"]) == net)
    return _format_totals(values)


def _visible(value):
    if value is None or type(value) is int:
        return value
    _check(isinstance(value, str) and len(value) <= 500 and not re.search(r"(?i)https?://|<script|javascript:", value))
    return redact_text(value)


def _project(platform, result, rows):
    cols = [{"field": c["field"], "title": _visible(c["title"])} for c in result["columns"]
            if c["field"] in _ALLOWED_FIELDS[platform]]
    names = [c["field"] for c in cols]
    _check(names and len(set(names)) == len(names))
    values = [{name: _visible(row.get(name)) for name in names} for row in rows]
    return cols, values


def _scope(args, today):
    if not _VALID.is_valid(args):
        raise ToolProblem("请按已授权平台、账号、日期和查询类型填写账单参数。")
    platform, action = args.get("platform"), args.get("action", "summary")
    account = args.get("account_id")
    if account and (not platform or account not in bill_account_ids(platform)):
        raise ToolProblem("请选择与平台匹配的账单账号。")
    if action in {"daily", "detail"} and not account:
        raise ToolProblem("查看明细或按天查询时，请先选择账单平台和账号。")
    if (action == "daily" or "branch" in args) and platform != "yunda":
        raise ToolProblem("按天和分部筛选仅适用于韵达。")
    if "head_only" in args and (platform != "yunda" or action != "summary" or "branch" in args or not account):
        raise ToolProblem("仅查询韵达一级网点汇总时可指定 head_only，请提供韵达账号并移除分部。")
    if "date_type" in args and platform != "ronghui":
        raise ToolProblem("仅融辉支持指定结算日期或账单日期。")
    if action == "balance" and args.keys() & {"date_from", "date_to", "date_type", "branch"}:
        raise ToolProblem("余额是原站当前值，请移除日期或改用账单查询。")
    if ("date_from" in args) != ("date_to" in args) or ("page" in args and action not in {"daily", "detail"}):
        raise ToolProblem("日期必须成对提供，页码仅适用于明细或按天查询。")
    try:
        start, end = (date.fromisoformat(args[key]) if key in args else today for key in ("date_from", "date_to"))
        if not 0 <= (end - start).days < MAX_SPAN_DAYS:
            raise ValueError
    except ValueError:
        raise ToolProblem("请核对日期，单次最多查31天。") from None
    targets = [(p, key, label) for p in LABELS if not platform or platform == p
               for key, label in PLATFORM_BILL_ACCOUNTS[p] if not account or account == key]
    return targets, action, start.isoformat(), end.isoformat()


async def _page(params, read):
    _check(permitted(params))
    envelope = await read(params)
    if not isinstance(envelope, dict) or envelope.get("ok") is not True or envelope.get("error"):
        code = envelope.get("error_code") if isinstance(envelope, dict) else ""
        raise _Failure(code)
    data = envelope["data"]
    _check(all(data[k] == params[k] for k in ("account_id", "platform", "action")))
    total, rows, page, size = (data[k] for k in ("total", "rows", "page", "page_size"))
    _check(type(total) is int and total >= 0 and type(page) is int and type(size) is int and size > 0)
    _check(page == params.get("page", 1) and ("page_size" not in params or params["page_size"] == size))
    _check(isinstance(rows, list) and all(isinstance(r, dict) for r in rows))
    _check((page == 1 or total > (page - 1) * size) and len(rows) == min(size, total - (page - 1) * size))
    _check(datetime.strptime(data["fetched_at"], "%Y-%m-%d %H:%M:%S"))
    return data


async def _all(params, read):
    data = await _page(params, read)
    rows = list(data["rows"])
    if len(rows) < data["total"]:
        _check(params["platform"] == "yunda" and data["total"] <= 4000)
        seen = {repr(rows)}
        while len(rows) < data["total"]:
            extra = await _page({**params, "page": 1 + len(rows) // data["page_size"]}, read)
            _check(all(extra[k] == data[k] for k in ("total", "page_size", "columns", "footer")))
            fingerprint = repr(extra["rows"])
            _check(fingerprint not in seen and extra["rows"])
            seen.add(fingerprint)
            rows.extend(extra["rows"])
    _check(len(rows) == data["total"])
    return data, rows


def _branch_filters(table, row):
    drills = [c["drill"] for c in table["columns"] if c["field"] == "account" and "drill" in c]
    _check(len(drills) == 1 and drills[0]["tab"] == "ac_trade_sum_query")
    keys = set(drills[0]["keys"]) - {"start_time", "end_time", "workType", "initSearch"}
    _check("account" in keys and keys <= {"time_selsect", "sub_data_display", "account"})
    _check(row.get("account"))
    return {"workType": "branch", **{k: str(row[k]) for k in keys if row.get(k) not in (None, "")}}


class _Failure(ValueError):
    def __init__(self, code):
        self.code = code


def _reason(error):
    code = getattr(error, "code", "")
    if code in ("AUTH_REQUIRED", "AUTH_PENDING_CODE", "BLOCKED_LOGIN", "ACCOUNT_DISABLED", "ACCOUNT_NOT_FOUND"):
        return "业务账号未登录、正在登录或已停用，请核对登录状态。"
    if code in ("PLATFORM_UNREACHABLE", "AUTH_UNAVAILABLE", "BUSINESS_CALL_FAILED") or isinstance(error, TimeoutError):
        return "原站不可达或接口超时。"
    if code in ("PLATFORM_REJECTED", "PLATFORM_PAGE_CHANGED"):
        return "原站拒绝查询或页面已变化。"
    return "未能核实账号、记录条数或金额，请核对原站。"


_NOTICE = ("原站即时查询，金额单位为元。韵达汇总按费用项目抵扣后统计，收入和支出可能与逐笔明细不同。"
           "韵达分类净额为 0 时原站收支两栏可能留空，仍保留该分类。"
           "汇总和流水可能在不同时间更新，汇总未与明细逐笔核对。一级与分部单列，不跨账号相加。未记账。")


def _basis(platform, action, date_type):
    if action == "balance":
        return "当前余额"
    return {"ronghui": "结算日期" if date_type == "BALANCE_DATE" else "账单日期",
            "yunda": "交易时间", "best": "入账时间"}[platform]


def _detail_request(platform, account, start, end, date_type, unit):
    return {"platform": platform, "account_id": account, "action": "detail", "date_from": start, "date_to": end,
            **({"date_type": date_type} if platform == "ronghui" else {}),
            **({"branch": str(unit["branch_code"])} if "branch_code" in unit else {})}


def _status(accounts):
    failed = sum(r["status"] == "failed" for r in accounts)
    return ("failed" if failed == len(accounts) else "partial" if failed else
            "read" if any(r["status"] == "read" for r in accounts) else "no_data")


def _verify_rows(action, unit, columns, rows, start, end, date_type):
    # Re-check the visible row identity, not just the branch selected in the parent account table.
    if "branch_code" in unit:
        _check({"branch_code", "branch_name"} <= {col["field"] for col in columns})
        _check(all(row["branch_code"] is not None and str(row["branch_code"]) == unit["branch_code"]
                   and row["branch_name"] == unit["branch"] for row in rows))
    platform = unit["platform"]
    if action == "daily":
        _check(platform == "yunda" and {"trade_date", "income", "expend", "balance_inc_exp"}
               <= {col["field"] for col in columns})
        for row in rows:
            day = row["trade_date"]
            _check(date.fromisoformat(day).isoformat() == day and start <= day <= end)
        _row_totals(platform, rows)
    if action != "detail":
        return
    serials = set()
    for row in rows:
        movement(platform, row)
        if platform == "best":
            # Multiple charges can refer to one document. BEST validates its own internal row IDs.
            _check(start <= datetime.fromisoformat(row["calTime"]).date().isoformat() <= end)
        else:
            _, serial = entry_key(platform, row, start, end, date_type=date_type)
            _check(serial not in serials)
            serials.add(serial)


def _with_branches(args, action):
    return "branch" in args or (action == "summary" and not args.get("head_only"))


def _verify_unit(args, unit, expected, start, end, action, labels):
    p, key = unit["platform"], unit["account_id"]
    date_type = args.get("date_type", "BALANCE_DATE")
    _check((p, key) in labels and unit["account"] == labels[p, key]
           and unit["date_basis"] == _basis(p, action, date_type))
    fields = {"platform", "account_id", "account", "date_basis", "status"}
    if "branch" in unit:
        fields.add("branch")
        _check(p == "yunda" and _with_branches(args, action))
        _check(isinstance(unit["branch"], str) and unit["branch"] and _visible(unit["branch"]) == unit["branch"])
        if "branch_code" in unit:
            fields.add("branch_code")
            _check(isinstance(unit["branch_code"], str) and unit["branch_code"]
                   and _visible(unit["branch_code"]) == unit["branch_code"])
            if "branch" in args:
                _check(args["branch"] in {unit["branch"], unit["branch_code"]})
        else:
            _check(unit["status"] == "failed" and unit["branch"] == "分部范围")
    else:
        _check("branch" not in args)
    identity = (p, key, unit.get("branch_code", unit.get("branch")))
    _check(identity not in expected)
    expected.add(identity)
    if unit["status"] == "failed":
        reasons = {_reason(_Failure(code)) for code in ("AUTH_REQUIRED", "PLATFORM_UNREACHABLE", "PLATFORM_REJECTED", "")}
        _check(set(unit) == fields | {"reason"} and unit["reason"] in reasons)
        return
    fields.update(("columns", "rows", "total", "page", "has_more", "fetched_at"))
    total, page, rows = unit["total"], unit["page"], unit["rows"]
    _check(type(total) is int and total >= 0 and type(page) is int and page == args.get("page", 1))
    size = 20 if action in ("detail", "daily") else total
    _check(isinstance(rows, list) and (page == 1 or (page - 1) * size < total)
           and len(rows) == min(size, total - (page - 1) * size) and unit["has_more"] is (total > page * size)
           and unit["status"] == ("read" if rows else "no_data"))
    _check(isinstance(unit["fetched_at"], str) and len(unit["fetched_at"]) == 19)
    datetime.strptime(unit["fetched_at"], "%Y-%m-%d %H:%M:%S")
    _check(isinstance(unit["columns"], list) and _project(p, unit, rows) == (unit["columns"], rows))
    _verify_rows(action, unit, unit["columns"], rows, start, end, date_type)
    if action == "summary":
        fields.update(("detail", "totals"))
        _check(unit["detail"] == _detail_request(p, key, start, end, date_type, unit))
        _check(unit["totals"] == _format_totals(_row_totals(p, rows)))
        if p == "best":
            fields.add("transaction_count")
            _check(type(unit["transaction_count"]) is int and all(type(r["count"]) is int and r["count"] >= 0 for r in rows)
                   and unit["transaction_count"] == sum(r["count"] for r in rows))
    if p == "best" and action == "balance":
        fields.add("centers")
        centers = unit["centers"]
        _check(isinstance(centers, list) and centers and all(
            isinstance(c, dict) and set(c) == {"center", "count"} and type(c["count"]) is int and c["count"] >= 0
            and isinstance(c["center"], str) and c["center"] and _visible(c["center"]) == c["center"] for c in centers)
            and sum(c["count"] for c in centers) == total)
    _check(set(unit) == fields)


def validate_result(args, data, *, today=None):
    """Validate private MCP output again in the desktop process; never forward arbitrary source data."""
    try:
        targets, action, start, end = _scope(args, today or datetime.now(_CLOCK).date())
        fields = {"accounts", "action", "status", "complete", "notice", "branch_count"}
        if action != "balance":
            fields.update(("date_from", "date_to"))
            _check((data["date_from"], data["date_to"]) == (start, end))
        _check(set(data) == fields and data["action"] == action and data["notice"] == _NOTICE)
        units = data["accounts"]
        _check(isinstance(units, list) and units and all(isinstance(u, dict) for u in units))
        labels = {(p, key): label for p, key, label in targets}
        seen = set()
        for unit in units:
            _verify_unit(args, unit, seen, start, end, action, labels)
        with_branches = any(p == "yunda" for p, _, _ in targets) and _with_branches(args, action)
        bound = [u for u in units if "branch_code" in u]
        unavailable = [u for u in units if "branch" in u and "branch_code" not in u]
        if unavailable:
            _check(with_branches and not bound and data["branch_count"] is None)
        else:
            _check(type(data["branch_count"]) is int and data["branch_count"] == len(bound))
            _check(with_branches or not bound)
        if "branch" in args:
            _check(len(units) == 1 and (bound or unavailable))
        else:
            _check({(p, key) for p, key, code in seen if code is None} == set(labels))
        _check(data["status"] == _status(units)
               and data["complete"] is (data["status"] in ("read", "no_data")))
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError, ToolProblem):
        raise ValueError("预付款账单的范围、字段、金额或完整性未能核实。") from None
    return data


async def collect(args, read, *, today=None):
    """Read only fixed, individually authorised accounts. Failed scopes never contribute a number."""
    targets, action, start, end = _scope(args, today or datetime.now(_CLOCK).date())
    output = []
    branch_count = 0
    for platform, account, label in targets:
        identity = {"platform": platform, "account_id": account, "account": label}
        base = {"platform": platform, "account_id": account}
        date_type = args.get("date_type", "BALANCE_DATE")
        identity.update(date_basis=_basis(platform, action, date_type))
        units = [(identity, {})] if "branch" not in args else []
        if platform == "yunda" and _with_branches(args, action):
            try:
                table, branches = await _all({**base, "action": "branches", "page": 1, "page_size": 200}, read)
                keys = [str(b["account"]) for b in branches]
                _check(len(keys) == len(set(keys)))
                if "branch" in args:
                    branches = [b for b in branches if args["branch"] in (str(b["branch_name"]), str(b["branch_code"]))]
                    if len(branches) != 1:
                        raise ToolProblem("未唯一匹配韵达分部，请提供准确的分部名称或编码。")
                resolved = []
                for b in branches:
                    name = _visible(b["branch_name"])
                    code = _visible(b["branch_code"])
                    _check(name and code)
                    resolved.append(({**identity, "branch": name, "branch_code": code},
                                     {"filters": _branch_filters(table, b)}))
                _check(len({unit["branch_code"] for unit, _ in resolved}) == len(resolved))
                branch_count = len(resolved)
                units.extend(resolved)
            except ToolProblem:
                raise
            except Exception as exc:
                branch_count = None
                output.append({**identity, "branch": "分部范围", "status": "failed", "reason": _reason(exc)})
        for unit, extra in units:
            try:
                params = {**base, **extra, "action": "branches" if action == "balance" and platform == "yunda" else action}
                if action != "balance":
                    params.update(start=start, end=end)
                    if platform == "ronghui":
                        params.update(date_type=date_type)
                if action in ("daily", "detail"):
                    params.update(page=args.get("page", 1), page_size=20)
                    data = await _page(params, read)
                    rows = data["rows"]
                else:
                    if platform == "yunda":
                        params.update(page=1, page_size=200)
                    data, rows = await _all(params, read)
                columns, values = _project(platform, data, rows)
                _verify_rows(action, unit, columns, values, start, end, date_type)
                result = {**unit, "status": "read" if rows else "no_data", "fetched_at": data["fetched_at"],
                          "total": data["total"], "columns": columns, "rows": values, "page": data["page"],
                          "has_more": action in ("daily", "detail") and data["page"] * data["page_size"] < data["total"]}
                if action == "summary":
                    result["totals"] = _totals(platform, rows, data.get("footer"))
                    result["detail"] = _detail_request(platform, account, start, end, date_type, unit)
                    if platform == "best":
                        _check(type(data.get("transaction_count")) is int
                               and data["transaction_count"] == sum(r["count"] for r in rows))
                        result["transaction_count"] = data["transaction_count"]
                if platform == "best" and action == "balance":
                    result["centers"] = [{"center": _visible(c["center"]), "count": c["count"]} for c in data["centers"]]
                output.append(result)
            except ToolProblem:
                raise
            except Exception as exc:
                output.append({**unit, "status": "failed", "reason": _reason(exc)})
    status = _status(output)
    return {"status": status, "complete": status in ("read", "no_data"), "action": action, "accounts": output,
            **({"date_from": start, "date_to": end} if action != "balance" else {}),
            "branch_count": branch_count, "notice": _NOTICE}


async def execute(args, live):
    async def read(params):
        if not allowed(await live.refresh_access()):
            raise ToolProblem("查询授权已变化，已停止读取。")
        return await live.reports.invoke(OPERATION, params, principal=live.principal,
                                         request_id=str(uuid4()), timeout_sec=70)
    result = await collect(args, read)
    if not allowed(await live.refresh_access()):
        raise ToolProblem("查询授权已变化，不能返回账单。")
    return result
