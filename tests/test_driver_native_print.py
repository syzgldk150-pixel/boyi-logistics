"""Exercise printQS and a synthetic socket/RAW queue. No station, TMS or real paper."""

import base64
import io
import socket
import sqlite3
import struct
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import zxingcpp
from PIL import Image, ImageFont

from agent import driver_native_print as native
from agent import driver_printer_settings
from agent.tms_runtime import driver_delivery as tms
from devices.driver.native_print import renderer, station
from shared import driver_print_wire as wire
from shared.driver_dispatch import DriverError

HOST = "100.64.0.9"
QUEUE = r"\\sample-office\测试标签机"
JOB = "1" * 32
NO = "TEST00000001"


def test_original_function_is_pinned_and_only_draws_own_signature_copy(monkeypatch):
    script = """function printQS(row,title,p) {
      p.NEWPAGE();
      p.ADD_PRINT_TEXT(3,200,60,22,title);
      p.ADD_PRINT_BARCODE(165,20,120,24,"128A",row.BILL_CODE);
    }"""
    html = script + "function printKH(){}"
    monkeypatch.setattr(tms, "COPY_HASH", tms.digest(script))
    monkeypatch.setattr(tms.labels, "ronghui_print_code", Mock())
    monkeypatch.setattr(tms.labels, "ronghui_label_data", lambda row, now: row)
    calls = tms.delivery_calls(html, {"BILL_CODE": NO}, NO)
    assert calls[1:5] == [
        ["SET_PRINT_PAGESIZE", renderer.PAGE], ["NEWPAGE", []],
        ["ADD_PRINT_TEXT", [3, 200, 60, 22, "签收联"]],
        ["ADD_PRINT_BARCODE", [165, 20, 120, 24, "128A", NO]],
    ]
    with pytest.raises(DriverError, match="模板已变化"):
        tms.delivery_calls(html.replace("128A", "128B"), {"BILL_CODE": NO}, NO)
    with pytest.raises(DriverError, match="单号不符"):
        tms.delivery_calls(html, {"BILL_CODE": NO}, "OTHER")


def artwork(kind="128A", code=NO):
    qr = Image.fromarray(zxingcpp.write_barcode(zxingcpp.BarcodeFormat.QRCode, "sample", width=200, height=200))
    buf = io.BytesIO()
    qr.save(buf, "JPEG")
    uri = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    calls = [
        ["PRINT_INITA", ["0mm", "0mm", "80mm", "100mm", "print"]],
        ["SET_PRINT_PAGESIZE", renderer.PAGE], ["NEWPAGE", []],
    ]
    for top, text in [(3, "签收联"), (25, code), (193, code)]:
        calls += [
            ["ADD_PRINT_TEXT", [top, 10, 160, 14, text]],
            ["SET_PRINT_STYLEA", [0, "FontName", "黑体"]],
            ["SET_PRINT_STYLEA", [0, "FontSize", 7]],
            ["SET_PRINT_STYLEA", [0, "Bold", 0]],
        ]
    return calls + [
        ["ADD_PRINT_LINE", [66, 0, 66, 281, 0, 1]],
        ["ADD_PRINT_BARCODE", [165, 20, 120, 24, kind, code]],
        ["SET_PRINT_STYLEA", [0, "ShowBarText", 0]],
        ["ADD_PRINT_IMAGE", [212, 210, 60, 60, uri]],
        ["SET_PRINT_STYLEA", [0, "Stretch", 1]],
        ["SET_PREVIEW_WINDOW", [1, 2, 0, 550, 800, ""]],
    ]


@pytest.fixture
def font(monkeypatch):
    monkeypatch.setattr(renderer, "_font", lambda path, size: ImageFont.load_default(size=size))


@pytest.mark.parametrize("kind,code", [("128A", NO), ("128Auto", "HR0000000012")])
def test_75_by_90_one_page_decodes_codes_and_rejects_unexpected_layout(font, kind, code):
    calls = artwork(kind, code)
    bitmap = renderer.render(calls, None)
    raw = renderer.tspl(bitmap)
    assert bitmap.size == (886, 1063)
    head = b"SIZE 75 mm,90 mm\r\nDIRECTION 1,0\r\nREFERENCE 0,0\r\nCLS\r\nBITMAP 0,0,111,1063,0,"
    assert raw.startswith(head) and raw[len(head) + 111 * 1063:] == b"\r\nPRINT 1,1\r\n"
    for wrong in ("客户联", "X" * 200):
        calls[3][1][4] = wrong
        with pytest.raises(ValueError):
            renderer.render(calls, None)
    with pytest.raises(ValueError):
        renderer.render(artwork()[:-1] + [["PRINT", []], calls[-1]], None)


def queue():
    api = Mock(PRINTER_ENUM_LOCAL=1, PRINTER_ENUM_CONNECTIONS=2)
    mode = SimpleNamespace(PrintQuality=300, YResolution=300)
    info = dict(pDriverName=station.DRIVER, pDevMode=mode, pPrinterName=QUEUE, pDatatype="RAW", Status=0)
    api.EnumPrinters.return_value = [info]
    api.GetPrinter.return_value = info
    api.OpenPrinter.return_value = 77
    api.StartDocPrinter.return_value = 123
    api.WritePrinter.side_effect = lambda handle, raw: len(raw)
    return api


def packet():
    return dict(v=wire.VERSION, op="test", printer=QUEUE, job=JOB, expires=int(time.time()) + wire.TIMEOUT)


@pytest.mark.parametrize("failure", [None, "partial", "lost"])
def test_one_raw_document_even_after_an_uncertain_result_and_restart(tmp_path, font, failure):
    api = queue()
    if failure == "partial":
        api.WritePrinter.side_effect = lambda *_: 1
    if failure == "lost":
        api.EndDocPrinter.side_effect = OSError()
    request = dict(packet(), op="delivery", calls=artwork())
    for index in range(2):
        ledger = sqlite3.connect(tmp_path / "seen.db")
        service = station.Station(station.Spooler(api), None, ledger)
        reply = service.handle(request)
        ledger.close()
        assert reply == dict(v=wire.VERSION, job=JOB, state="unknown" if index or failure else "queued")
    api.StartDocPrinter.assert_called_once_with(77, 1, ("博益派送", None, "RAW"))
    api.WritePrinter.assert_called_once()
    assert api.AbortPrinter.call_count == bool(failure)
    api.ClosePrinter.assert_called_once()
    assert NO.encode() not in (tmp_path / "seen.db").read_bytes()


def test_exact_device_only_and_no_print_from_detection_or_invalid_requests(font):
    api = queue()
    service = station.Station(station.Spooler(api), None, sqlite3.connect(":memory:"))
    assert service.handle(dict(v=wire.VERSION, job=JOB, op="list"))["printers"] == [QUEUE]
    for invalid in [dict(expires=0), dict(printer="other"), dict(raw="PRINT 2"), dict(op="test", calls=[])]:
        assert service.handle(dict(packet(), **invalid))["state"] == "rejected"
    assert service.handle(dict(packet(), op="delivery", calls=[]))["state"] == "layout_error"
    info = api.GetPrinter.return_value
    api.EnumPrinters.return_value = [info, info]
    assert service.handle(packet())["state"] == "rejected"
    api.EnumPrinters.return_value = [info]
    for wrong in [dict(pDriverName="other"), dict(pDatatype="EMF"), dict(Status=128),
                  dict(pDevMode=SimpleNamespace(PrintQuality=203, YResolution=203))]:
        api.GetPrinter.return_value = dict(info, **wrong)
        assert service.handle(packet())["state"] == "rejected"
    api.StartDocPrinter.assert_not_called()
    api.GetPrinter.return_value = info
    assert service.handle(packet())["state"] == "queued"
    api.WritePrinter.assert_called_once()


@pytest.mark.parametrize("state", ["queued", "lost", "other-job", "rejected", "layout_error"])
def test_one_bounded_station_request_no_replay(monkeypatch, state):
    client, server = socket.socketpair()
    connect = Mock(return_value=client)
    monkeypatch.setattr(native.socket, "create_connection", connect)
    with server:
        if state == "lost":
            server.shutdown(socket.SHUT_WR)
        else:
            wire.send(server, dict(v=1, job=JOB if state != "other-job" else "2" * 32, state=state))
        if state in {"rejected", "layout_error"}:
            with pytest.raises(DriverError):
                native.test_printer(HOST, QUEUE, JOB)
        else:
            result = native.test_printer(HOST, QUEUE, JOB)
            assert result["state"] == ("queued" if state == "queued" else "unknown")
        request = wire.receive(server)
        assert request["job"] == JOB and request["printer"] == QUEUE and request["op"] == "test"
        assert "calls" not in request
    connect.assert_called_once_with((HOST, wire.PORT), timeout=3)


def test_bad_hosts_and_oversized_frames(monkeypatch):
    connect = Mock(side_effect=OSError())
    monkeypatch.setattr(native.socket, "create_connection", connect)
    for host in ["127.0.0.1", "100.128.0.1", "100.64.0.1:80", "localhost", "http://100.64.0.1", ""]:
        with pytest.raises(DriverError):
            native.printer_names(host)
        with pytest.raises(ValueError):
            station.tailnet_ip(host)
    connect.assert_not_called()
    with pytest.raises(DriverError, match="无法连接"):
        native.test_printer(HOST, QUEUE, JOB)
    client, server = socket.socketpair()
    with client, server:
        client.sendall(struct.pack("!I", wire.LIMIT + 1))
        with pytest.raises(ValueError):
            wire.receive(server)


@pytest.mark.parametrize("queued,logged", [(False, False), (True, False), (True, True)])
def test_log_only_after_queue_receipt_and_keep_receipt_on_log_failure(monkeypatch, queued, logged):
    session = Mock()
    page = {"html": "fixture"}
    accepted = Mock()
    monkeypatch.setattr(driver_printer_settings, "read_settings", lambda: {"host": HOST, "printer": QUEUE})
    monkeypatch.setattr(tms, "session", lambda: (session, "test"))
    monkeypatch.setattr(tms, "query", lambda *_: {"signed": False, "hold": False})
    monkeypatch.setattr(tms.labels, "_ronghui_print_page", lambda *_: page)
    monkeypatch.setattr(tms.labels, "_ronghui_row", lambda *_: {})
    monkeypatch.setattr(tms, "delivery_calls", lambda *_: [["ADD_PRINT_TEXT", ["模拟签收联"]]])
    monkeypatch.setattr(tms, "browser", lambda: pytest.fail("unexpected browser"))
    spool = Mock(return_value=queued)
    monkeypatch.setattr(native, "spool", spool)

    def log(*args, **kwargs):
        accepted.assert_called_once()
        if not logged:
            raise TimeoutError()
        return {"verified": True}

    record = Mock(side_effect=log)
    monkeypatch.setattr(tms.labels, "record_on_print_page", record)
    result = tms.print_one(NO, job=JOB, accepted=accepted)
    spool.assert_called_once_with(HOST, QUEUE, [["ADD_PRINT_TEXT", ["模拟签收联"]]], JOB)
    assert result["state"] == ("queued" if queued else "unknown")
    assert result["verified"] is logged
    assert record.call_count == accepted.call_count == int(queued)
    if queued:
        record.assert_called_once_with(session, page, NO, timeout_sec=12)
    session.close.assert_called_once()
