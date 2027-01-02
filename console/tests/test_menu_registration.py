from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from console.navigation import (
    CONSOLE_MENU_REGISTRATIONS,
    CONSOLE_NAVIGATION,
    DEFAULT_MOBILE_BOTTOM_NAV,
    MOBILE_NAVIGATION_CANDIDATES,
    NAVIGATION_BY_ROUTE,
    ConsoleMenuRegistration,
    register_console_menus,
    validate_mobile_bottom_nav,
    NAVIGATION_GROUPS,
)
from shared.business_modules import BUSINESS_MODULE_CATALOG


def _menu(menu_id: str = "example", route: str = "/example", **changes: str):
    values = {
        "menu_id": menu_id,
        "route": route,
        "label": "示例",
        "mobile_label": "示例",
        "icon": "box",
        "section": "primary",
    }
    values.update(changes)
    return ConsoleMenuRegistration(**values)


def test_registered_menu_projection_preserves_existing_console_contract() -> None:
    assert tuple(item.menu_id for item in CONSOLE_MENU_REGISTRATIONS) == (
        "overview",
        "waybill_entry",
        "waybill_query",
        "line_waybills",
        "electronic_labels",
        "tracking",
        "receipts",
        "driver_delivery",
        "ai_service",
        "customer_service",
        "complaints",
        "finance_books",
        "finance",
        "finance_orders",
        "finance_cashier",
        "finance_funds",
        "finance_payroll",
        "finance_assets",
        "finance_ronghui_bills",
        "finance_yunda_bills",
        "finance_xinxiang",
        "finance_best_bills",
        "finance_delivery_bills",
        "dispatch",
        "line_haul",
        "automations",
        "warehouse_monitor",
        "harness",
        "handbook",
        "automation_accounts",
        "llm_settings",
        "system_settings",
    )
    assert CONSOLE_NAVIGATION == tuple(
        item.to_navigation_item()
        for item in CONSOLE_MENU_REGISTRATIONS
        if item.show_in_navigation
    )
    assert "/work-items" not in {item["route"] for item in CONSOLE_NAVIGATION}
    assert all(
        set(item) == {"route", "label", "mobile_label", "icon", "section", "group"}
        for item in CONSOLE_NAVIGATION
    )
    assert [item["route"] for item in CONSOLE_NAVIGATION if item["group"] == "waybill"] == [
        "/ocr",
        "/waybills",
        "/line-waybills",
        "/electronic-labels",
        "/tracking",
        "/receipts",
        "/dispatch/drivers",
        "/modules/ai-service",
        "/modules/customer-service",
        "/modules/customer-service/complaints",
    ]
    assert [item["route"] for item in CONSOLE_NAVIGATION if item["group"] == "finance"] == [
        "/modules/finance/books",
        "/modules/finance",
        "/modules/finance/orders",
        "/modules/finance/cashier",
        "/modules/finance/funds",
        "/modules/finance/payroll",
        "/modules/finance/assets",
        "/modules/finance/ronghui-bills",
        "/modules/finance/yunda-bills",
        "/modules/finance/xinxiang",
        "/modules/finance/best-bills",
        "/modules/finance/delivery-bills",
    ]
    assert all(not item["group"] or item["group"] in NAVIGATION_GROUPS for item in CONSOLE_NAVIGATION)


def test_system_status_menu_is_retired() -> None:
    assert len(BUSINESS_MODULE_CATALOG) == 17
    assert CONSOLE_MENU_REGISTRATIONS[-1].menu_id == "system_settings"
    assert "/settings/system-status" not in NAVIGATION_BY_ROUTE
    assert "/settings/modules" not in {item["route"] for item in MOBILE_NAVIGATION_CANDIDATES}
    with pytest.raises(ValueError):
        validate_mobile_bottom_nav(("/settings/system-status", "/tracking", "/automations"))


def test_menu_registration_is_immutable_and_freezes_input_order() -> None:
    primary = _menu()
    source = [primary]
    registered = register_console_menus(source)
    source.append(_menu("later", "/later"))

    assert registered == (primary,)
    with pytest.raises(FrozenInstanceError):
        primary.label = "changed"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"menu_id": "Not-valid"}, "menu_id"),
        ({"route": "relative"}, "canonical absolute"),
        ({"route": "/nested/"}, "canonical absolute"),
        ({"route": "/nested?mode=1"}, "canonical absolute"),
        ({"route": "/a/../b"}, "canonical absolute"),
        ({"route": "/a\\b"}, "canonical absolute"),
        ({"route": "/a b"}, "canonical absolute"),
        ({"label": " "}, "label"),
        ({"mobile_label": " 示例"}, "mobile_label"),
        ({"icon": "Bad Icon"}, "icon"),
        ({"section": "admin"}, "section"),
    ],
)
def test_menu_registration_rejects_invalid_fields(changes, message) -> None:
    with pytest.raises(ValueError, match=message):
        _menu(**changes)


def test_menu_registry_rejects_duplicate_identity_and_route() -> None:
    with pytest.raises(ValueError, match="IDs must be unique"):
        register_console_menus((_menu(), _menu(route="/other")))
    with pytest.raises(ValueError, match="routes must be unique"):
        register_console_menus((_menu(), _menu("other")))


def test_menu_registry_rejects_primary_item_after_system_section() -> None:
    with pytest.raises(ValueError, match="precede system"):
        register_console_menus(
            (
                _menu(section="system"),
                _menu("other", "/other"),
            )
        )


def test_menu_contract_has_no_permission_or_runtime_state_fields() -> None:
    fields = ConsoleMenuRegistration.__dataclass_fields__

    assert "permission" not in fields
    assert "enabled" not in fields
    assert "status" not in fields


def test_default_mobile_navigation_is_valid_against_registered_routes() -> None:
    assert validate_mobile_bottom_nav(DEFAULT_MOBILE_BOTTOM_NAV) == DEFAULT_MOBILE_BOTTOM_NAV
