"""Real MySQL: Console customer-share endpoints from customer rules to link lifecycle."""
from __future__ import annotations

import io
import json
import sys
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "console"))
from app import LocalDocFlowApp  # noqa: E402
from shared import receipt_share as rules  # noqa: E402
from tests.mysql_isolated_fixtures import repository, pytestmark  # noqa: E402,F401
from tests.test_receipt_share_refresh_mysql import _insert  # noqa: E402

SECRET = "k" * 48
ADMIN = {"id": 7, "username": "sharer", "display_name": "共享管理员", "role": "admin", "access_permissions": ["receipt.share:view", "receipt.share:operate"]}


class _Handler:
    def __init__(self, body=None, request_id=None):
        raw = json.dumps({**(body or {}), "request_id": request_id}).encode() if body is not None else b""
        self.headers = {"Content-Type": "application/json", "Content-Length": str(len(raw)),
                        "X-Browser-Request-UUID": request_id or ""}
        self.rfile = io.BytesIO(raw)
        self.current_admin_user = ADMIN


@pytest.fixture
def console(repository, tmp_path, monkeypatch):
    settings = tmp_path / "share.env"
    settings.write_text(f"RECEIPT_SHARE_TOKEN_SECRET={SECRET}\nRECEIPT_SHARE_BASE_URL=https://r.example.test\n", encoding="utf-8")
    monkeypatch.setenv("BOYI_RECEIPT_SHARE_ENV_FILE", str(settings))
    connection = repository._connection_factory()
    with connection.cursor() as cursor:
        for table in ("receipt_share_overrides", "receipt_share_rechecks", "receipt_share_items", "receipt_share_events",
                      "receipt_share_waybill_state", "receipt_shares", "receipt_share_customers"):
            cursor.execute(f"DELETE FROM {table}")
        cursor.execute("DELETE FROM ronghui_waybills WHERE waybill_no LIKE 'RC%'")
        cursor.execute("DELETE FROM yunda_waybills WHERE waybill_no = 'RCY1'")
        cursor.execute("DELETE FROM boyi_waybills WHERE waybill_no = 'RCB1'")
    for number, sender in (("RC001", "勇胜"), ("RC002", "勇胜"), ("RC003", "别家")):
        _insert(connection, "ronghui_waybills", {"waybill_no": number, "sender_name": sender, "sender_phone": "07315186128",
                                                 "status": "signed", "open_date": "2026-11-10", "source": "ronghui"})
    connection.commit()
    connection.close()

    class _Repository:
        @contextmanager
        def connect(self):
            conn = repository._connection_factory()
            try:
                yield conn
                conn.commit()
            finally:
                conn.close()

    app = LocalDocFlowApp.__new__(LocalDocFlowApp)
    app.repository = _Repository()
    app._require_same_origin_write = lambda handler: True
    app._mysql_console_principal = lambda user: {"actor_id": str(user["id"])}
    sent, agent = [], []
    app._send_json = lambda handler, status, payload: sent.append((int(status), payload))
    app._agent_request = lambda method, path, **kwargs: agent.append((method, path, kwargs.get("payload"))) or {"ok": True}

    def call(method_name, body=None, *args, query=None):
        sent.clear()
        handler = _Handler(body, str(uuid4())) if body is not None else _Handler()
        target = getattr(app, method_name)
        if body is None:
            target(handler, query or {})
        else:
            target(handler, *args)
        return sent[-1]

    return type("Console", (), {"call": staticmethod(call), "agent": agent, "app": app, "repository": repository})


def _customer(console, **overrides):
    body = {"customer_id": None, "name": "勇胜贸易有限公司", "short_name": "勇胜",
            "match": {"mode": "any", "conditions": [{"field": "sender_name", "op": "eq", "value": "勇胜"}]}, **overrides}
    return console.call("_handle_receipt_share_customer", body)


def _link(console, customer_id, **overrides):
    body = {"customer_id": customer_id, "scope": "all", "date_from": "", "date_to": "", "image_types": ["sign", "receipt"],
            "expires_days": 30, "access_code": "", "naming_template": rules.DEFAULT_NAMING_TEMPLATE, **overrides}
    return console.call("_handle_receipt_share_create", body)


def test_customer_rules_then_link_lifecycle(console):
    status, payload = _customer(console)
    assert status == 200 and payload["data"]["matching_waybills"] == 2  # only this customer's waybills
    customer_id = payload["data"]["customer_id"]
    assert _customer(console)[0] == 409  # the same name again
    assert console.call("_handle_receipt_share_preview", {"match": {"mode": "any", "conditions": [
        {"field": "sender_phone", "op": "contains", "value": "5186"}]}})[1]["data"]["matching_waybills"] == 3
    senders = console.call("_handle_receipt_share_senders", query={"q": ["勇胜"]})[1]["data"]
    assert senders == [{"sender_name": "勇胜", "sender_phone": "07315186128", "waybills": 2}]

    status, payload = _link(console, customer_id, access_code="Ys7#mQ2&kP")
    share = payload["data"]["share"]
    assert status == 200 and payload["data"]["access_code"] == "Ys7#mQ2&kP"
    assert share["access_code"] == "Ys7#mQ2&kP"  # recoverable for copying, sealed in the table
    token = share["url"].rsplit("/", 1)[-1]
    assert share["url"].startswith("https://r.example.test/r/") and rules.is_token_shape(token)
    assert (share["state"], share["image_types_text"], share["has_access_code"]) == ("active", "签收图·回单图", True)
    assert console.agent[-1] == ("POST", "/internal/v1/admin/receipt-shares/refresh", {"share_id": share["id"]})
    with console.repository._connection_factory() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT token_sha256, access_code_sha256, access_code_sealed FROM receipt_shares WHERE id = %s",
                       (share["id"],))
        stored = cursor.fetchone()
    # Only digests are stored: neither the link code nor the access code can be read from the table.
    assert stored["token_sha256"] == rules.token_sha256(token) and token not in json.dumps(stored)
    assert stored["access_code_sha256"] == rules.access_code_sha256(SECRET, share["id"], "Ys7#mQ2&kP")
    assert "Ys7#mQ2&kP" not in stored["access_code_sealed"] and rules.open_access_code(SECRET, share["id"], stored["access_code_sealed"]) == "Ys7#mQ2&kP"

    def act(action, version, **extra):
        return console.call("_handle_receipt_share_action", {"record_version": version, **extra}, share["id"], action)

    status, payload = act("disable", share["record_version"])
    disabled = payload["data"]["share"]
    assert status == 200 and disabled["state"] == "disabled" and disabled["url"] == share["url"]
    assert act("enable", share["record_version"])[0] == 409  # stale version
    enabled = act("enable", disabled["record_version"])[1]["data"]["share"]
    reset = act("reset", enabled["record_version"])[1]["data"]["share"]
    assert reset["url"] != share["url"] and reset["state"] == "active"  # the old link no longer resolves
    with console.repository._connection_factory() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) AS n FROM receipt_shares WHERE token_sha256 = %s", (rules.token_sha256(token),))
        assert cursor.fetchone()["n"] == 0
        cursor.execute("SELECT action FROM receipt_share_events WHERE share_id = %s ORDER BY id", (share["id"],))
        assert [row["action"] for row in cursor.fetchall()] == ["created", "disable", "enable", "reset"]
    renewed = act("renew", reset["record_version"], expires_days=0)[1]["data"]["share"]
    assert renewed["expires_text"] == "长期有效"
    custom = act("renew", renewed["record_version"], expires_days=45)[1]["data"]["share"]
    assert custom["expires_text"].startswith("至 ") and custom["access_code"] == "Ys7#mQ2&kP"  # survives a reset
    assert act("renew", custom["record_version"], expires_days=4000)[0] == 400
    listing = console.call("_handle_receipt_shares_data")[1]["data"]
    assert listing["configured"] is True and [item["id"] for item in listing["shares"]] == [share["id"]]


@pytest.mark.parametrize("change", [
    {"image_types": []}, {"image_types": ["other"]}, {"scope": "everything"}, {"expires_days": -1},
    {"expires_days": 3651}, {"expires_days": "30"},
    {"access_code": "4821"}, {"access_code": "abcdefgh"}, {"access_code": "Ab3<xY9k"}, {"naming_template": "{运单号}.jpg"}, {"scope": "by_date", "date_from": "", "date_to": ""},
    {"customer_id": 999999},
])
def test_invalid_link_settings_are_refused(console, change):
    customer_id = _customer(console)[1]["data"]["customer_id"]
    status, payload = _link(console, change.pop("customer_id", customer_id), **change)
    assert status == 400 and payload["ok"] is False
    with console.repository._connection_factory() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) AS n FROM receipt_shares")
        assert cursor.fetchone()["n"] == 0


def test_repeating_the_same_create_request_returns_the_same_link(console):
    customer_id = _customer(console)[1]["data"]["customer_id"]
    request_id = str(uuid4())
    body = {"customer_id": customer_id, "scope": "all", "date_from": "", "date_to": "", "image_types": ["sign"],
            "expires_days": 7, "access_code": "", "naming_template": rules.DEFAULT_NAMING_TEMPLATE}
    urls = []
    for _ in range(2):
        handler = _Handler(body, request_id)
        sent = []
        console.app._send_json = lambda _handler, status, payload: sent.append(payload)
        console.app._handle_receipt_share_create(handler)
        urls.append(sent[-1]["data"]["share"]["url"])
    assert urls[0] == urls[1]


def test_without_a_real_account_or_a_secret_nothing_is_created(console, monkeypatch):
    customer_id = _customer(console)[1]["data"]["customer_id"]
    monkeypatch.setenv("BOYI_RECEIPT_SHARE_ENV_FILE", "/nonexistent/share.env")
    assert _link(console, customer_id)[0] == 503
    assert console.call("_handle_receipt_shares_data")[1]["data"]["configured"] is False
    monkeypatch.setitem(ADMIN, "is_legacy_basic_auth", True)
    assert console.call("_handle_receipt_shares_data")[0] == 403


def test_generated_access_code_endpoint(console):
    data = console.call("_handle_receipt_share_access_code")[1]["data"]
    assert rules.normalize_access_code(data["access_code"], new=True) == data["access_code"]


def _space(console, sid, **query):
    return console.call("_handle_receipt_share_space", query={k: [str(v)] for k, v in dict(query, id=sid).items()})


def _upload(console, sid, version, number="RC001", *, platform="ronghui", kind="receipt", image=None, rid=None):
    from urllib.parse import quote
    from tests.test_receipt_share_refresh_mysql import _jpeg
    uid = rid or str(uuid4())
    data = image if image is not None else _jpeg((38, 82, 101))
    handler = _Handler()
    handler.rfile = io.BytesIO(data)
    handler.headers.update({"Content-Type": "application/octet-stream", "Content-Length": str(len(data)),
                            "X-Browser-Request-UUID": uid, "X-Document-Metadata": quote(json.dumps({
                                "request_id": uid, "record_version": version, "platform": platform,
                                "waybill_no": number, "kind": kind}))})
    sent = []
    old = console.app._send_json
    try:
        console.app._send_json = lambda handler, status, payload: sent.append((int(status), payload))
        console.app._handle_receipt_share_action(handler, sid, "upload")
        return sent[-1]
    finally:
        console.app._send_json = old


def test_shared_space_persistent_local_upload_deletion_and_recovery(console, monkeypatch):
    from agent.receipt_share_refresh import ReceiptShareRefresher, SharePhotos
    from tests.test_receipt_share_refresh_mysql import _Nas
    from shared import receipt_share_repository as repo
    store = _Nas()
    store.read = lambda path: store.files[path]
    monkeypatch.setattr(console.app, "_receipt_store", lambda: store)
    customer_id = _customer(console)[1]["data"]["customer_id"]
    link = _link(console, customer_id)[1]["data"]["share"]
    other = _link(console, customer_id)[1]["data"]["share"]
    sid = link["id"]
    version = link["record_version"]
    assert _upload(console, sid, version, "RC003")[0] == 400
    assert _upload(console, sid, version, "RC001", platform="yunda")[0] == 400
    assert _upload(console, sid, version, kind="sender_label")[0] == 400
    assert _upload(console, sid, version, image=b"invalid")[0] == 400
    assert not store.files
    rid = str(uuid4())
    code, data = _upload(console, sid, version, rid=rid)
    assert code == 200 and data["data"]["visible"] == 1
    replay = _upload(console, sid, version, rid=rid)[1]["data"]
    assert replay["replayed"] and replay["record_version"] == data["data"]["record_version"]
    assert _upload(console, sid, version, number="RC002", rid=rid)[0] == 409
    assert _upload(console, sid, version, image=b"other file", rid=rid)[0] == 409
    assert len(store.files) == 1
    image = data["data"]["image_id"]
    gallery = _space(console, sid)[1]["data"]
    assert gallery["stats"]["matched"] == 2 and gallery["items"][0]["is_upload"]
    assert "nas_path" not in str(gallery) and "token" not in str(gallery)
    assert _space(console, sid, q="RC002")[1]["data"]["total"] == 0
    assert _space(console, sid, view="orders", platform="ronghui", q="RC003")[0] == 400
    assert _space(console, sid, view="orders", platform="ronghui", q="RC002")[1]["data"]["orders"][0]["can_recheck"]
    job = ReceiptShareRefresher(connect=console.repository._connection_factory, nas=store, read_photos=lambda *_: SharePhotos())
    job.refresh()
    assert _space(console, other["id"])[1]["data"]["total"] == 0
    assert _space(console, sid)[1]["data"]["total"] == 1

    def change(action, rev, target=sid):
        return console.call("_handle_receipt_share_action", {"record_version": rev, "image_id": image}, target, action)
    version = gallery["record_version"]
    assert change("hide", other["record_version"], other["id"])[0] == 409
    assert change("hide", version)[0] == 200
    job.refresh()
    assert _space(console, sid)[1]["data"]["total"] == 0
    with console.repository._connection_factory() as con:
        assert repo.public_image(con, sid, image) is None
    removed = _space(console, sid, tab="removed")[1]["data"]
    assert removed["items"][0]["image_id"] == image and len(store.files) == 1
    assert change("restore", version)[0] == 409
    assert change("restore", removed["record_version"])[0] == 200
    job.refresh()
    assert _space(console, sid)[1]["data"]["total"] == 1
    new_rule = {"mode": "all", "conditions": [{"field": "sender_name", "op": "eq", "value": "别家"}]}
    assert _customer(console, customer_id=customer_id, match=new_rule)[0] == 409
    plan = console.call("_handle_receipt_share_preview", {"match": new_rule, "customer_id": customer_id})[1]["data"]
    assert (plan["added"], plan["removed"], plan["link_count"]) == (1, 2, 2)
    assert _customer(console, customer_id=customer_id, match=new_rule, preview_key=plan["preview_key"])[0] == 200
    assert _space(console, sid)[1]["data"]["total"] == 0
    with console.repository._connection_factory() as con:
        assert repo.public_image(con, sid, image) is None


def test_goods_rules_preview_save_and_shared_space_use_the_same_waybills(console):
    with console.app.repository.connect() as connection, connection.cursor() as cursor:
        for number, goods in (("RC001", "泵"), ("RC002", "水泵"), ("RC003", "配件\r\n泵")):
            cursor.execute("UPDATE ronghui_waybills SET goods_name_lines=%s WHERE waybill_no=%s", (goods, number))
        for table, number, source, goods, state in (
            ("yunda_waybills", "RCY1", "yunda", "泵\n电机", "signed"),
            ("boyi_waybills", "RCB1", "manual", "泵", "in_transit"),
            ("ronghui_waybills", "RC004", "ronghui", "泵", "cancelled"),
        ):
            _insert(connection, table, {"waybill_no": number, "sender_name": "别家", "goods_name_lines": goods,
                                        "status": state, "open_date": "2026-11-10", "source": source})
    exact = {"mode": "any", "conditions": [{"field": "goods_name_lines", "op": "eq", "value": "泵"}]}
    preview = console.call("_handle_receipt_share_preview", {"match": exact})[1]["data"]
    assert preview["matching_waybills"] == 4
    contains = {"mode": "any", "conditions": [{"field": "goods_name_lines", "op": "contains", "value": "泵"}]}
    assert console.call("_handle_receipt_share_preview", {"match": contains})[1]["data"]["matching_waybills"] == 5
    status, saved = _customer(console, match=exact)
    assert status == 200 and saved["data"]["matching_waybills"] == 4
    cid = saved["data"]["customer_id"]
    sid = _link(console, cid)[1]["data"]["share"]["id"]
    assert _space(console, sid)[1]["data"]["stats"]["matched"] == 4
    scoped = {"mode": "all", "conditions": [*exact["conditions"], {"field": "sender_name", "op": "eq", "value": "勇胜"}]}
    impact = console.call("_handle_receipt_share_preview", {"match": scoped, "customer_id": cid})[1]["data"]
    assert (impact["matching_waybills"], impact["removed"]) == (1, 3)
    assert _customer(console, customer_id=cid, match=scoped, preview_key=impact["preview_key"])[0] == 200
    assert _space(console, sid)[1]["data"]["stats"]["matched"] == 1
    orders = _space(console, sid, view="orders")[1]["data"]["orders"]
    assert [(row["platform"], row["waybill_no"]) for row in orders] == [("ronghui", "RC001")]


def test_whole_waybill_regex_preview_save_update_and_real_shared_space(console):
    with console.app.repository.connect() as connection, connection.cursor() as cursor:
        cursor.execute("UPDATE ronghui_waybills SET remark='仓库交接 1001-2600000001', goods_name_lines=%s, "
                       "receipt_number='RH-123', recorded_cost='32.50', receiver_address='长沙雨花', "
                       "receipt_required='1', open_date='2026-11-09' WHERE waybill_no='RC001'", ("配件\r\n阀A12",))
        cursor.execute("UPDATE ronghui_waybills SET remark='仓库交接 1001-2600000002', goods_name_lines='阀A120' "
                       "WHERE waybill_no='RC002'")
        cursor.execute("UPDATE ronghui_waybills SET remark=%s WHERE waybill_no='RC003'", ("货运%_!",))
        common = {"sender_name": "勇胜", "goods_name_lines": "阀B17\n配件", "receiver_address": "长沙雨花",
                  "status": "signed", "remark": "仓库交接 1001-2600000010", "open_date": "2026/11/10"}
        _insert(connection, "yunda_waybills", dict(common, waybill_no="RCY1", source="yunda", receipt_number="YD-456"))
        _insert(connection, "boyi_waybills", dict(common, waybill_no="RCB1", source="manual", linked_platform="best",
                                                    linked_waybill_no="8100000001", receipt_required=0))
        _insert(connection, "ronghui_waybills", dict(common, waybill_no="RC004", source="ronghui", status="cancelled"))

    def rule(field, op, value):
        return {"field": field, "op": op, "value": value}

    def preview(*conditions, mode="all"):
        status, body = console.call("_handle_receipt_share_preview", {"match": {"mode": mode, "conditions": conditions}})
        assert status == 200, body
        return body["data"]["matching_waybills"]

    remark = rule("remark", "regex", r"交接 1001-\d{10}$")
    cargo = rule("goods_name_lines", "regex", "^阀[AB][0-9]{2}$")
    assert preview(remark) == 4
    assert preview(remark, cargo) == 3
    assert preview(rule("any_field", "regex", "^阀[AB][0-9]{2}$")) == 3
    assert preview(rule("any_field", "contains", "1001-2600")) == 4
    assert preview(rule("any_field", "eq", "阀A12")) == 1
    assert preview(rule("remark", "contains", "%_!")) == 1
    assert preview(rule("remark", "regex", r"^货运%_!$")) == 1
    assert preview(rule("remark", "regex", "' OR 1=1 --")) == 0
    assert preview(rule("receiver_address", "regex", "雨花$"), rule("receipt_required", "eq", "是")) == 1
    assert preview(rule("status", "eq", "已签收"), rule("open_date", "eq", "2026-11-10"), cargo) == 2
    assert preview(rule("source", "eq", "博益"), rule("receipt_required", "regex", "^否$")) == 1
    assert preview(rule("recorded_cost", "regex", r"^32\.50$"), rule("receipt_number", "regex", "^RH-")) == 1
    link = rule("linked_platform", "eq", "百世")
    receipt = rule("receipt_number", "regex", "^YD-")
    assert preview(link, receipt) == 0
    assert preview(link, receipt, mode="any") == 2
    assert preview(rule("linked_waybill_no", "regex", "^81"), remark) == 1
    original = {"mode": "all", "conditions": [cargo, remark, rule("sender_name", "eq", "勇胜")]}
    status, saved = _customer(console, match=original)
    assert status == 200 and saved["data"]["matching_waybills"] == 3
    cid = saved["data"]["customer_id"]
    sid = _link(console, cid)[1]["data"]["share"]["id"]
    assert _space(console, sid)[1]["data"]["stats"]["matched"] == 3
    assert console.app._share_listing()["customers"][0]["match"] == original
    scoped = {"mode": "all", "conditions": [remark, receipt]}
    assert _customer(console, customer_id=cid, match=scoped)[0] == 409
    impact = console.call("_handle_receipt_share_preview", {"match": scoped, "customer_id": cid})[1]["data"]
    assert (impact["matching_waybills"], impact["removed"], impact["added"]) == (1, 2, 0)
    assert _customer(console, customer_id=cid, match=scoped, preview_key=impact["preview_key"])[0] == 200
    orders = _space(console, sid, view="orders")[1]["data"]["orders"]
    assert [(row["platform"], row["waybill_no"]) for row in orders] == [("yunda", "RCY1")]


def test_every_rule_field_matches_the_same_anchored_text_on_its_own_platform(console):
    import re

    with console.app.repository.connect() as connection, connection.cursor() as cursor:
        for platform, table, source, number, label, expected_count in (
            ("ronghui", "ronghui_waybills", "ronghui", "RC010", "融辉", 31),
            ("yunda", "yunda_waybills", "yunda", "RCY1", "韵达", 31),
            ("boyi", "boyi_waybills", "manual", "RCB1", "博益", 28),
        ):
            cursor.execute(f"SHOW COLUMNS FROM {table}")
            available = {column["Field"] for column in cursor.fetchall()} & rules.MATCH_FIELDS.keys()
            assert len(available) == expected_count
            row = dict.fromkeys(available, "示例")
            row.update(waybill_no=number, source=source, open_date="2026/11/10", status="signed",
                       created_at="2026-11-10 09:00:00", updated_at="2026-11-10 19:30:00", receipt_required=1,
                       freight_fee="0.00", package_type_lines="纸箱\r\n托盘", quantity_lines="1\n2",
                       receiver_phone="00000", goods_name_lines="电机\r轴承", weight_volume="5 kg / 0.1 m³")
            if platform == "boyi":
                row.update(linked_platform="yunda", linked_waybill_no="8100000000")
            _insert(connection, table, row)
            visible = dict(row, source=label, status="已签收", open_date="2026-11-10", receipt_required="是",
                           package_type_lines="托盘", quantity_lines="2", goods_name_lines="轴承")
            if platform == "boyi":
                visible["linked_platform"] = "韵达"
            parts, params = [], []
            for key in sorted(available):
                pattern = "^" + re.escape(visible[key]) + "$"
                match = {"mode": "all", "conditions": [{"field": key, "op": "regex", "value": pattern}]}
                assert rules.match_rules_match(match, row, platform=platform), (platform, key)
                expression, values = rules.match_rules_sql(match, platform=platform)
                parts.append(f"{expression} AS hit_{key}")
                params.extend(values)
            cursor.execute(f"SELECT {', '.join(parts)} FROM {table} w WHERE w.waybill_no=%s", (*params, number))
            result = cursor.fetchone()
            assert len(result) == expected_count
            assert [key for key, matched in result.items() if matched != 1] == [], platform


def test_invalid_regex_does_not_save_or_change_existing_visibility(console):
    cid = _customer(console)[1]["data"]["customer_id"]
    sid = _link(console, cid)[1]["data"]["share"]["id"]
    original = console.app._share_listing()["customers"][0]["match"]
    for value in ("(", ".*", "(a+)+$", r"(?P<label>demo)"):  # Python named groups are not ICU syntax.
        match = {"mode": "all", "conditions": [{"field": "remark", "op": "regex", "value": value}]}
        for status, response in (console.call("_handle_receipt_share_preview", {"match": match}),
                                 _customer(console, customer_id=cid, match=match)):
            assert status == 400 and "第 1 条" in response["message"]
    assert console.app._share_listing()["customers"][0]["match"] == original
    assert _space(console, sid)[1]["data"]["stats"]["matched"] == 2


def test_empty_share_find_sender_and_single_recheck(console, monkeypatch):
    from agent.receipt_share_refresh import ReceiptShareRefresher, SharePhotos
    from tests.test_receipt_share_refresh_mysql import _Nas
    missing = {"mode": "any", "conditions": [{"field": "sender_name", "op": "contains", "value": "示例全称"}]}
    cid = _customer(console, match=missing)[1]["data"]["customer_id"]
    sid = _link(console, cid)[1]["data"]["share"]["id"]
    assert _space(console, sid)[1]["data"]["stats"]["matched"] == 0
    found = console.call("_handle_receipt_share_senders", query={"q": ["RC001"], "platform": ["ronghui"]})
    assert found[1]["data"][0]["sender_name"] == "勇胜"
    match = {"mode": "all", "conditions": [{"field": "sender_name", "op": "eq", "value": "勇胜"}]}
    preview = console.call("_handle_receipt_share_preview", {"match": match, "customer_id": cid})[1]["data"]
    assert _customer(console, customer_id=cid, match=match, preview_key=preview["preview_key"])[0] == 200
    calls = []
    job = ReceiptShareRefresher(connect=console.repository._connection_factory, nas=_Nas(),
                                read_photos=lambda p, n: calls.append((p, n)) or SharePhotos())
    job.refresh()
    calls.clear()
    version = _space(console, sid)[1]["data"]["record_version"]
    body = {"record_version": version, "platform": "ronghui", "waybill_no": "RC001"}
    assert console.call("_handle_receipt_share_action", body, sid, "recheck")[0] == 200
    assert console.call("_handle_receipt_share_action", dict(body, record_version=version+1), sid, "recheck")[0] == 409
    job.refresh()
    assert calls == [("ronghui", "RC001")]
    monkeypatch.setitem(ADMIN, "access_permissions", ["receipt.share:view"])
    assert _upload(console, sid, version + 1)[0] == 403
