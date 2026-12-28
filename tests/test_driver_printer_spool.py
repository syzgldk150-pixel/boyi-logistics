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


def customer():
    with tms.browser() as app:
        return tms.spool_customer(app, [["ADD_PRINT_TEXT", ["客户联"]]], host=HOST, printer=QUEUE)


def test_mcp_customer_copy_still_selects_exactly_one_queue(office):
    _, calls = office
    assert customer()
    assert calls[-2:] == [["select", 1], ["print"]]


def test_invalid_queues_or_rejected_selection_do_not_print(office):
    options, calls = office
    for names in ([QUEUE + " (副本)"], [QUEUE, QUEUE], [], [QUEUE.upper()]):
        options.update(names=names)
        with pytest.raises(DriverError, match="未打印"):
            customer()
    options.update(names=[QUEUE, "其他"])
    for rejected in (False, None, 0, "false"):
        options.update(select=rejected)
        with pytest.raises(DriverError, match="未打印"):
            customer()
    options.update(select=True, chosen="其他")
    with pytest.raises(DriverError, match="未打印") as exc:
        customer()
    assert QUEUE not in str(exc.value)
    assert ["print"] not in calls


def test_failure_after_submit_is_unknown_and_never_retried(office):
    options, calls = office
    for error in (True, False):
        options.update(error=error, response=False)
        calls.clear()
        assert customer() is False
        assert calls.count(["print"]) == 1


def test_service_redirect_is_not_followed(monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    seen = []

    def redirect(route, **options):
        seen.append((route.request.url, options))
        return Mock(status=302)

    monkeypatch.setattr(pw.Route, "fetch", redirect)
    with pytest.raises(DriverError, match="门店打印服务"):
        customer()
    assert len(seen) == 1
    url, options = seen[0]
    assert url == f"http://{HOST}:8000/CLodopfuncs.js"
    assert options["max_redirects"] == options["max_retries"] == 0
