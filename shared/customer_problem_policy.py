"""Shared, deterministic legacy customer-problem queue policy.

The shadow projection must compare against the Console queue definition that
is actually in production.  Keeping the field aliases and site filter here
prevents the Agent collector and Console renderer from drifting.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


OPEN_WINDOW_DAYS = 30
"""等待回复的问题件按登记/发布日期往回看这么多天。"""
OPEN_PROBLEM_MAX_ROWS = 3000

CUSTOMER_SERVICE_RESOURCE_KEY = "customer_service.problem_settings"
CUSTOMER_SERVICE_ALLOWED_ACCOUNT_SYSTEMS = frozenset({"ronghui", "yunda"})
CUSTOMER_SERVICE_DEFAULT_SETTINGS = {
    "ronghui_account_ids": [],
    "yunda_account_ids": [],
    "poll_interval_sec": 60,
}
CUSTOMER_SERVICE_SITE_FILTER_LOGIN = "739010002"
CUSTOMER_SERVICE_SITE_FILTER_SITE = "\u90b5\u9633\u64cd\u4f5c\u573a"
CUSTOMER_SERVICE_PUBLISH_SITE_KEYS = (
    "REGISTER_SITE",
    "register_site",
    "REGISTER_SITE_NAME",
    "register_site_name",
    "site_id",
    "site_name",
    "publish_site",
    "publisher_site",
)
CUSTOMER_SERVICE_NOTIFIED_SITE_KEYS = (
    "SEND_SITE",
    "send_site",
    "SEND_SITE_NAME",
    "send_site_name",
    "recv_site_id",
    "notice_site",
    "notify_site",
    "notified_site",
    "rec_comp",
    "inform_site_name",
)


def customer_problem_clean_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        return "、".join(
            text
            for text in (customer_problem_clean_text(item) for item in value)
            if text
        )
    if isinstance(value, Mapping):
        return ""
    return str(value).strip()


def customer_problem_field(row: Mapping[str, Any], keys: tuple[str, ...]) -> str:
    sources: list[Mapping[str, Any]] = [row]
    raw = row.get("raw")
    if isinstance(raw, Mapping):
        sources.append(raw)
    for source in sources:
        for key in keys:
            value = customer_problem_clean_text(source.get(key))
            if value:
                return value
    return ""


def legacy_customer_problem_included(
    row: Mapping[str, Any],
    *,
    account_login: str,
) -> bool:
    """Apply the exact historical Console site filter to one source row."""

    if customer_problem_clean_text(account_login) != CUSTOMER_SERVICE_SITE_FILTER_LOGIN:
        return True
    publish_site = customer_problem_field(row, CUSTOMER_SERVICE_PUBLISH_SITE_KEYS)
    notified_site = customer_problem_field(row, CUSTOMER_SERVICE_NOTIFIED_SITE_KEYS)
    return (
        publish_site == CUSTOMER_SERVICE_SITE_FILTER_SITE
        and notified_site == CUSTOMER_SERVICE_SITE_FILTER_SITE
    )


# 操作场账号的问题件口径（用户 2026-12-02：客户服务和消息中心是同一套问题件，操作场账号下属网点的问题件不计入）。
# 融辉实时查询（agent/agent/tms_runtime/scripts/customer_service_problem.py 的 _ronghui_query）按这一条过滤，
# 客服页、消息中心和机器人读到的都是过滤后的结果；消息中心的其他类别也用同一网点名。
OPERATION_CENTER_SITE = CUSTOMER_SERVICE_SITE_FILTER_SITE
OPERATION_CENTER_PROBLEM_SITE_KEYS = ("REGISTER_SITE", "SEND_SITE")


def ronghui_problem_role_matches(raw: Mapping[str, Any], field: str, *, site: str, code: str) -> bool:
    """A center and its subordinate sites may share a list. Verify the site on the requested side."""
    return bool(field in OPERATION_CENTER_PROBLEM_SITE_KEYS and site and code
                and raw.get(field) == site and str(raw.get(field + "_CODE")) == code)


def operation_center_problem_included(raw: Mapping[str, Any], *, login_site: str) -> bool:
    """登录网点是操作场时，只保留发布网点或通知网点为操作场的问题件；其他账号原样保留。"""
    if customer_problem_clean_text(login_site) != OPERATION_CENTER_SITE:
        return True
    return any(customer_problem_clean_text(raw.get(key)) == OPERATION_CENTER_SITE
               for key in OPERATION_CENTER_PROBLEM_SITE_KEYS)


def overview_problem_included(row: Mapping[str, Any], *, platform: str) -> bool:
    """消息中心按发布网点筛选，不改变客服页和自动回复使用的记录。"""
    if platform != "ronghui":
        return True
    publisher = customer_problem_field(row, ("registered_site", "REGISTER_SITE"))
    if not publisher:
        raise ValueError("融辉问题件缺少发布网点，无法确认消息范围。")
    return publisher != OPERATION_CENTER_SITE
