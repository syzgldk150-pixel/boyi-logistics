"""三平台预付款对账单：取数账号与查询边界（Agent 与 Console 共用的常量）。

账单按平台原样即时读取，不入库。融辉固定三个网点账号，每个账号一份独立账单；
韵达用一级网点账号，分部（二级网点）的预付款在同一账号下查询。
"""

from __future__ import annotations

import re

# (业务账号 account_id, 页面显示名)。account_id 是 Agent 业务账号注册表里的标识。
PLATFORM_BILL_ACCOUNTS: dict[str, tuple[tuple[str, str], ...]] = {
    "ronghui": (
        ("price_default", "邵阳大祥站"),
        ("ronghui_daxiang_s", "邵阳大祥S站"),
        ("ronghui_self_pickup_problem", "邵阳自提部"),
    ),
    "yunda": (("yunda_default", "韵达一级网点"),),
    "best": (("best_default", "百世快运网点"),),
}

# 平台自身限制：融辉统计查询最长 32 天，韵达最长 31 天；统一按 31 天（含首尾）。
MAX_SPAN_DAYS = 31
# A full check reads the requested account one page at a time. Ordinary chat keeps its shorter timeout.
BILL_CHECK_BUDGET = 150
_CHECK = re.compile(r"^\s*(?:(?:请|帮我|麻烦|我想|给我)\s*)*(?:逐笔|逐页)?\s*(?:核对一下|核对|核验|对一下)\s*")


def bill_check_query(message: str) -> str | None:
    """Recognize only an explicit, leading reconciliation request. Preserve quoted branch names."""
    if "预付款" in message and (match := _CHECK.match(message)):
        return message[match.end():]
    return None


PAGE_SIZES = (20, 50, 100, 200)
DEFAULT_PAGE_SIZE = 200

BEST_ACTIONS = ("summary", "detail", "balance")
RONGHUI_ACTIONS = ("balance", "summary", "summary_detail", "detail")
YUNDA_ACTIONS = ("summary", "daily", "detail", "branches")
# Internal signed reader only. Console resolves the codes from the booked statement.
YUNDA_WAYBILL_BATCH = 50
YUNDA_WAYBILL_ACTION = "waybill_detail"
RONGHUI_DATE_TYPES = ("BALANCE_DATE", "FINANCE_DATE")

# 韵达报表下钻/筛选可传的条件字段（来自平台模板的查询条件与跳转参数）。
YUNDA_FILTER_KEYS = frozenset({
    "tradeType", "departmentId", "centerCode", "siteCode", "account", "superGroupCode", "project_id",
    "project_er", "superBranchType", "branchType", "sub_data_display", "origin", "super_branch", "branch",
    "branch_sub_type", "branch_type_seach", "data_source", "appkey", "remark_info", "workType", "time_selsect",
})


def valid_yunda_number(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value) is not None


def bill_account_ids(platform: str) -> tuple[str, ...]:
    return tuple(account_id for account_id, _ in PLATFORM_BILL_ACCOUNTS.get(platform, ()))
