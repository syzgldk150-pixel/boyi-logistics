"""C-Lodop runs only as an in-memory page on an isolated Chromium, without printers or TMS."""

import json
from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from agent.tms_runtime import driver_delivery as tms
from shared.driver_dispatch import DriverError

HOST = "100.64.0.9"
QUEUE = r"\\sample-office\测试标签机"


@pytest.fixture
def office(monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    calls = []
    options = {"names": ["其他", QUEUE], "select": True, "response": True}
    real_add = pw.Page.add_script_tag

    def inject(page, *, url):
        assert url == f"http://{HOST}:8000/CLodopfuncs.js"
        page.on("console", lambda msg: calls.append(json.loads(msg.text)) if msg.text.startswith("[") else None)
        real_add(page, content="const cfg=" + json.dumps(options) + """;const output=(...a)=>console.log(JSON.stringify(a));
          const l={VERSION:"test", GET_PRINTER_COUNT:()=>cfg.names.length, GET_PRINTER_NAME:i=>cfg.names[i],
            SET_PRINTER_INDEX:i=>{output("select",i);l.PageData={printerindex:cfg.chosen??cfg.names[i]};return cfg.select},
            PRINT:()=>{output("print");if(cfg.error)throw Error("lost response");l.On_Return(1,cfg.response)}};
          for(const k of ["PRINT_INITA","SET_PRINT_PAGESIZE","ADD_PRINT_TEXT","SET_PRINT_STYLEA","ADD_PRINT_LINE"])
            l[k]=(...args)=>output(k,...args);
          function getCLodop(){return l}""")

    monkeypatch.setattr(pw.Page, "add_script_tag", inject)
    monkeypatch.setattr(pw.Route, "fetch", lambda *a, **kw: pytest.fail("unexpected network"))
    monkeypatch.setattr(tms, "session", lambda: pytest.fail("unexpected TMS session"))
    monkeypatch.setattr(tms.labels, "ronghui_record_print", lambda *a, **kw: pytest.fail("unexpected TMS record"))
    with tms.browser() as app:
        monkeypatch.setattr(tms, "browser", lambda **kw: nullcontext(app))
        yield options, calls
        assert not app.contexts


def test_detect_and_one_fixed_test_page(office):
    options, calls = office
    assert tms.printer_names(HOST) == options["names"]
    assert calls == []
    assert tms.test_printer(HOST, QUEUE)["state"] == "queued"
    assert calls[-2:] == [["select", 1], ["print"]]
    assert [c[0] for c in calls].count("print") == 1
    assert any(c[0] == "ADD_PRINT_TEXT" and "测试页" in c[-1] for c in calls)
    assert not any("BARCODE" in c[0] for c in calls)


def test_invalid_queues_or_rejected_selection_do_not_print(office):
    options, calls = office
    for names in ([QUEUE + " (副本)"], [QUEUE, QUEUE], [], [QUEUE.upper()]):
        options.update(names=names)
        assert tms.printer_names(HOST) == names
        with pytest.raises(DriverError, match="未打印"):
            tms.test_printer(HOST, QUEUE)
    options.update(names=[QUEUE, "其他"])
    for rejected in (False, None, 0, "false"):
        options.update(select=rejected)
        with pytest.raises(DriverError, match="未打印"):
            tms.test_printer(HOST, QUEUE)
    options.update(select=True, chosen="其他")
    with pytest.raises(DriverError, match="未打印") as exc:
        tms.test_printer(HOST, QUEUE)
    assert QUEUE not in str(exc.value)
    assert ["print"] not in calls


def test_failure_after_submit_is_unknown_and_never_retried(office):
    options, calls = office
    for error in (True, False):
        options.update(error=error, response=False)
        calls.clear()
        assert tms.test_printer(HOST, QUEUE)["state"] == "unknown"
        assert calls.count(["print"]) == 1


def test_bad_settings_never_launch_a_browser_or_use_default_queue(monkeypatch):
    monkeypatch.setenv("BOYI_DRIVER_PRINT_HOST", HOST)
    monkeypatch.setattr(tms, "browser", lambda **kw: pytest.fail("invalid address reached browser"))
    monkeypatch.setattr(tms, "session", lambda: pytest.fail("invalid settings reached TMS"))
    for host in ["127.0.0.1", "100.128.0.1", "100.64.0.1:80", "localhost", "http://100.64.0.1", ""]:
        with pytest.raises(DriverError):
            tms.printer_names(host)
        with pytest.raises(DriverError):
            tms.test_printer(host, QUEUE)
    with pytest.raises(DriverError):
        tms.print_one("SYNTHETIC", host=HOST)
    with pytest.raises(DriverError):
        tms.print_one("SYNTHETIC", printer=QUEUE)


def test_service_redirect_is_not_followed(monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    seen = []

    def redirect(route, **options):
        seen.append((route.request.url, options))
        return Mock(status=302)

    monkeypatch.setattr(pw.Route, "fetch", redirect)
    with pytest.raises(DriverError, match="门店打印服务"):
        tms.printer_names(HOST)
    assert len(seen) == 1
    url, options = seen[0]
    assert url == f"http://{HOST}:8000/CLodopfuncs.js"
    assert options["max_redirects"] == options["max_retries"] == 0


def test_real_slip_uses_current_settings_and_only_records_confirmed_prints(monkeypatch, office):
    from agent import driver_printer_settings as settings

    options, calls = office
    monkeypatch.setenv("BOYI_DRIVER_PRINT_HOST", "100.64.0.3")
    monkeypatch.setattr(settings, "read_settings", lambda: {"host": HOST, "printer": QUEUE})
    monkeypatch.setattr(tms, "session", lambda: ("fake", "test"))
    monkeypatch.setattr(tms, "query", lambda *_: {"signed": False, "hold": False})
    monkeypatch.setattr(tms.labels, "_ronghui_print_page", lambda *_: {"html": "example"})
    monkeypatch.setattr(tms.labels, "_ronghui_row", lambda *_: {})
    monkeypatch.setattr(tms, "delivery_calls", lambda *_: [["ADD_PRINT_TEXT", ["模拟签收联"]]])
    record = Mock(return_value={"verified": True})
    monkeypatch.setattr(tms.labels, "ronghui_record_print", record)
    assert tms.print_one("SYNTHETIC")["state"] == "queued"
    assert calls == [["ADD_PRINT_TEXT", "模拟签收联"], ["select", 1], ["print"]]
    options.update(error=True)
    assert tms.print_one("SYNTHETIC")["state"] == "unknown"
    record.assert_called_once_with("test", "SYNTHETIC", timeout_sec=12)
    monkeypatch.setattr(settings, "read_settings", lambda: {"host": "", "printer": QUEUE})
    with pytest.raises(DriverError, match="未配置"):
        tms.print_one("SYNTHETIC")
    assert calls.count(["print"]) == 2
