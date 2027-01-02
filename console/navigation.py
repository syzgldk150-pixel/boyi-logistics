"""Single source of truth for Console navigation and mobile preference validation."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


MOBILE_BOTTOM_NAV_SLOTS = 3
DEFAULT_MOBILE_BOTTOM_NAV = ("/tracking", "/receipts", "/automations")
_MENU_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
_ICON_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_ROUTE_PATTERN = re.compile(
    r"^/(?:[a-z0-9]+(?:-[a-z0-9]+)*(?:/[a-z0-9]+(?:-[a-z0-9]+)*)*)?$"
)
_MENU_SECTIONS = frozenset({"primary", "system"})
# Desktop sidebar groups: id -> (label, icon). Members stay in registration order.
NAVIGATION_GROUPS: dict[str, tuple[str, str]] = {
    "waybill": ("运单业务", "truck"),
    "finance": ("财务模块", "dollar-sign"),
}


@dataclass(frozen=True, slots=True)
class ConsoleMenuRegistration:
    """One static Console menu contribution, independent of access and state."""

    menu_id: str
    route: str
    label: str
    mobile_label: str
    icon: str
    section: str
    show_in_navigation: bool = True
    group: str = ""

    def __post_init__(self) -> None:
        if not _MENU_ID_PATTERN.fullmatch(self.menu_id):
            raise ValueError("menu_id must be a lowercase snake_case identifier")
        if not _ROUTE_PATTERN.fullmatch(self.route):
            raise ValueError("menu route must be one canonical absolute Console path")
        for name, value in (("label", self.label), ("mobile_label", self.mobile_label)):
            if not value or value != value.strip():
                raise ValueError(f"{name} must be non-empty and already normalized")
        if not _ICON_PATTERN.fullmatch(self.icon):
            raise ValueError("menu icon must be a lowercase kebab-case name")
        if self.section not in _MENU_SECTIONS:
            raise ValueError("menu section must be primary or system")
        if not isinstance(self.show_in_navigation, bool):
            raise TypeError("show_in_navigation must be a boolean")
        if self.group and self.group not in NAVIGATION_GROUPS:
            raise ValueError("menu group must be a registered navigation group")

    def to_navigation_item(self) -> dict[str, str]:
        return {
            "route": self.route,
            "label": self.label,
            "mobile_label": self.mobile_label,
            "icon": self.icon,
            "section": self.section,
            "group": self.group,
        }


def register_console_menus(
    registrations: Sequence[ConsoleMenuRegistration],
) -> tuple[ConsoleMenuRegistration, ...]:
    """Validate and freeze the static registration order."""

    frozen = tuple(registrations)
    if not frozen:
        raise ValueError("at least one Console menu registration is required")
    if any(not isinstance(item, ConsoleMenuRegistration) for item in frozen):
        raise TypeError("Console menus must use ConsoleMenuRegistration")
    menu_ids = [item.menu_id for item in frozen]
    routes = [item.route for item in frozen]
    if len(set(menu_ids)) != len(menu_ids):
        raise ValueError("Console menu IDs must be unique")
    if len(set(routes)) != len(routes):
        raise ValueError("Console menu routes must be unique")
    if any(
        item.section == "primary"
        for item in frozen[next((index for index, item in enumerate(frozen) if item.section == "system"), len(frozen)) :]
    ):
        raise ValueError("primary Console menus must precede system menus")
    return frozen


CONSOLE_MENU_REGISTRATIONS = register_console_menus(
    (
        ConsoleMenuRegistration("overview", "/", "概览", "首页", "grid", "primary"),
        ConsoleMenuRegistration("waybill_entry", "/ocr", "运单录入", "录单", "file-text", "primary", group="waybill"),
        ConsoleMenuRegistration("waybill_query", "/waybills", "寄件运单查询", "运单", "list", "primary", group="waybill"),
        ConsoleMenuRegistration("line_waybills", "/line-waybills", "专线运单管理", "专线运单", "layers", "primary", group="waybill"),
        ConsoleMenuRegistration("electronic_labels", "/electronic-labels", "电子标签打印", "电子标签", "printer", "primary", group="waybill"),
        ConsoleMenuRegistration("tracking", "/tracking", "物流跟踪", "跟踪", "search", "primary", group="waybill"),
        ConsoleMenuRegistration("receipts", "/receipts", "回单管理", "回单", "image", "primary", group="waybill"),
        ConsoleMenuRegistration("driver_delivery", "/dispatch/drivers", "司机派送", "派送", "truck", "primary", group="waybill"),
        ConsoleMenuRegistration("ai_service", "/modules/ai-service", "AI 客服", "AI 客服", "phone-call", "primary", group="waybill"),
        ConsoleMenuRegistration("customer_service", "/modules/customer-service", "问题件处理", "问题件", "headphones", "primary", group="waybill"),
        ConsoleMenuRegistration("complaints", "/modules/customer-service/complaints", "投诉/仲裁", "投诉", "alert-octagon", "primary", group="waybill"),
        ConsoleMenuRegistration("finance_books", "/modules/finance/books", "账套管理", "账套管理", "layers", "primary", group="finance"),
        ConsoleMenuRegistration("finance", "/modules/finance", "财务账簿", "财务", "dollar-sign", "primary", group="finance"),
        ConsoleMenuRegistration("finance_orders", "/modules/finance/orders", "开单确认", "开单确认", "check-square", "primary", group="finance"),
        ConsoleMenuRegistration("finance_cashier", "/modules/finance/cashier", "出纳日记账", "出纳日记账", "book-open", "primary", group="finance"),
        ConsoleMenuRegistration("finance_funds", "/modules/finance/funds", "资金对账", "资金对账", "repeat", "primary", group="finance"),
        ConsoleMenuRegistration("finance_payroll", "/modules/finance/payroll", "工资管理", "工资管理", "users", "primary", group="finance"),
        ConsoleMenuRegistration("finance_assets", "/modules/finance/assets", "固定资产", "固定资产", "briefcase", "primary", group="finance"),
        ConsoleMenuRegistration("finance_ronghui_bills", "/modules/finance/ronghui-bills", "融辉对账单", "融辉账单", "file-text", "primary", group="finance"),
        ConsoleMenuRegistration("finance_yunda_bills", "/modules/finance/yunda-bills", "韵达对账单", "韵达账单", "file-text", "primary", group="finance"),
        ConsoleMenuRegistration("finance_xinxiang", "/modules/finance/xinxiang", "新湘对账", "新湘对账", "file-text", "primary", group="finance"),
        ConsoleMenuRegistration("finance_best_bills", "/modules/finance/best-bills", "百世对账单", "百世对账单", "file-text", "primary", group="finance"),
        ConsoleMenuRegistration("finance_delivery_bills", "/modules/finance/delivery-bills", "派件账单", "派件账单", "truck", "primary", group="finance"),
        ConsoleMenuRegistration("dispatch", "/dispatch", "货拉拉调度", "调度", "map-pin", "primary"),
        ConsoleMenuRegistration("line_haul", "/line-haul-contacts", "专线分流", "专线", "map", "primary"),
        ConsoleMenuRegistration("automations", "/automations", "自动化", "自动化", "sliders", "primary"),
        ConsoleMenuRegistration("warehouse_monitor", "/warehouse-monitor", "监控查询", "监控", "video", "primary"),
        ConsoleMenuRegistration("harness", "/harness", "AI 助手", "助手", "message-square", "primary"),
        ConsoleMenuRegistration("handbook", "/handbook", "业务手册", "手册", "book-open", "primary"),
        ConsoleMenuRegistration("automation_accounts", "/automation-accounts", "业务账号", "账号", "users", "primary"),
        ConsoleMenuRegistration("llm_settings", "/settings/llm", "智能模型", "模型", "cpu", "system"),
        ConsoleMenuRegistration("system_settings", "/settings/accounts", "系统管理", "设置", "settings", "system"),
    )
)

# The static registration is the seventeen fixed module identities. The visible
# projection omits registrations marked as internal-only.
CONSOLE_NAVIGATION: tuple[dict[str, str], ...] = tuple(
    registration.to_navigation_item()
    for registration in CONSOLE_MENU_REGISTRATIONS
    if registration.show_in_navigation
)

NAVIGATION_BY_ROUTE = {
    registration.route: registration.to_navigation_item()
    for registration in CONSOLE_MENU_REGISTRATIONS
}
MOBILE_NAVIGATION_CANDIDATES = tuple(
    registration.to_navigation_item()
    for registration in CONSOLE_MENU_REGISTRATIONS
    if registration.route != "/" and registration.show_in_navigation
)
MOBILE_NAVIGATION_ROUTES = frozenset(item["route"] for item in MOBILE_NAVIGATION_CANDIDATES)


class MobileNavigationValidationError(ValueError):
    """Raised when a stored or submitted bottom navigation is invalid."""


def validate_mobile_bottom_nav(routes: object) -> tuple[str, ...]:
    if not isinstance(routes, Sequence) or isinstance(routes, (str, bytes, bytearray)):
        raise MobileNavigationValidationError("routes 必须是包含三个模块路径的列表。")
    normalized = tuple(str(route or "").strip() for route in routes)
    if len(normalized) != MOBILE_BOTTOM_NAV_SLOTS:
        raise MobileNavigationValidationError("移动底栏必须恰好包含三个模块。")
    if len(set(normalized)) != MOBILE_BOTTOM_NAV_SLOTS:
        raise MobileNavigationValidationError("移动底栏中的模块不能重复。")
    unknown = [route for route in normalized if route not in MOBILE_NAVIGATION_ROUTES]
    if unknown:
        raise MobileNavigationValidationError("移动底栏包含不支持的模块。")
    return normalized


def parse_ui_preferences(raw: object) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return dict(value) if isinstance(value, Mapping) else {}


def mobile_bottom_nav_for_user(user: Mapping[str, Any] | None) -> tuple[str, ...]:
    preferences = parse_ui_preferences((user or {}).get("ui_preferences_json", "{}"))
    try:
        return validate_mobile_bottom_nav(preferences.get("mobile_bottom_nav"))
    except MobileNavigationValidationError:
        return DEFAULT_MOBILE_BOTTOM_NAV


def serialize_mobile_bottom_nav(existing_preferences: object, routes: object) -> str:
    preferences = parse_ui_preferences(existing_preferences)
    preferences["mobile_bottom_nav"] = list(validate_mobile_bottom_nav(routes))
    return json.dumps(preferences, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


# 自动化「快捷执行」条: each admin pins up to eight automation instances, in order.
AUTOMATION_QUICK_PLUGINS_KEY = "automation_quick_plugins"
AUTOMATION_QUICK_PLUGINS_LIMIT = 8
_AUTOMATION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")


class AutomationQuickPluginsValidationError(ValueError):
    pass


def validate_automation_quick_plugins(value: object) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise AutomationQuickPluginsValidationError("快捷插件必须是列表。")
    ids = tuple(str(item).strip() if isinstance(item, str) else "" for item in value)
    if len(ids) > AUTOMATION_QUICK_PLUGINS_LIMIT:
        raise AutomationQuickPluginsValidationError(f"快捷插件最多 {AUTOMATION_QUICK_PLUGINS_LIMIT} 个。")
    if any(not _AUTOMATION_ID.fullmatch(item) for item in ids):
        raise AutomationQuickPluginsValidationError("快捷插件标识无效。")
    if len(set(ids)) != len(ids):
        raise AutomationQuickPluginsValidationError("每个插件只能固定一次。")
    return ids


def automation_quick_plugins_for_user(user: Mapping[str, Any] | None) -> tuple[str, ...]:
    preferences = parse_ui_preferences((user or {}).get("ui_preferences_json", "{}"))
    try:
        return validate_automation_quick_plugins(preferences.get(AUTOMATION_QUICK_PLUGINS_KEY, []))
    except AutomationQuickPluginsValidationError:
        return ()


def serialize_automation_quick_plugins(existing_preferences: object, ids: object) -> str:
    preferences = parse_ui_preferences(existing_preferences)
    preferences[AUTOMATION_QUICK_PLUGINS_KEY] = list(validate_automation_quick_plugins(ids))
    return json.dumps(preferences, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


if validate_mobile_bottom_nav(DEFAULT_MOBILE_BOTTOM_NAV) != DEFAULT_MOBILE_BOTTOM_NAV:
    raise RuntimeError("default mobile navigation must be a valid registered menu selection")
