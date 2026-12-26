"""Read Ronghui's delivery copy and restrict printing to the office's existing C-Lodop."""

import datetime as dt
import io
import re
import shutil
import unicodedata
from contextlib import contextmanager
from decimal import Decimal
from urllib.parse import unquote_plus, urlparse

from agent.tms_runtime import platform_waybill_print as labels
from agent.tms_runtime.scripts import query_waybill_detail as detail
from agent.tms_runtime.scripts import ronghui_tms_tracking as tracking
from agent.tms_runtime.scripts import receipts_sync
from agent.tms_runtime.waybill_photos import (
    RONGHUI_SIGN_PIC_CALL_ID,
    RONGHUI_SIGN_PIC_TYPE,
    _ronghui_headers,
    _ronghui_sign_url,
)
from shared.driver_dispatch import (
    DriverError,
    RECEIPT_CHANGED,
    RECEIPT_REQUIREMENT_REVIEW,
    STATION,
    ZONE,
    check,
    dial_numbers,
    digest,
    driver_cod,
    numeric_text,
    proof_identity,
    read_proof_codes,
    receipt_code,
)
from shared.driver_printer import DEFAULT_PRINTER, default_printer, validate_host, validate_printer
from shared.finance.delivery_bills import SETTLEMENT_ACCOUNT_ID
from shared.ronghui_customer_problem_fields import normalize_problem_rows

# Exact sections reviewed on the station's pages, including the original static artwork.
COPY_HASH = "d0281b3ece107566d505dd53f02ede6083014fa90cb46749278795f67b664efa"
UPLOAD_HASH = "b09d2cf566eb338297cb8ebb42f8c6432793e50871ee5a6221336d99b84a8a5d"
TMS = labels.RONGHUI_ORIGIN
SIGN_DISPATCHER = f"{STATION}(管理员)"


def session():
    profile = labels._session_profile("ronghui", SETTLEMENT_ACCOUNT_ID)
    return labels._ronghui_session(profile), profile


def sender_contacts(source, scans):
    """Use only pairs naming this waybill's origin. A transit scan can name two different sites."""
    info = tracking._normalize_api_detail_row(source, source["BILL_CODE"])
    site = info["sender_site"]

    def phones_for(name):
        if not name:
            return []
        return dial_numbers(
            *(
                scan.get(field + "_PHONE")
                for scan in scans
                for field in ("SCAN_SITE", "PRE_OR_NEXT_STATION")
                if str(scan.get(field) or "").strip() == name
            )
        )

    return dict(
        sender=info["sender_name"],
        senderPhones=dial_numbers(info["sender_phone"]),
        senderSite=site,
        senderSitePhones=phones_for(site),
        officePhones=phones_for(STATION),
    )


# The Ronghui main-route endpoint accepts five comma-separated waybills per request.
ROUTE_BATCH_SIZE = 5


def _main_scans(scans, no):
    own = [r for r in scans if r.get("BILL_CODE") == no]
    if any(not isinstance(r.get("SCAN_TYPE"), str) or not r["SCAN_TYPE"].strip() for r in own):
        return []
    return own


def _sign_facts(scans):
    status = detail._sign_status_fields(scans)
    facts = {"signed": status["is_signed"]}
    # An exceptional signature must never satisfy the normal proof/settlement path.
    exceptional = [r for r in scans if str(r.get("SCAN_TYPE") or "").strip() == "异常签收"]
    if exceptional:
        last = max(exceptional, key=lambda r: str(r.get("SCAN_DATE") or ""))
        facts["abnormal_sign"] = {
            "at": str(last.get("SCAN_DATE") or ""),
            "site": str(last.get("SCAN_SITE") or ""),
            "reason": str(last.get("EXCEPTION_TYPE") or ""),
        }
    if facts["signed"] and status["actual_sign_time"]:
        try:
            stamp = dt.datetime.fromisoformat(status["actual_sign_time"].replace("Z", "+00:00"))
        except ValueError:
            return facts
        if stamp.tzinfo:
            stamp = stamp.astimezone(ZONE)
        facts["signed_day"] = stamp.date().isoformat()
    return facts


def sign_statuses(s, numbers):
    """Only exact main scans count. A missing or malformed route stays unresolved."""
    check(0 < len(numbers) <= ROUTE_BATCH_SIZE, "签收查询批次不符")
    scans = tracking.fetch_main_route_rows(s, ",".join(numbers), tracking_url=TMS + "/widget/home")
    result = {}
    for no in numbers:
        own = _main_scans(scans, no)
        if own:
            result[no] = _sign_facts(own)
    return result


def problem_lists(s, numbers):
    """The problem tab in 快件跟踪 uses the tracking page's headers, not the registration page."""
    check(0 < len(numbers) <= ROUTE_BATCH_SIZE and len(set(numbers)) == len(numbers), "问题件查询批次不符")
    result = {no: [] for no in numbers}
    response = s.post(
        TMS + "/dataQuery/findAllByCallId?id=FIND_PROBLEM_BY_CODE",
        data={"BILL_CODE": ",".join(numbers)},
        headers=tracking._tracking_page_headers(tracking.resolve_tracking_page_url(s)),
        allow_redirects=False,
        timeout=12,
    )
    response.raise_for_status()
    rows = response.json()
    check(isinstance(rows, list) and all(isinstance(r, dict) for r in rows), "问题件列表读取失败")
    seen = {}
    for item in normalize_problem_rows(
        "ronghui", rows, account_id=SETTLEMENT_ACCOUNT_ID, account_label="", source_direction="tracking"
    ):
        no, uid, raw = item["waybill_no"], item["external_id"], item["raw"]
        check(no in result and uid and item["problem_type"] and item["created_at"], "问题件单号或登记信息待核")
        if uid in seen:
            check(seen[uid] == raw, "问题件登记信息不一致")
            continue
        seen[uid] = raw
        fields = {
            "noticeSite": "SEND_SITE",
            "registrar": "REGISTER_MAN",
            "title": "PROBLEM_TITLE",
            "category": "OWNER_PROBELM_TYPE",
            "reply": "REVERSION",
            "replier": "REVERSION_MAN",
            "replyStatus": "REVERSION_STR",
            "result": "DEAL_RESULT",
            "remark": "REMARK",
            "viewed": "BL_SEE_STR",
            "picture": "WN_PIC",
        }
        record = {key: str(raw[field]).strip() for key, field in fields.items() if raw.get(field) is not None}
        record.update(
            type=item["problem_type"],
            reason=item["problem_text"],
            site=item["registered_site"],
            registered=item["created_at"],
            replied=item["updated_at"],
            status=str(
                raw.get("BL_CHECKOK_STR") or {"0": "未处理完毕", "1": "已处理完毕"}.get(str(raw.get("BL_CHECKOK")), "")
            ),
        )
        result[no].append(record)
    for entries in result.values():
        entries.sort(key=lambda entry: entry["registered"], reverse=True)
    return result


class OutsideDeliveryScope(DriverError):
    """A confirmed change still blocks printing, signature and problem uploads."""

    def __init__(self, destination, method):
        super().__init__("运单已改为自提" if method == "自提" else "运单已改派其他网点")
        self.destination = destination
        self.method = method


def _check_delivery_scope(source):
    destination, method = source.get("DESTINATION"), source.get("DISPATCH_MODE")
    if destination == STATION and method == "派送":
        return
    # Never infer a transfer from a masked value, placeholder or formatting change.
    message = "运单站点或派送方式待核"
    check(isinstance(destination, str) and method in ("派送", "自提"), message)
    name = "".join(unicodedata.normalize("NFKC", destination).split()).upper()
    check(
        re.search(r"[\u4e00-\u9fff]", name)
        and not re.search(r"[*?,、/]|未知|待定|待核|待确认|未指定|未分配|未设置|请选择|暂无|无数据|^无$", name)
        and (name != STATION.upper() or method == "自提"),
        message,
    )
    raise OutsideDeliveryScope(destination, method)


def _delivery_hold(source, *, strict_release):
    flag, status = source.get("WAITNOTIFY_SEND_TEXT"), source.get("WAITNOTIFY_SEND_STATUS_TEXT")
    if flag == "是" and status == "未放货":
        return True
    # MCP requires affirmative release evidence. The driver app uses the original hold flag.
    if strict_release and not (flag == "否" and "WAITNOTIFY_SEND_STATUS_TEXT" in source and status is None):
        return None
    return False


def query(s, no, *, strict_release=False):
    response = s.post(
        detail.DETAIL_URL,
        data={"billCode": no, "isView": "true"},
        headers=detail._build_headers(),
        allow_redirects=False,
        timeout=12,
    )
    response.raise_for_status()
    check(response.status_code == 200, "融辉运单详情查询失败，请人工核实")
    payload = response.json()
    try:
        source = detail._extract_row(payload, no)
    except ValueError as exc:
        raise DriverError("融辉运单详情查询失败，请人工核实") from exc
    check(source and len(payload["result"]["data"]) == 1 and source.get("BILL_CODE") == no, "融辉运单不唯一")
    # Only an unambiguous main bill can change the station's delivery list.
    check(payload.get("success", True) is True, "融辉运单详情查询失败，请人工核实")
    _check_delivery_scope(source)
    mapped = detail._map_row(source, no)
    scans = tracking.fetch_main_route_rows(s, no, tracking_url=TMS + "/widget/home")
    scans = _main_scans(scans, no)
    check(scans, "融辉主单轨迹待核")
    signature = _sign_facts(scans)
    receipt = (
        True
        if source.get("R_BILLCODE") or str(source.get("BL_INDENTURE")) == "1"
        else (False if str(source.get("BL_INDENTURE")) == "0" else None)
    )
    pay = source.get("TOPAYMENT")
    facts = dict(
        address=mapped["recipient_address"],
        recipient=mapped["recipient_name"],
        phone=mapped["recipient_phone"],
        **sender_contacts(source, scans),
        weight=mapped["settlement_weight"],
        goods=mapped["goods_name"],
        receipt=receipt,
        receiptCode=receipt_code(source.get("R_BILLCODE")),
        pay=str(pay) if pay is not None else None,
        **signature,
        quantity=source.get("PIECE_NUMBER"),
        hold=_delivery_hold(source, strict_release=strict_release),
    )
    # Keep the distinction between an omitted field and an explicit null during cache refresh.
    if "GOODS_PAYMENT" in source:
        facts["collect"] = source["GOODS_PAYMENT"]
    return facts


@contextmanager
def browser(*, timeout=15000):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        app = pw.chromium.launch(
            executable_path=shutil.which("chromium-browser") or shutil.which("chromium"), timeout=timeout
        )
        try:
            yield app
        finally:
            app.close()


def delivery_calls(app, html, row, no):
    # The authenticated document is never loaded into the printer browser. In an offline
    # context run only the reviewed, fingerprinted printQS drawing function.
    labels.ronghui_print_code(html)
    script = labels._segment(html, "function printQS(", "function printKH(")
    check(digest(script) == COPY_HASH, "融辉签收联模板已变化，需核对")
    data = labels.ronghui_label_data(row, dt.datetime.now(ZONE))
    check(data["BILL_CODE"] == no, "打印单号不符")
    page = app.new_page()
    try:
        page.context.set_offline(True)
        calls = page.evaluate(
            """d=>{const mini={get:()=>({getValue:()=>'0'})};
          const calls=[['PRINT_INITA',['0mm','0mm','80mm','100mm','print']],
                       ['SET_PRINT_PAGESIZE',[0,'75mm','90mm','CreateCustomPage']]];
          """
            + script
            + """
          printQS(d,'签收联',new Proxy({},{get:(_,name)=>(...args)=>calls.push([name,args])}));
          calls.push(['SET_PREVIEW_WINDOW',[1,2,0,550,800,'']]);return calls;}""",
            data,
        )
    finally:
        page.context.close()
    labels._check_calls(calls)
    check(
        any(k == "ADD_PRINT_TEXT" and args[-1] == "签收联" for k, args in calls)
        and any(k == "ADD_PRINT_BARCODE" and args[-1] == no for k, args in calls),
        "未核实签收联或主单条码",
    )
    return calls


_PRINTER_NAMES = r"""l=>{
  const count=l.GET_PRINTER_COUNT();
  if(!['number','string'].includes(typeof count)||!/^\d{1,4}$/.test(String(count))||Number(count)>1024)return null;
  return Array.from({length:Number(count)},(_,i)=>l.GET_PRINTER_NAME(i));
}"""


@contextmanager
def _office_page(app, host):
    """Use a fresh, unauthenticated context restricted to this C-Lodop host."""
    origin, socket = f"http://{host}:8000", f"ws://{host}:8000"
    policy = (
        "default-src 'none'; script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
        f"connect-src 'self' {socket}; img-src 'self' data:; base-uri 'none'; form-action 'none'"
    )

    def restrict(route):
        if route.request.url == origin + "/driver-view":
            route.fulfill(body="<html><body></body></html>", content_type="text/html",
                          headers={"Content-Security-Policy": policy})
        elif route.request.is_navigation_request() or not route.request.url.startswith(origin + "/"):
            route.abort()
        else:
            # Playwright's normal continue_ follows redirects without running the route check again.
            try:
                response = route.fetch(max_redirects=0, max_retries=0, timeout=5000)
            except Exception:
                route.abort()
                return
            if 300 <= response.status < 400:
                route.abort()
            else:
                route.fulfill(response=response)

    def websocket(ws):
        if ws.url.startswith(socket + "/"):
            ws.connect_to_server()
        else:
            ws.close()

    with app.new_context(service_workers="block", accept_downloads=False) as ctx:
        ctx.route("**/*", restrict)
        ctx.route_web_socket("**/*", websocket)
        page = ctx.new_page()
        page.set_default_timeout(5000)
        page.goto(origin + "/driver-view")
        page.add_script_tag(url=origin + "/CLodopfuncs.js")
        page.wait_for_function("()=>typeof getCLodop==='function' && getCLodop() && getCLodop().VERSION")
        yield page


_OFFLINE = "未能连接门店打印服务，请检查电脑地址、C-Lodop 和 8000 端口"


def printer_names(host):
    host = validate_host(host)
    try:
        with browser(timeout=5000) as app, _office_page(app, host) as page:
            names = page.evaluate(f"()=>({_PRINTER_NAMES})(getCLodop())")
    except Exception:
        raise DriverError(_OFFLINE) from None
    check(isinstance(names, list), "门店打印机列表读取失败，请检查 C-Lodop")
    return [validate_printer(name) for name in names]


def _target(host, printer):
    check(host, "门店打印服务未配置")
    return validate_host(host), validate_printer(printer)


def spool(app, calls, *, host=None, printer=None, wait_ms=15000):
    if host is None and printer is None:
        config = default_printer()
        host, printer = config["host"], config["printer"]
    host, printer = _target(host, printer)
    issued = False
    try:
        with _office_page(app, host) as page:
            selected = page.evaluate(
                """({calls,printer})=>{
                  const l=getCLodop(), names=(""" + _PRINTER_NAMES + """)(l);
                  if(!names||names.filter(n=>n===printer).length!==1)return false;
                  for(const [name,args] of calls)l[name](...args);
                  const index=names.indexOf(printer);
                  if(l.GET_PRINTER_NAME(index)!==printer)return false;
                  if(![true,1,'true','1'].includes(l.SET_PRINTER_INDEX(index)))return false;
                  const chosen=l.PageData?.printerindex;
                  return chosen===undefined||chosen===printer;
                }""",
                {"calls": calls, "printer": printer},
            )
            # A shared Windows queue can include the computer's address. Keep it out of driver history.
            label = f"「{DEFAULT_PRINTER}」" if printer == DEFAULT_PRINTER else "门店打印机"
            check(selected, f"未能选中唯一的{label}，未打印，请通知办公室检查打印设置")
            # Once PRINT might have run, losing the connection cannot prove a failed print.
            issued = True
            page.evaluate(
                """()=>{const l=getCLodop();l.On_Return=(_task,ok)=>{window.received=[true,1,'true','1'].includes(ok)};
                  l.PRINT()}"""
            )
            page.wait_for_function("()=>typeof window.received==='boolean'", timeout=wait_ms)
            return page.evaluate("()=>window.received")
    except DriverError:
        raise
    except Exception:
        if issued:
            return False
        raise DriverError(_OFFLINE) from None


def test_printer(host, printer):
    """One local test slip. No waybill, TMS session or print-counter mutation."""
    host, printer = _target(host, printer)
    calls = [
        ["PRINT_INITA", ["0mm", "0mm", "80mm", "100mm", "博益派送打印测试"]],
        ["SET_PRINT_PAGESIZE", [0, "75mm", "90mm", "CreateCustomPage"]],
        ["ADD_PRINT_TEXT", ["9mm", "6mm", "63mm", "9mm", "博益派送 · 门店打印测试"]],
        ["SET_PRINT_STYLEA", [0, "FontSize", 13]],
        ["ADD_PRINT_TEXT", ["23mm", "6mm", "63mm", "12mm", "测试页，不用于签收"]],
        ["ADD_PRINT_LINE", ["40mm", "6mm", "40mm", "68mm", 0, 1]],
    ]
    with browser(timeout=5000) as app:
        if spool(app, calls, host=host, printer=printer, wait_ms=8000):
            return {"state": "queued", "reason": "打印机已接收测试页，请检查出纸"}
    return {"state": "unknown", "reason": "未收到测试页打印确认，请先检查出纸，切勿重复打印"}


def print_one(no, *, host=None, printer=None):
    if host is None and printer is None:
        from agent.driver_printer_settings import read_settings

        config = read_settings()
        host, printer = config["host"], config["printer"]
    host, printer = _target(host, printer)
    s, profile = session()
    facts = query(s, no)
    check(not facts.get("abnormal_sign"), "融辉已有异常签收，请办公室核实，未打印")
    check(facts["signed"] is False and not facts["hold"], "已签收或尚未放货，未打印")
    page = labels._ronghui_print_page(s, 12)
    row = labels._ronghui_row(s, page, no, 12)
    with browser() as app:
        if not spool(app, delivery_calls(app, page["html"], row, no), host=host, printer=printer):
            return {"state": "unknown", "reason": "未收到打印确认，请检查出纸", "verified": False}
    try:
        recorded = labels.ronghui_record_print(profile, no, timeout_sec=12).get("verified") is True
    except Exception:
        recorded = False
    return {"state": "queued", "reason": "" if recorded else "打印机已接收，融辉打印次数待核", "verified": recorded}


def _has_picture(s, no, kind, expected=None):
    # A sender's earlier receipt attachment cannot prove a delivery receipt upload.
    matches = receipts_sync._fetch_ronghui_find_all(
        s,
        RONGHUI_SIGN_PIC_CALL_ID,
        data={"BILL_CODE": no, "PIC_TYPE": kind},
        headers=_ronghui_headers(),
        timeout_sec=12,
    )
    return any(
        row.get("BILL_CODE") == no
        and str(row.get("PIC_TYPE", kind)) == kind
        and (url := _ronghui_sign_url(row.get("SAVE_POS")))
        and (expected is None or url == expected)
        for row in matches
    )


def verify(no, want_receipt, *, sign_url=None, receipt_url=None):
    s, _ = session()
    facts = query(s, no)
    signed = bool(facts["signed"] and _has_picture(s, no, RONGHUI_SIGN_PIC_TYPE, sign_url))
    received = False
    if want_receipt or facts["receipt"]:
        try:
            received = _has_picture(s, no, receipts_sync._ronghui_process_pic_type("派方登记"), receipt_url)
        except Exception:
            # Keep the independently verified signature, leave the receipt for manual review.
            pass
    ok = signed and (not (want_receipt or facts["receipt"]) or received) and facts["receipt"] is not None
    reason = RECEIPT_REQUIREMENT_REVIEW if signed and facts["receipt"] is None else "请核对融辉轨迹、签收照和回单，未重提"
    return dict(
        state="signed" if ok else "unknown",
        signed=signed,
        **({"signed_day": facts["signed_day"]} if signed and facts.get("signed_day") else {}),
        received=received,
        verified=ok,
        reason="" if ok else reason,
    )


def _entry(s):
    response = s.get(labels.RONGHUI_MENU_URL, headers={"X-Requested-With": "XMLHttpRequest"}, timeout=10)
    matches = [
        n["url"]
        for n, path in labels._walk_menu(response.json()["result"]["data"])
        if path[-1] == "签收录入" and n.get("url")
    ]
    check(len(matches) == 1, "签收录入页面待核")
    url = labels.urljoin(TMS, matches[0])
    check(url.startswith(TMS + "/widget/home"), "签收页面来源不符")
    return url


def validate_photos(job, facts):
    """Re-read stored images, including jobs queued before receipt validation existed."""
    from PIL import Image

    def codes(kind):
        raw = job[kind + "_image"]
        check(raw and digest(raw) == job[kind + "_digest"], "签收照片校验失败，请人工复核")
        check(len(raw) <= 1024 * 1024, "照片超过融辉单张 1 MB 限制，请办公室核实")
        try:
            with Image.open(io.BytesIO(raw)) as image:
                return read_proof_codes(image.convert("L"))
        except (ValueError, OSError, Image.DecompressionBombError) as exc:
            raise DriverError("签收照片无法读取，请人工复核") from exc

    sign, receipt = proof_identity(
        job["tracking_number"],
        facts.get("receiptCode"),
        codes("sign"),
        codes("receipt") if job["receipt_image"] is not None else None,
    )
    check(sign and receipt, "无法确认签收单或回单与原运单一致，请人工复核")


def _check_existing_sign(s, no):
    # The original upload handler would delete an exceptional signature before adding a new one.
    try:
        response = s.post(
            receipts_sync.RONGHUI_FIND_ALL_URL,
            params={"id": "FIND_TAB_SIGN_CHECK_STATE"},
            data={"BILL_CODE": no},
            headers=_ronghui_headers(),
            timeout=12,
            allow_redirects=False,
        )
        result = response.json() if response.status_code == 200 else None
    except (ValueError, OSError) as exc:
        raise DriverError("融辉异常签收查询失败，请办公室核实") from exc
    check(isinstance(result, list), "融辉异常签收查询失败，请办公室核实")
    check(not result, "融辉已有异常签收记录，请办公室核实")


def _sign_page(s, url):
    """Load and validate the original page with the bound station session before executing it."""
    response = s.get(url, timeout=12, allow_redirects=False)
    check(response.status_code == 200, "融辉签收页面未加载，请人工核实")
    script = labels._segment(response.text, "function uploadMethod()", "function deleteRow(")
    check(digest(script) == UPLOAD_HASH, "融辉签收页已变化，需复核")
    return response.content


def _prepare_signature(page, no, need):
    """Ronghui records the site's dispatcher. The driver on the Boyi job stays unchanged."""
    page.wait_for_function("()=>window.mini && mini.get('BILL_CODE') && mini.get('datagrid')")
    page.evaluate("""no=>{const b=mini.get('BILL_CODE');b.setValue(no);b.doValueChanged()}""", no)
    check(
        page.evaluate(
            "()=>typeof RETURNBILL!=='undefined' && RETURNBILL!=null && RETURNBILL!=='' ? Number(RETURNBILL) : -1"
        ) == int(need),
        RECEIPT_CHANGED,
    )
    employee = page.evaluate(
        """async ([site,name])=>{
          const c=mini.get('DISPATCH_NAME_CODE'), user=window.$Z?.user?.getUserInfo();
          if(!c?.url || !user?.loginSiteCode || user.loginSiteName!==site ||
             user.loginEmpName!==name || !user.loginEmpCode) return null;
          const url=new URL(c.url,location.href);
          if(url.origin!==location.origin || url.pathname!=='/dataQuery/findPageByCallId' ||
             !url.searchParams.get('id') || url.searchParams.getAll('OWNER_SITE_CODE').length!==1 ||
             url.searchParams.get('OWNER_SITE_CODE')!==String(user.loginSiteCode)) return null;
          const res=await fetch(url.href,{method:'POST',redirect:'error',
            headers:{'Content-Type':'application/x-www-form-urlencoded'},body:'pageIndex=0&pageSize=500'});
          if(!res.ok) return null;
          const json=await res.json(),rows=json.data??json.result?.data;
          if(json.success===false || !Array.isArray(rows) || Number(json.total??json.result?.total)!==rows.length)
            return null;
          const matches=rows.filter(r=>r?.EMPLOYEE_NAME===name);
          if(matches.length!==1 || !matches[0].EMPLOYEE_CODE ||
             String(matches[0].EMPLOYEE_CODE)!==String(user.loginEmpCode)) return null;
          const code=String(matches[0].EMPLOYEE_CODE);
          c.setValue(code);c.setText(name);
          mini.get('SIGN_MAN').setValue('本人');mini.get('SIGN_VENUE').setValue('送货入户');
          return mini.get('STATE_NAME').getValue()==='签收' && c.getText()===name &&
            String(c.getValue())===code ? code : null;
        }""",
        [STATION, SIGN_DISPATCHER],
    )
    check(employee, "请核对融辉大祥S站管理员、派件员名单及签收条件")
    return employee


def submit(job, *, strict_release=False):
    """One normal, explicitly confirmed doorstep delivery. Never remove an existing scan."""
    no = job["tracking_number"]
    s, _ = session()
    facts = query(s, no, strict_release=True) if strict_release else query(s, no)
    need = job["receipt_image"] is not None
    pay, cod = numeric_text(facts["pay"]), driver_cod(facts)
    if strict_release:
        quantity, total = facts.get("quantity"), job.get("total")
        check(
            facts.get("hold") is False
            and type(total) is int and total > 0
            and type(quantity) in (int, str) and str(quantity) == str(total),
            "签收条件变化，放货状态或件数待核实",
        )
    check(
        facts["signed"] is False
        and not facts.get("abnormal_sign")
        and not facts["hold"]
        and facts["receipt"] is need
        and pay is not None
        and Decimal(pay).is_zero()
        and cod is not None
        and Decimal(cod).is_zero()
        and int(facts["quantity"]) == job["total"],
        "签收条件变化或有代收款，请人工复核",
    )
    validate_photos(job, facts)
    _check_existing_sign(s, no)
    url = _entry(s)
    html = _sign_page(s, url)
    with browser() as app:
        ctx = app.new_context(service_workers="block")
        ctx.add_cookies(
            [
                {"name": c.name, "value": c.value, "url": TMS}
                for c in s.cookies
                if c.domain.lstrip(".") in ("tms.ronghuiwl.com", "ronghuiwl.com")
            ]
        )
        page = ctx.new_page()
        page.set_default_timeout(12000)
        allowed = []
        uploads = []
        blocked = False

        def guard(route):
            nonlocal blocked
            req = route.request
            path = urlparse(req.url).path
            if not req.url.startswith(TMS + "/"):
                route.abort()
                return
            if req.method == "GET" and req.url == url and req.is_navigation_request():
                route.fulfill(body=html, content_type="text/html; charset=UTF-8")
            elif req.method == "GET" and path.endswith(
                (".js", ".css", ".woff", ".woff2", ".png", ".gif", ".jpg", ".ico", ".svg", ".ttf")
            ):
                route.continue_()
            elif path.startswith("/dataQuery/") and req.method in ("GET", "POST"):
                route.continue_()
            elif path == "/file/upload" and req.method == "POST" and uploads:
                uploads.pop()
                route.continue_()
            elif path == "/dataOperation/saveTables" and req.method == "POST":
                body = unquote_plus(req.post_data or "")
                keys = re.findall(r'"operationKey"\s*:\s*"([^"]+)"', body)
                codes = re.findall(r'"BILL_CODE"\s*:\s*"([^"]+)"', body)
                if blocked or not allowed or keys != [allowed[0]] or codes != [no] or "TAB_SIGN_DEL" in body:
                    # Once a delete, another bill or an unexpected operation is attempted, reject the entire sequence.
                    blocked = True
                    route.abort()
                    return
                allowed.pop(0)
                route.continue_()
            else:
                route.abort()

        completed = 0

        def finished(req):
            nonlocal completed
            if (req.method == "POST" and req.url.startswith(TMS + "/")
                    and urlparse(req.url).path == "/dataOperation/saveTables"):
                completed += 1

        page.on("requestfinished", finished)
        page.route("**/*", guard)
        page.goto(url, wait_until="domcontentloaded", timeout=20000)
        employee = _prepare_signature(page, no, need)
        for field, image in (("FILE_NAME", job["sign_image"]), ("FILE_NAME1", job["receipt_image"])):
            if image:
                uploads.append(field)
                page.locator("#" + field + " input[type=file]").set_input_files(
                    {"name": field + ".jpg", "mimeType": "image/jpeg", "buffer": image}
                )
                page.wait_for_function(
                    "field=>!!(field==='FILE_NAME'?window.picScan:window.picScanReceipt)?.SAVE_POS", arg=field
                )
        check(not uploads, "融辉未接收照片，请办公室核实")
        page.evaluate("()=>checkData()")
        page.wait_for_function("()=>mini.get('datagrid').getData().length===1")
        paths = page.evaluate(
            """([no,name,code,need])=>{const r=mini.get('datagrid').getData()[0];
          if(r.BILL_CODE!==no || r.DISPATCH_NAME!==name || String(r.DISPATCH_NAME_CODE)!==code ||
             r.STATE_NAME!=='签收' || r.SIGN_MAN!=='本人' || r.SIGN_VENUE!=='送货入户' ||
             !r.SAVE_POS || !!r.SAVE_POS_R!==need) return [];
          return [r.SAVE_POS,r.SAVE_POS_R].flatMap(v=>String(v||'').split(';').filter(Boolean));
        }""",
            [no, SIGN_DISPATCHER, employee, need],
        )
        urls = [_ronghui_sign_url(path) for path in paths]
        check(len(urls) == 1 + int(need) and all(urls) and len(set(urls)) == len(urls), "融辉签收内容有差异")
        allowed.extend(["TAB_SIGN_ADD"] + ["TAB_PIC_SCAN_ADD"] * len(urls))
        expected = len(allowed)
        page.evaluate("()=>uploadMethod()")
        for _ in range(120):
            if blocked or completed == expected:
                break
            page.wait_for_timeout(100)
        if allowed or blocked or completed != expected:
            return {"state": "unknown", "reason": "平台未完成所有写入，请人工核实", "verified": False}
    return verify(no, need, sign_url=urls[0], receipt_url=urls[1] if need else None)
