"""An authenticated scan is not a new daily publication. Exercise the real HTTP/SQL boundary offline."""
import asyncio
import datetime as dt
import json
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pymysql
import pytest

from agent import driver_scan as scan
from console.services import driver_delivery as desk, driver_scan as service
from shared.driver_dispatch import DriverError, STATION, ZONE, complete, ready_to_deliver, rows
from tests.driver_publication_fixture import publish_driver_sheet
from tests.test_driver_dispatch import NO, PART, _paper, db, transaction

NEW = "R00000007426"
CODE = NEW + "0001"


def facts(no=NEW, arrived=2):
    return dict(no=no, arrived=arrived, total=5, checkedAt=dt.datetime.now(ZONE).isoformat(timespec="seconds"),
                facts=dict(quantity="5", signed=False, hold=False, address="示例五金城南门", goods="配件", weight="12.0",
                           phone="10000007426", recipient="示例收件人", receipt=False, collect="0", pay="0",
                           senderPhones=["10000008888"], sender="示例发件人"))


def test_station_specific_child_distribution():
    def record(child, site, kind="卸车", minute=10):
        return dict(BILL_CODE=child, SCAN_SITE=site, SCAN_TYPE=kind, SCAN_DATE=f"2026-12-30 08:{minute:02d}:00")

    a = record(CODE, STATION)
    other = record(NEW+"0002", "邵阳操作场", "到件")
    foreign = record(NEW+"0003", "示例中转站")
    assert scan.warehouse_arrival(NEW, 5, [a, a, other, foreign, record(NEW, STATION)]) == 2
    assert scan.warehouse_arrival(NEW, 5, [a, record(CODE, STATION, "装车", 11)]) == 0
    assert scan.warehouse_arrival(NEW, 5, []) is None
    with pytest.raises(DriverError):
        scan.warehouse_arrival(NEW, 5, [a, record(CODE, "示例其他站")])
    with pytest.raises(DriverError):
        scan.warehouse_arrival(NEW, 1, [a, other])
    with pytest.raises(DriverError):
        scan.warehouse_arrival(NEW, 5, [{}])


def test_hub_dispatch_keeps_only_the_unloaded_children_bound_for_our_station():
    second = NEW + "0002"
    unload = dict(BILL_CODE=CODE, SCAN_SITE="邵阳操作场", SCAN_TYPE="卸车", SCAN_DATE="2026-12-30 08:10:00")
    dispatch = dict(unload, SCAN_TYPE="发件", PRE_OR_NEXT_STATION=STATION, SCAN_DATE="2026-12-30 09:00:00")
    other = dict(dispatch, BILL_CODE=second)
    # An unsorted, duplicated track must count each child once, never borrowing the main bill's unload.
    scans = [other, dispatch, dict(unload, BILL_CODE=NEW), unload, dispatch]
    assert scan.warehouse_arrival(NEW, 2, scans, second) == 1
    scans.append(dict(unload, BILL_CODE=second))
    assert scan.warehouse_arrival(NEW, 2, scans, CODE) == 2
    assert scan.warehouse_arrival(NEW, 2, list(reversed(scans)), second) == 2
    moved = dict(other, SCAN_DATE="2026-12-30 09:10:00", PRE_OR_NEXT_STATION="示例其他站")
    assert scan.warehouse_arrival(NEW, 2, [moved, *scans]) == 1
    assert scan.warehouse_arrival(NEW, 2, [*scans, dict(moved, SCAN_TYPE="到件", SCAN_SITE=STATION)]) == 2


def test_hub_dispatch_requires_an_exact_leg_and_unambiguous_destination():
    unload = dict(BILL_CODE=CODE, SCAN_SITE="邵阳操作场", SCAN_TYPE="卸车", SCAN_DATE="2026-12-30 08:10:00")
    dispatch = dict(unload, SCAN_TYPE="发件", PRE_OR_NEXT_STATION=STATION, SCAN_DATE="2026-12-30 09:00:00")
    elsewhere = dict(dispatch, PRE_OR_NEXT_STATION="邵阳大祥站")
    for scans in (
        [dispatch], [unload, elsewhere], [dict(unload, SCAN_SITE="示例分拨"), dispatch],
        [dict(unload, SCAN_TYPE="到件"), dispatch], [unload, dict(dispatch, SCAN_SITE="示例分拨")],
        [unload, dict(elsewhere, SCAN_DATE="2026-12-30 08:30:00"), dispatch],
        [unload, dispatch, dict(unload, SCAN_SITE="示例其他站", SCAN_DATE="2026-12-30 10:00:00")],
    ):
        assert scan.warehouse_arrival(NEW, 1, scans) == 0
    for rows in ([dict(dispatch, PRE_OR_NEXT_STATION=None)], [dispatch, elsewhere], [elsewhere, dispatch]):
        with pytest.raises(DriverError, match="下一站"):
            scan.warehouse_arrival(NEW, 1, [unload, *rows])


def test_live_read_checks_main_scope_and_does_not_disclose_parties_to_recheck(monkeypatch):
    s = Mock()
    monkeypatch.setattr(scan.tms, "session", lambda: (s, None))
    monkeypatch.setattr(scan.tracking, "_resolve_widget_menu_url", lambda *a, **kw: "tracking-page")
    get = Mock(return_value=facts()["facts"])
    monkeypatch.setattr(scan.tms, "query", get)
    fetch = Mock(return_value=[])
    monkeypatch.setattr(scan.tracking, "_post_form_rows", fetch)
    assert scan.read_ticket(NEW, False)["arrived"] is None
    assert get.call_args.kwargs["tracking_url"] == "tracking-page"
    assert fetch.call_args.args[2] == {"BILL_CODE": NEW} and fetch.call_args.kwargs["strict"]
    assert "facts" not in scan.read_ticket(NEW, True)
    for change in (dict(quantity=None), dict(hold=True), dict(signed=True), dict(abnormal_sign={"reason": "异常"})):
        get.return_value = dict(facts()["facts"], **change)
        with pytest.raises(DriverError):
            scan.read_ticket(NEW, False)


class Station:
    def __init__(self, factory, monkeypatch):
        self.db = factory
        self.live = facts()
        self.calls = []
        self.active = 0
        self.after = None
        self.user = {"id": 5, "access_permissions": ["driver.delivery:operate"]}
        monkeypatch.setattr(scan, "read_ticket", self.read_ticket)
        monkeypatch.setattr(desk, "current_admin_user", lambda: self.user)

    def read_ticket(self, no, office, code):
        assert self.active == 0 and no == self.live["no"]
        assert scan.scan_main(code) == no and (not office or code == no)
        self.calls.append((no, office))
        if self.after:
            self.after()
        return {k: v for k, v in self.live.items() if not office or k != "facts"}

    @contextmanager
    def connect(self):
        with self.db(cursorclass=pymysql.cursors.DictCursor) as con:
            con.begin()
            self.active += 1
            try:
                yield con
                con.commit()
            except BaseException:
                con.rollback()
                raise
            finally:
                self.active -= 1

    async def call_read(self, *, handler, **kw):
        assert kw["account_ids"] == (scan.SETTLEMENT_ACCOUNT_ID,)
        return await handler()

    def agent_request(self, method, path, *, payload, timeout):
        assert method == "POST" and path == "/internal/v1/driver/scan-lookup" and set(payload) == {"permit"}
        result = asyncio.run(scan.lookup(self.db, self, payload))
        with pytest.raises(DriverError):
            scan._consume(self.db, payload)
        return {"ok": True, "data": result}

    def post(self, op, body, auth=None, status=200):
        app = Mock()
        app._agent_request = self.agent_request
        app.repository = self
        app._parse_json_body.return_value = body
        app._is_super_admin_user.return_value = False
        app._require_same_origin_write.return_value = True
        req = SimpleNamespace(command="POST", headers={"Content-Type": "application/json", "Content-Length": "2",
                                                      "Authorization": auth or ""})
        public = auth is not None
        desk.handle(app, req, (desk.PUBLIC if public else desk.DESK+"/") + op, public=public)
        result = app._send_json.call_args.args
        assert result[1] == status, (op, result[1], result[2].get("error"))
        return result[2]

    def pair(self, driver):
        with transaction(self.db) as cur:
            ticket = desk.admin(cur, "activate", {"driver": driver}, "desk", True)["qr"].split("|")[1]
            result = desk.mobile(cur, "pair", {"ticket": ticket}, "")
        return lambda op, status=200, **kw: self.post(op, kw, "Bearer " + result["session"], status)


def payload(row, mode=None):
    data = {key: row[key] for key in ("scanCode", "no", "version", "scanStamp")}
    if mode:
        data["mode"] = mode
    if mode == "confirm":
        data["confirmedTotal"] = row["total"]
    return data


@pytest.mark.parametrize("arrived", [None, 0, 2])
def test_scan_before_first_publication_report_claim_route_proof_and_office(db, monkeypatch, arrived):
    station = Station(db, monkeypatch)
    station.live = facts(arrived=arrived)
    with transaction(db) as cur:
        cur.execute("UPDATE daily_sign_sync_runs SET status='running'")
        cur.execute("UPDATE driver_settings SET automatic=1")
    first, other = station.pair(1), station.pair(2)
    state = first("list")
    assert state["scanProtocol"] == 1 and not state["rows"]
    choice = first("scan-lookup", scanCode=CODE)["row"]
    assert choice["arrived"] == arrived and choice["total"] == 5 and choice["phoneHint"] == "尾号 7426"
    assert "phone" not in choice and "sender" not in choice and "10000007426" not in json.dumps(choice)
    assert not first("list")["rows"]
    dial = dict(payload(choice), target="recipient", kind="dial", poolDial=True, id="a"*32, at=1_750_000_000_000)
    assert first("contact", **dial)["phone"] == "10000007426"
    first("contact", **dial, opened=True)
    second = other("scan-lookup", scanCode=CODE)["row"]
    assert other("contact", **dict(dial, **payload(second), id="b"*32))["changed"]
    first("scan-claim", 409, **dict(payload(choice, "confirm"), confirmedTotal=3))
    first("scan-claim", 409, **payload(choice, "claim"))
    accepted = first("scan-claim", **payload(choice, "confirm"))
    row, = accepted["rows"]
    assert row["owner"] == "me" and row["version"] == 2 and row["arrivalReview"] and row["physicalConfirmed"]
    assert row["arrived"] == arrived and row["phone"] == "10000007426" and not row["issue"]
    assert not complete(row) and ready_to_deliver(row) and not row["r13"] and not row["signClass"]
    assert first("list")["rows"] == [row] and not other("list")["rows"]
    other("scan-claim", 409, **payload(second, "confirm"))
    first("scan-claim", 409, **payload(choice, "confirm"))
    with transaction(db) as cur:
        board = desk.dashboard(cur)
        report, = board["arrivalReports"]
        assert report["code"] == CODE and report["arrived"] == arrived and report["active"]
        assert next(r for r in board["rows"] if r["no"] == NEW)["dispatchable"]
        assert any(r["tracking_number"] == NEW for r in rows(cur, for_refresh=True))
        cur.execute("SELECT COUNT(*) n FROM arrival_stat_items WHERE tracking_number=%s", (NEW,))
        assert cur.fetchone()["n"] == 0
        cur.execute("SELECT COUNT(*) n FROM driver_print_jobs")
        assert cur.fetchone()["n"] == 0
        cur.execute("UPDATE driver_tasks SET location=%s WHERE tracking_number=%s",
                    (json.dumps(dict(address=row["address"], lng=111.5, lat=27.2)), NEW))
    first("route", step="check", stops=[dict(lng=111.5, lat=27.2, orders=[dict(no=NEW, version=2)])],
          returnToStation=False, station=None)
    photo = first("proof", no=NEW, version=2, id="a"*32, sign=_paper(NEW), handover="本人入户")
    assert photo["state"] == "review"
    data = dict(id=report["id"], no=NEW)
    station.post("arrival-close", data, status=409)
    station.user["access_permissions"] = ["driver.delivery:view"]
    station.post("arrival-recheck", data, status=409)
    station.user["access_permissions"] = ["driver.delivery:operate"]
    assert station.post("arrival-recheck", data)["arrived"] == arrived
    station.post("arrival-close", data, status=409)
    station.live = facts(arrived=5)
    assert station.post("arrival-recheck", data)["arrived"] == 5
    assert station.post("arrival-close", dict(data, note="已核对"))["closed"]
    station.post("arrival-close", data, status=409)
    with transaction(db) as cur:
        assert not desk.dashboard(cur)["arrivalReports"]
        cur.execute("SELECT state FROM driver_proofs WHERE tracking_number=%s", (NEW,))
        assert cur.fetchone()["state"] == "review"
        cur.execute("SELECT COUNT(*) n FROM arrival_stat_items WHERE tracking_number=%s", (NEW,))
        assert cur.fetchone()["n"] == 0


def test_lookup_requires_exact_child_when_all_children_are_known():
    one = dict(BILL_CODE=CODE, SCAN_SITE=STATION, SCAN_TYPE="卸车", SCAN_DATE="2026-12-30 08:12:30")
    assert scan.warehouse_arrival(NEW, 1, [one], CODE) == 1
    with pytest.raises(DriverError, match="整票记录"):
        scan.warehouse_arrival(NEW, 1, [one], NEW + "0009")
    assert scan.warehouse_arrival(NEW, 5, [one], NEW + "0002") == 1
    for change in (dict(BILL_CODE=PART + "0002"), dict(SCAN_DATE="bad"), dict(SCAN_SITE="")):
        with pytest.raises(DriverError):
            scan.warehouse_arrival(NEW, 5, [dict(one, **change)], CODE)


def test_real_ronghui_adapters_with_synthetic_responses(monkeypatch):
    from agent.tms_runtime.scripts.ronghui_tms_tracking import RonghuiTmsTrackingError

    source = dict(BILL_CODE=NEW, PIECE_NUMBER=5, DISPATCH_MODE="派送", DESTINATION=STATION, GOODS_NAME="配件",
                  ACCEPT_MAN="示例收货人", ACCEPT_MAN_PHONE="10000007426", ACCEPT_MAN_ADDRESS="示例路 22 号",
                  SETTLEMENT_WEIGHT="2.50", TOPAYMENT="0", GOODS_PAYMENT="45.00", BL_INDENTURE=0)
    main = dict(BILL_CODE=NEW, SCAN_TYPE="发车", SCAN_SITE="示例中转站", SCAN_DATE="2026-12-30 06:01:30")
    child = dict(main, BILL_CODE=CODE, SCAN_TYPE="卸车", SCAN_SITE="邵阳操作场")
    answers = {
        scan.tms.detail.DETAIL_URL: dict(success=True, result=dict(data=[source])),
        scan.tracking.SCAN_MAIN_ROWS_URL: dict(rows=[main]),
        scan.tracking.SCAN_ROWS_URL: dict(rows=[main, child, child], total=3),
    }
    s = Mock()

    def respond(url, *, data, timeout, **_):
        assert data.get("billCode", data.get("BILL_CODE")) == NEW and 0 < timeout <= 10
        return SimpleNamespace(raise_for_status=lambda: None, status_code=200, json=lambda: answers[url])

    s.post.side_effect = respond
    monkeypatch.setattr(scan.tms, "session", lambda: (s, None))
    monkeypatch.setattr(scan.tracking, "_resolve_widget_menu_url", lambda *a, **kw: "tracking-page")
    read = scan.read_ticket(NEW, False, CODE)
    assert read["arrived"] == 1 and read["total"] == 5 and read["facts"]["recipient"] == "示例收货人"
    assert read["facts"]["collect"] == "45.00"
    assert s.post.call_count == 3
    for bad in ({"success": False, "rows": []}, {"success": "false", "rows": []}, {"rows": [None]},
                {"rows": [], "total": 3}, {}, "login"):
        answers[scan.tracking.SCAN_ROWS_URL] = bad
        with pytest.raises(RonghuiTmsTrackingError):
            scan.read_ticket(NEW, False, CODE)
    answers[scan.tracking.SCAN_ROWS_URL] = {"rows": []}
    for field, value in [("DESTINATION", "示例其他站"), ("DISPATCH_MODE", "自提"), ("BILL_CODE", NO)]:
        answers[scan.tms.detail.DETAIL_URL] = dict(result=dict(data=[dict(source, **{field: value})]))
        with pytest.raises(DriverError):
            scan.read_ticket(NEW, False, CODE)


def test_complete_off_sheet_print_release_and_reclaim_are_assignment_scoped(db, monkeypatch):
    station = Station(db, monkeypatch)
    station.live = facts(arrived=5)
    first, other = station.pair(1), station.pair(2)
    for code in (NEW, "H" + NEW, NEW + "000", CODE + "1", " R000000074260001", "B001", None, 12):
        first("scan-lookup", 409, scanCode=code)
    assert not station.calls
    order = first("scan-lookup", scanCode=CODE)["row"]
    first("scan-claim", 409, **payload(order, "confirm"))
    first("scan-claim", 409, **payload(order, "wait"))
    reply = first("scan-claim", **payload(order, "claim"))
    row, = [r for r in reply["rows"] if r["no"] == NEW]
    assert complete(row) and not row["partialClaim"] and not row["arrivalReview"] and not row["r13"]
    assert not any(r["no"] == NEW for r in other("list")["rows"])
    ref = dict(no=NEW, version=2)
    first("print", orders=[ref], requestId="1"*32)
    first("release", orders=[dict(ref, print="waiting")])
    with transaction(db) as cur:
        cur.execute("SELECT state FROM driver_print_jobs WHERE tracking_number=%s", (NEW,))
        assert cur.fetchone()["state"] == "cancelled"
        assert not desk.dashboard(cur)["arrivalReports"]
    assert not any(r["no"] == NEW for r in other("list")["rows"])
    other("claim", 409, orders=[dict(no=NEW, version=3)])
    station.live = facts(arrived=1)
    next_order = other("scan-lookup", scanCode=NEW+"0002")["row"]
    held = other("scan-claim", **payload(next_order, "wait"))
    waiting, = [r for r in held["rows"] if r["no"] == NEW]
    assert waiting["version"] == 4 and not ready_to_deliver(waiting) and waiting["partialClaim"]
    other("proof", 409, no=NEW, version=4, id="b"*32, sign=_paper(NEW), handover="本人入户")
    preview = other("scan-lookup", scanCode=NEW+"0002")["row"]
    other("scan-claim", **payload(preview, "confirm"))
    other("scan-claim", 409, **payload(preview, "confirm"))
    with transaction(db) as cur:
        report, = desk.dashboard(cur)["arrivalReports"]
        assert report["driverId"] == 2 and report["revision"] == 4
    other("release", orders=[dict(no=NEW, version=4)])
    with transaction(db) as cur:
        report, = desk.dashboard(cur)["arrivalReports"]
        assert not report["active"] and report["code"] == NEW+"0002"
        cur.execute("SELECT COUNT(*) n FROM driver_events WHERE tracking_number=%s AND action='claim'", (NEW,))
        assert cur.fetchone()["n"] == 2


def test_changed_live_count_and_custody_between_lookup_and_action(db, monkeypatch):
    station = Station(db, monkeypatch)
    first, other = station.pair(1), station.pair(2)
    initial = first("scan-lookup", scanCode=CODE)["row"]
    station.live = facts(arrived=3)
    first("scan-claim", 409, **payload(initial, "confirm"))
    first("contact", 409, **dict(payload(initial), target="recipient", kind="dial", poolDial=True,
                                 id="a"*32, at=1_750_000_000_000))
    current = first("scan-lookup", scanCode=CODE)["row"]
    rival = other("scan-lookup", scanCode=NEW+"0002")["row"]

    def take_during_read():
        station.after = None
        other("scan-claim", **payload(rival, "confirm"))

    station.after = take_during_read
    first("scan-claim", 409, **payload(current, "confirm"))
    first("scan-lookup", 409, scanCode=CODE)
    with transaction(db) as cur:
        report, = desk.dashboard(cur)["arrivalReports"]
        assert report["driverId"] == 2 and report["active"]
        cur.execute("SELECT action FROM driver_events WHERE tracking_number=%s ORDER BY id", (NEW,))
        assert [r["action"] for r in cur.fetchall()] == ["claim", "arrival_report"]


def test_regular_claim_can_report_once_without_second_claim_and_keeps_manual_review(db, monkeypatch):
    station = Station(db, monkeypatch)
    station.live = facts(PART, arrived=1)
    station.live.update(total=2)
    station.live["facts"]["quantity"] = 2
    driver = station.pair(1)
    driver("claim", orders=[dict(no=PART, version=1)])
    preview = driver("scan-lookup", scanCode=PART)["row"]
    assert preview["owner"] == "me"
    driver("scan-claim", 409, **payload(preview, "wait"))
    accepted = driver("scan-claim", **payload(preview, "confirm"))
    row, = [r for r in accepted["rows"] if r["no"] == PART]
    assert row["version"] == 2 and row["physicalConfirmed"] and row["r13"]
    with transaction(db) as cur:
        report, = desk.dashboard(cur)["arrivalReports"]
        assert (report["code"], report["total"], report["arrived"]) == (PART, 2, 1)
        cur.execute("SELECT COUNT(*) n FROM driver_events WHERE tracking_number=%s AND action='claim'", (PART,))
        assert cur.fetchone()["n"] == 1
        cur.execute("UPDATE driver_settings SET automatic=1")
    station.live.update(arrived=2)
    key = dict(no=PART, id=report["id"])
    station.post("arrival-recheck", key)
    station.post("arrival-close", key)
    [order] = [r for r in driver("list")["rows"] if r["no"] == PART]
    assert not order["arrivalReview"] and order["arrived"] == 2
    assert driver("proof", no=PART, version=2, id="c"*32, sign=_paper(PART), handover="本人入户")["state"] == "review"


def test_office_recheck_failure_and_late_response_cannot_reuse_an_older_match(db, monkeypatch):
    station = Station(db, monkeypatch)
    driver = station.pair(1)
    preview = driver("scan-lookup", scanCode=CODE)["row"]
    driver("scan-claim", **payload(preview, "confirm"))
    with transaction(db) as cur:
        report, = desk.dashboard(cur)["arrivalReports"]
    key = dict(no=NEW, id=report["id"])
    station.live = facts(arrived=5)
    assert station.post("arrival-recheck", key)["arrived"] == 5
    station.live = facts(arrived=-1)
    station.post("arrival-recheck", key, status=409)
    station.post("arrival-close", key, status=409)
    with transaction(db) as cur:
        latest, = desk.dashboard(cur)["arrivalReports"]
        assert not latest["recheckedAt"]

    def newer_read():
        station.after = None
        station.post("arrival-close", key, status=409)
        station.live = facts(arrived=3)
        assert station.post("arrival-recheck", key)["arrived"] == 3
        station.live = facts(arrived=5)

    station.live = facts(arrived=5)
    station.after = newer_read
    station.post("arrival-recheck", key, status=409)
    with transaction(db) as cur:
        latest, = desk.dashboard(cur)["arrivalReports"]
        assert latest["recheckedArrived"] == 3 and latest["recheckedAt"]
    station.post("arrival-close", key, status=409)
    assert station.post("arrival-recheck", key)["arrived"] == 5
    assert station.post("arrival-close", key)["closed"]


def test_formal_arrivals_and_sheet_replace_scan_counts_once_and_reroutes_stop_delivery(db, monkeypatch):
    station = Station(db, monkeypatch)
    first, other = station.pair(1), station.pair(2)
    preview = first("scan-lookup", scanCode=CODE)["row"]
    assert not preview["r13"]
    first("scan-claim", **payload(preview, "confirm"))
    with transaction(db) as cur:
        stamp = dt.datetime.now(ZONE).replace(tzinfo=None)
        cur.execute("""INSERT INTO arrival_stat_runs(run_id,business_date,status,is_active,fingerprint,completed_at)
                       VALUES ('today',%s,'success',1,'3',%s)""", (stamp.date(), stamp + dt.timedelta(seconds=2)))
        cur.execute("""INSERT INTO arrival_stat_items(run_id,tracking_number,destination_station,
                       expected_quantity,arrived_quantity,delivery_method)
                       VALUES ('today',%s,%s,5,4,'派送')""", (NEW, STATION))
        publish_driver_sheet(cur, {NEW: dict(signClass="due", total=5, arrived=4)})
        board = desk.dashboard(cur)
        [published] = [r for r in board["rows"] if r["no"] == NEW]
        assert published["published"] and published["arrived"] == 4 and not published["claimable"]
        assert board["arrivalReports"][0]["arrived"] == 2
    row, = first("list")["rows"]
    assert row["version"] == 2 and row["arrivalReview"] and row["r13"] and row["arrived"] == 4
    assert not other("list")["rows"]
    with transaction(db) as cur:
        cur.execute("UPDATE arrival_stat_items SET expected_quantity=6 WHERE tracking_number=%s", (NEW,))
        [conflict] = [r for r in desk.dashboard(cur)["rows"] if r["no"] == NEW]
        assert conflict["outsideReview"] and not conflict["physicalConfirmed"]
    assert not first("list")["rows"]
    with transaction(db) as cur:
        cur.execute("UPDATE arrival_stat_items SET expected_quantity=5,arrived_quantity=5 WHERE tracking_number=%s", (NEW,))
        publish_driver_sheet(cur, {NEW: "pickup"})
    assert not first("list")["rows"]
    first("scan-lookup", 409, scanCode=CODE)
    first("print", 409, orders=[dict(no=NEW, version=2)], requestId="2"*32)
    with transaction(db) as cur:
        publish_driver_sheet(cur, {NEW: "due"})
        cur.execute("UPDATE arrival_stat_items SET destination_station='示例其他站' WHERE tracking_number=%s", (NEW,))
    assert not first("list")["rows"]
    first("scan-lookup", 409, scanCode=CODE)
    with transaction(db) as cur:
        cur.execute("UPDATE arrival_stat_items SET destination_station=%s WHERE tracking_number=%s", (STATION, NEW))
        cur.execute("UPDATE daily_sign_ledger SET r13_current=0,last_seen_r13_at=%s WHERE tracking_number=%s",
                    (stamp + dt.timedelta(seconds=1), NEW))
    assert not first("list")["rows"]
    first("scan-lookup", 409, scanCode=CODE)


def test_waiting_owner_can_refresh_full_count_and_late_devices_cannot_confirm(db, monkeypatch):
    station = Station(db, monkeypatch)
    driver = station.pair(1)
    initial = driver("scan-lookup", scanCode=CODE)["row"]
    driver("scan-claim", **payload(initial, "wait"))
    station.live["arrived"] = 5
    refreshed = driver("scan-lookup", scanCode=CODE)["row"]
    state = driver("scan-claim", **payload(refreshed, "claim"))
    [order] = [r for r in state["rows"] if r["no"] == NEW]
    assert order["arrived"] == order["total"] == 5 and order["version"] == 2 and not order["physicalConfirmed"]
    with transaction(db) as cur:
        assert not desk.dashboard(cur)["arrivalReports"]
        cur.execute("UPDATE driver_tasks SET claimed_day=%s WHERE tracking_number=%s",
                    (dt.datetime.now(ZONE).date()-dt.timedelta(days=1), NEW))
    driver("scan-lookup", 409, scanCode=CODE)
    driver("scan-claim", 409, **payload(refreshed, "claim"))
    assert not any(r["no"] == NEW for r in driver("list")["rows"])


def test_agent_error_expired_facts_and_wrong_bill_never_become_empty_arrivals():
    app = Mock()
    for response in (
        None, {"ok": False}, {"ok": False, "error_code": "DRIVER_SCAN", "error": "请核实签收"},
        {"ok": True, "data": facts(NO)}, {"ok": True, "data": dict(facts(), arrived=-1)},
        {"ok": True, "data": dict(facts(), arrived=True)},
        {"ok": True, "data": dict(facts(), checkedAt="2020-01-01T01:02:03+08:00")},
        {"ok": True, "data": dict(facts(), checkedAt="not a timestamp")},
    ):
        app._agent_request.return_value = response
        with pytest.raises(DriverError):
            service.read(app, "permit", NEW)


def test_device_revoked_during_live_read_cannot_create_claim_or_report(db, monkeypatch):
    station = Station(db, monkeypatch)
    driver = station.pair(1)
    preview = driver("scan-lookup", scanCode=CODE)["row"]

    def revoke():
        with transaction(db) as cur:
            desk.admin(cur, "revoke", {"driver": 1}, "desk", True)

    station.after = revoke
    driver("scan-claim", 401, **payload(preview, "confirm"))
    with transaction(db) as cur:
        cur.execute("SELECT COUNT(*) n FROM driver_tasks WHERE tracking_number=%s AND driver_id IS NOT NULL", (NEW,))
        assert cur.fetchone()["n"] == 0
        assert not desk.dashboard(cur)["arrivalReports"]


def test_physical_report_survives_print_retake_and_overnight_review_without_auto_sign(db, monkeypatch):
    from agent.driver_worker import finish, reserve
    from shared.driver_handover import settle_day

    def connect():
        return transaction(db)

    station = Station(db, monkeypatch)
    station.live = facts(arrived=None)
    driver = station.pair(1)
    with transaction(db) as cur:
        cur.execute("UPDATE driver_settings SET automatic=1")
    preview = driver("scan-lookup", scanCode=CODE)["row"]
    driver("scan-claim", **payload(preview, "confirm"))
    driver("print", orders=[dict(no=NEW, version=2)], requestId="9"*32)
    job = reserve(connect, "print")
    assert (job["tracking_number"], job["driver_id"], job["total"]) == (NEW, 1, 5)
    finish(connect, "print", job, dict(state="queued"))
    pid = "8"*32
    image = driver("proof", no=NEW, version=2, id=pid, sign=_paper(NEW), handover="本人入户")
    assert image["state"] == "review" and reserve(connect, "sign") is None
    station.post("retake", dict(no=NEW, version=2, proofId=pid, reason="请重拍签名"))
    row, = [r for r in driver("list")["rows"] if r["no"] == NEW]
    assert row["version"] == 3 and row["retakeReason"] == "请重拍签名"
    assert row["arrivalReview"] and ready_to_deliver(row)
    with transaction(db) as cur:
        cur.execute("UPDATE driver_tasks SET claimed_day=%s WHERE tracking_number=%s",
                    (dt.datetime.now(ZONE).date()-dt.timedelta(days=1), NEW))
    settle_day(connect)
    with transaction(db) as cur:
        board = desk.dashboard(cur)
        [report] = board["arrivalReports"]
        [task] = [r for r in board["rows"] if r["no"] == NEW]
        assert report["active"] and report["revision"] == 2
        assert task["handover"] == "delivered" and task["driverId"] == 1
    assert not any(r["no"] == NEW for r in driver("list")["rows"])
    driver("scan-lookup", 409, scanCode=CODE)


def test_agent_route_is_held_during_release_and_requires_a_fresh_bound_permit(db, monkeypatch):
    import main
    from unittest.mock import AsyncMock

    station = Station(db, monkeypatch)
    station.pair(1)
    monkeypatch.setattr(main, "_orchestration_connection", db)
    monkeypatch.setattr(main, "automation_project_policy_service", SimpleNamespace(direct_invocations=station))
    monkeypatch.setattr(main, "scheduler_release_hold_requested", lambda: True)
    with transaction(db) as cur:
        permit, number = service.prepare(cur, "scan-lookup", dict(scanCode=CODE), 1)
        assert number == NEW
    request = SimpleNamespace(json=AsyncMock(return_value=dict(permit=permit)))
    assert asyncio.run(main.driver_scan_lookup(request)).status_code == 503
    assert not station.calls
    monkeypatch.setattr(main, "scheduler_release_hold_requested", lambda: False)
    result = asyncio.run(main.driver_scan_lookup(request))
    assert result["ok"] and result["data"]["no"] == NEW and result["data"]["arrived"] == 2
    assert asyncio.run(main.driver_scan_lookup(request)).status_code == 409
    with transaction(db) as cur:
        expired, _ = service.prepare(cur, "scan-lookup", dict(scanCode=CODE), 1)
        cur.execute("UPDATE driver_scan_requests SET expires_at=UTC_TIMESTAMP()-INTERVAL 1 SECOND")
    request.json.return_value = dict(permit=expired)
    assert asyncio.run(main.driver_scan_lookup(request)).status_code == 409
    request.json.return_value = dict(scanCode=CODE)
    assert asyncio.run(main.driver_scan_lookup(request)).status_code == 409
    assert station.calls == [(NEW, False)]
