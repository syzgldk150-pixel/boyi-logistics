"""Run the signing form's real JavaScript against an offline MiniUI page and roster."""

from pathlib import Path

import pytest

from agent.tms_runtime import driver_delivery as tms
from shared.driver_dispatch import DriverError

NO = "R00000006832"
ADMIN = "邵阳大祥S站(管理员)"
ROSTER = "/dataQuery/findPageByCallId?id=FIND_TEST&OWNER_SITE_CODE=42"
EMPLOYEE = {"EMPLOYEE_NAME": ADMIN, "EMPLOYEE_CODE": "A123", "OWNER_SITE_CODE": "42"}


@pytest.fixture(scope="module")
def chromium():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as runtime:
        if not Path(runtime.chromium.executable_path).is_file():
            pytest.skip("Chromium needed for offline signing form")
        browser = runtime.chromium.launch()
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def form(chromium):
    context = chromium.new_context(offline=True, service_workers="block")
    page = context.new_page()
    page.set_default_timeout(2000)
    payload = {"success": True, "result": {"total": 1, "data": [EMPLOYEE]}}
    calls = []

    def offline(route):
        req = route.request
        if req.url == tms.TMS + "/" and req.method == "GET" and req.is_navigation_request():
            route.fulfill(content_type="text/html", body="<!doctype html><meta charset=utf-8>")
            return
        calls.append((req.method, req.url))
        if req.url == tms.TMS + ROSTER and req.method == "POST":
            route.fulfill(json=payload)
        else:
            route.abort()

    context.route("**/*", offline)
    try:
        page.goto(tms.TMS + "/")
        page.evaluate(
            """([site, admin, url]) => {
                window.user = {loginSiteName: site, loginSiteCode: '42', loginEmpName: admin, loginEmpCode: 'A123'};
                window.$Z = {user: {getUserInfo: () => window.user}};
                const control = (value = '', text = '') => ({
                    getValue: () => value, setValue: v => {value = v},
                    getText: () => text, setText: t => {text = t}
                });
                window.needsReceipt = 0;
                window.controls = {
                    BILL_CODE: {...control(), doValueChanged: () => {window.RETURNBILL = window.needsReceipt}},
                    DISPATCH_NAME_CODE: {...control('A123', admin), url},
                    SIGN_MAN: control(), SIGN_VENUE: control(), STATE_NAME: control('签收'),
                    datagrid: {getData: () => []}
                };
                window.mini = {get: id => controls[id]};
            }""",
            [tms.STATION, ADMIN, ROSTER],
        )
        yield page, payload, calls
        assert all(call == ("POST", tms.TMS + ROSTER) for call in calls)
    finally:
        context.close()


@pytest.mark.parametrize("need", [False, True])
def test_signature_uses_unique_station_admin(form, need):
    page, payload, calls = form
    if need:
        payload.update(payload.pop("result"))
        page.evaluate("window.needsReceipt = 1")
    assert tms._prepare_signature(page, NO, need) == "A123"
    assert calls == [("POST", tms.TMS + ROSTER)]
    assert page.evaluate("""() => [
        controls.BILL_CODE.getValue(), controls.DISPATCH_NAME_CODE.getValue(), controls.DISPATCH_NAME_CODE.getText(),
        controls.SIGN_MAN.getValue(), controls.SIGN_VENUE.getValue(), controls.STATE_NAME.getValue()
    ]""") == [NO, "A123", ADMIN, "本人", "送货入户", "签收"]


@pytest.mark.parametrize(
    "rows,total",
    [
        ([EMPLOYEE, dict(EMPLOYEE, EMPLOYEE_CODE="B456")], 2),
        ([dict(EMPLOYEE, EMPLOYEE_CODE="B456")], 1),
        ([dict(EMPLOYEE, EMPLOYEE_NAME="其他员工")], 1),
        ([EMPLOYEE], 2),
    ],
    ids=["duplicate-name", "wrong-employee-code", "wrong-name", "incomplete-roster"],
)
def test_signature_rejects_unverified_employee(form, rows, total):
    page, payload, calls = form
    payload["result"].update(data=rows, total=total)
    with pytest.raises(DriverError):
        tms._prepare_signature(page, NO, False)
    assert calls == [("POST", tms.TMS + ROSTER)]


@pytest.mark.parametrize("failure", ["query-failed", "wrong-sign-state"])
def test_signature_rejects_failed_query_or_non_signature_state(form, failure):
    page, payload, calls = form
    if failure == "query-failed":
        payload["success"] = False
    else:
        page.evaluate("controls.STATE_NAME.setValue('拒收')")
    with pytest.raises(DriverError):
        tms._prepare_signature(page, NO, False)
    assert calls == [("POST", tms.TMS + ROSTER)]


@pytest.mark.parametrize(
    "change",
    [
        "user.loginSiteName = '其他站'",
        "user.loginSiteCode = '43'",
        "user.loginEmpName = '其他员工'",
        "window.needsReceipt = 1",
        "controls.DISPATCH_NAME_CODE.url += '&OWNER_SITE_CODE=43'",
        "controls.DISPATCH_NAME_CODE.url = 'https://other.invalid' + controls.DISPATCH_NAME_CODE.url",
    ],
    ids=["wrong-site", "wrong-site-code", "wrong-user", "receipt-changed", "duplicate-site-code", "cross-origin"],
)
def test_signature_rejects_form_changes_before_fetch(form, change):
    page, _, calls = form
    page.evaluate(change)
    with pytest.raises(DriverError):
        tms._prepare_signature(page, NO, False)
    assert not calls
