"""The label desk resolves one original waybill without creating a print job."""

from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from console.app import LocalDocFlowApp
from console.database import DocumentRepository
from console.navigation import MOBILE_NAVIGATION_ROUTES, NAVIGATION_BY_ROUTE
from console.routes import ConsoleRouteDispatcher, waybills
from shared.business_modules import BUSINESS_MODULE_BY_CODE
from shared.identity_routes import console_permission


PAGE = "/electronic-labels"
LOOKUP = PAGE + "/lookup"


def _carrier(**changes):
    return {
        "id": 109, "source": "yunda", "waybill_no": "TEST-YD-41", "source_account_id": "test-origin",
        "open_date": date(2026, 10, 22), "destination_site": "合成站", "quantity_lines": "5",
        "receipt_required": 1, "status": "pending", "receiver_name": "不得返回", **changes,
    }


def _manual(**changes):
    return {
        "id": 41, "source": "manual", "waybill_no": "BY00041", "linked_platform": "yunda",
        "linked_waybill_no": "TEST-YD-41", "receipt_required": 0, "quantity_lines": "4",
        "open_date": "2026-10-21", "status": "pending", **changes,
    }


@pytest.fixture
def desk():
    app = object.__new__(LocalDocFlowApp)
    app.settings = SimpleNamespace(app_title="合成测试")
    app.template_env = Mock()
    app._send_json = Mock()
    app._send_html = Mock()
    app.repository = Mock(spec=["get_waybill_by_no", "get_manual_waybill_by_linked_no"])
    app.repository.get_manual_waybill_by_linked_no.return_value = None
    handler = SimpleNamespace(current_admin_user={"id": 12, "role": "admin", "access_permissions": ("business.query:view",)})
    return app, handler


def _lookup(desk, number="TEST-YD-41", *, params=None):
    app, handler = desk
    query = {"number": [number]} if params is None else params
    assert waybills.handle_get(app, handler, LOOKUP, LOOKUP, query)
    app._send_json.assert_called_once()
    return app._send_json.call_args.args[1:]


def test_menu_and_desk_permissions(desk):
    app, handler = desk
    assert PAGE in MOBILE_NAVIGATION_ROUTES
    assert NAVIGATION_BY_ROUTE[PAGE]["label"] == "电子标签打印"
    assert "electronic_labels" in BUSINESS_MODULE_BY_CODE["waybill_query"].menu_contributions
    assert console_permission("GET", PAGE) == console_permission("GET", LOOKUP) == "business.query:view"
    assert console_permission("POST", LOOKUP) != "business.query:view"
    assert console_permission("GET", PAGE + "/unknown") != "business.query:view"
    assert console_permission("POST", "/waybills/41/platform-print-log") == "waybill.write:operate"
    assert PAGE in {item["route"] for item in app._business_module_navigation(handler.current_admin_user)}
    assert PAGE not in {item["route"] for item in app._business_module_navigation({"id": 1, "access_permissions": ()})}
    assert not waybills.handle_post(app, handler, LOOKUP, LOOKUP, {})
    assert not waybills.handle_get(app, handler, PAGE + "/unknown", PAGE, {})


def test_revoked_session_permission_denies_lookup_before_reading_shipment(desk):
    app, handler = desk
    handler.path, handler.command, handler.headers = LOOKUP + "?number=BY00041", "GET", {}
    app.routes = ConsoleRouteDispatcher()
    app._handle_isolated_original_page_request = lambda *_args, **_kwargs: False
    app._active_original_page_proxy_disabled = lambda *_args: False
    app._authenticated_user_from_request = lambda request: request.current_admin_user
    handler.current_admin_user["access_permissions"] = ("waybill.write:operate",)
    app.handle_get(handler)
    assert app._send_json.call_args.args[1] == 403
    app.repository.get_waybill_by_no.assert_not_called()


@pytest.mark.parametrize("role, extra, can_print", [
    ("admin", (), False), ("admin", ("waybill.write:operate",), True), ("super_admin", (), True),
])
def test_open_is_idle_and_printing_needs_operate_permission(desk, role, extra, can_print):
    app, handler = desk
    handler.current_admin_user.update(role=role, access_permissions=("business.query:view", *extra))
    assert waybills.handle_get(app, handler, PAGE, PAGE, {})
    app.template_env.get_template.assert_called_once_with("electronic_labels.html")
    app.template_env.get_template.return_value.render.assert_called_once_with(app_title="合成测试", can_print=can_print)
    app.repository.get_waybill_by_no.assert_not_called()


def test_basic_auth_cannot_lookup_or_print(desk):
    app, handler = desk
    handler.current_admin_user.update(is_legacy_basic_auth=True)
    status, body = _lookup(desk)
    assert status == 403 and not body["ok"]
    app.repository.get_waybill_by_no.assert_not_called()


def test_manual_link_uses_only_original_platform_details_and_preserves_identity(desk):
    app, _ = desk
    app.repository.get_waybill_by_no.side_effect = [_manual(), _carrier()]
    assert _lookup(desk, " BY00041 ") == (200, {"ok": True, "can_print": False, "waybill": {
        "id": 41, "source": "manual", "waybill_no": "BY00041", "platform": "yunda", "platform_name": "韵达",
        "platform_no": "TEST-YD-41", "open_date": "2026-10-22", "destination_site": "合成站", "quantity": "5",
        "receipt_required": True, "label_types": ["main", "child", "receipt"],
    }})
    assert app.repository.get_waybill_by_no.call_args_list == [call("BY00041"), call("TEST-YD-41", source="yunda")]


@pytest.mark.parametrize("source", ["ronghui", "yunda"])
@pytest.mark.parametrize("flag, expected", [(None, None), (2, None), ("0", False), (0, False), ("1", True), (1, True)])
def test_only_verified_receipt_gets_its_label_type(desk, source, flag, expected):
    app, _ = desk
    app.repository.get_waybill_by_no.return_value = _carrier(source=source, receipt_required=flag, quantity_lines=0)
    status, body = _lookup(desk)
    assert status == 200
    bill = body["waybill"]
    assert bill["quantity"] == "0" and bill["receipt_required"] is expected
    assert bill["label_types"] == (["main", "child", "receipt"] if expected else ["main", "child"])
    assert bill["source"] == bill["platform"] == source
    assert bill["waybill_no"] == bill["platform_no"] == "TEST-YD-41"


@pytest.mark.parametrize("params", [
    {}, {"number": [""]}, {"number": ["BY00", "BY01"]}, {"number": ["BY00"], "account_id": ["bad"]},
    {"number": ["abcd 123"]}, {"number": ["X" * 41]}, {"number": ["../bad"]},
])
def test_never_searches_by_partial_or_override_fields(desk, params):
    app, _ = desk
    status, body = _lookup(desk, params=params)
    assert status == 400 and not body["ok"]
    app.repository.get_waybill_by_no.assert_not_called()


@pytest.mark.parametrize("rows, message", [
    ([_manual(linked_platform="best", linked_waybill_no="")], "没有绑定"),
    ([_manual(linked_platform="best", status="cancelled")], "作废"),
    ([_manual(linked_platform="unknown")], "没有绑定"),
    ([_manual(linked_waybill_no="bad input")], "没有绑定"),
    ([_manual(linked_platform="", linked_waybill_no="")], "没有绑定"),
    ([_manual(), _carrier(waybill_no="UNRELATED")], "不一致"),
    ([_manual(), _carrier(source="ronghui")], "不一致"),
    ([_manual(), _carrier(status="cancelled")], "作废"),
    ([_manual(status="已作废"), _carrier()], "作废"),
    ([_manual(), _carrier(source_account_id="")], "账号"),
    ([_manual(), _carrier(open_date="2026-11-31")], "日期"),
    ([_manual(), _carrier(open_date=None)], "日期"),
    ([_manual(), ValueError("ambiguous")], "多条"),
    ([ValueError("ambiguous")], "多条"),
    ([_carrier(waybill_no="by00041")], "不完全一致"),
])
def test_missing_or_conflicting_print_identity_never_falls_back_to_a_boyi_label(desk, rows, message):
    app, _ = desk
    app.repository.get_waybill_by_no.side_effect = rows
    status, body = _lookup(desk, "BY00041")
    assert status == 409 and not body["ok"] and message in body["message"] and "waybill" not in body and "original" not in body


@pytest.mark.parametrize("rows, number, expected, platforms", [
    ([None], "NO-RECORD", "NO-RECORD", ["ronghui", "yunda", "best"]),
    ([_manual(), None], "BY00041", "TEST-YD-41", ["yunda"]),
    ([_manual(linked_platform="ronghui", linked_waybill_no="RH-T1"), None], "BY00041", "RH-T1", ["ronghui"]),
    ([_manual(linked_platform="best", linked_waybill_no="BEST-T1")], "BY00041", "BEST-T1", ["best"]),
    ([_carrier(source="best", waybill_no="BEST-T1")], "BEST-T1", "BEST-T1", ["best"]),
])
def test_only_explicit_original_site_choices_when_no_local_platform_row(desk, rows, number, expected, platforms):
    app, _ = desk
    app.repository.get_waybill_by_no.side_effect = rows
    assert _lookup(desk, number) == (200, {
        "ok": True, "can_print": False, "waybill": None, "original": {
            "query_number": number, "number": expected, "platforms": platforms,
            **({"manual_id": 41, "receipt_required": False} if number == "BY00041" else {}),
        },
    })


@pytest.mark.parametrize("platform", ["ronghui", "yunda", "best"])
def test_unsynced_number_uses_its_only_boyi_binding(desk, platform):
    app, handler = desk
    handler.current_admin_user["access_permissions"] += ("waybill.write:operate",)
    app.repository.get_waybill_by_no.return_value = None
    app.repository.get_manual_waybill_by_linked_no.return_value = _manual(linked_platform=platform, receipt_required=1)
    assert _lookup(desk, " TEST-YD-41 ") == (200, {
        "ok": True, "can_print": True, "waybill": None, "original": {
            "query_number": "TEST-YD-41", "number": "TEST-YD-41", "platforms": [platform],
            "manual_id": 41, "receipt_required": True,
        },
    })
    app.repository.get_manual_waybill_by_linked_no.assert_called_once_with("TEST-YD-41")


@pytest.mark.parametrize("binding,status,message", [
    (_manual(status="cancelled"), 409, "作废"),
    (_manual(linked_platform="other"), 409, "不一致"),
    (_manual(linked_waybill_no="test-yd-41"), 409, "不一致"),
    (_manual(id=None), 409, "不一致"),
    (ValueError("ambiguous"), 409, "多条"),
    (RuntimeError("detail"), 503, "读取失败"),
])
def test_invalid_or_failed_reverse_lookup_never_offers_manual_site_choice(desk, binding, status, message):
    app, _ = desk
    app.repository.get_waybill_by_no.return_value = None
    app.repository.get_manual_waybill_by_linked_no.side_effect = [binding]
    actual, body = _lookup(desk)
    assert actual == status and not body["ok"] and message in body["message"] and "original" not in body


def test_reverse_lookup_reads_at_most_two_manual_bindings_including_cancelled():
    repository = DocumentRepository.__new__(DocumentRepository)
    repository.placeholder = "%s"
    connection = Mock()
    repository.connect = lambda: nullcontext(connection)
    cursor = connection.cursor.return_value
    cursor.fetchall.side_effect = [[], [_manual()], [_manual(), _manual(id=42, status="cancelled")]]
    assert repository.get_manual_waybill_by_linked_no("TEST-YD-41") is None
    sql, values = cursor.execute.call_args.args
    assert "FROM boyi_waybills WHERE source = 'manual' AND linked_waybill_no = %s LIMIT 2" in sql
    assert values == ["TEST-YD-41"]
    assert repository.get_manual_waybill_by_linked_no("TEST-YD-41") == _manual()
    with pytest.raises(ValueError):
        repository.get_manual_waybill_by_linked_no("TEST-YD-41")


def test_read_failure_offers_no_original_choices(desk):
    app, _ = desk
    app.repository.get_waybill_by_no.side_effect = RuntimeError("internal detail")
    status, body = _lookup(desk)
    assert status == 503 and not body["ok"] and "internal detail" not in body["message"] and "original" not in body
