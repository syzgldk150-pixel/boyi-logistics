"""Read Yunda monthly reports through the existing signed business adapter, then store verified facts."""

from datetime import datetime, timedelta
from http import HTTPStatus
from threading import Lock, Thread
from time import monotonic
from urllib.parse import quote
from uuid import uuid4

from console.services.business_calls import call_business
from shared.finance import FinanceError
from shared.finance.models import parse_month
from shared.finance.platform_bills import bill_account_ids
from shared.finance.yunda_reconcile import DELIVERY, RECEIPT, category, evidence_numbers, reconcile
from shared.finance.yunda_source import (
    BATCH, BILL_ACTION, REPORTS, check, explicit_number, page_rows, period_dates, repair_secondary, text, waybill,
)
from shared.finance.yunda_statement import branch_workbook

ROOT = "/finance/yunda-branches"
GET = {ROOT, ROOT + "/progress", ROOT + "/export"}
POST = {ROOT + "/pull", ROOT + "/review"}
_SIZE = 200


def _retrieve(app, context, month, report, update, numbers=(), window=None):
    start, end = period_dates(month)
    account, = bill_account_ids("yunda")
    pages = []
    page = 1
    while True:
        label = REPORTS[report]
        update(f"{label} · 第 {page} 页")
        params = dict(platform="yunda", account_id=account, action=BILL_ACTION, start=start, end=end,
                      filters={"report": report}, page=page, page_size=_SIZE)
        if window:
            params["filters"]["window"] = window
        if numbers:
            params["waybills"] = list(numbers)
        result = call_business(app, "platform-prepay-bills", params, trusted_context=context, timeout_sec=90)
        if not isinstance(result, dict) or result.get("ok") is not True:
            code = result.get("error_code") if isinstance(result, dict) else ""
            issue = "登录失效，请核实业务账号" if code in ("BLOCKED_LOGIN", "AUTH_REQUIRED") else "读取失败，请重查"
            raise FinanceError("YUNDA_PULL_FAILED", f"{label}第 {page} 页{issue}。未生成本次账单。")
        data = result.get("data")
        check(isinstance(data, dict) and data.get("platform") == "yunda" and data.get("account_id") == account
              and data.get("action") == BILL_ACTION and data.get("kind") == report
              and data.get("dates") == [start, end] and data.get("window") == window and data.get("waybills") == list(numbers)
              and data.get("page") == page and data.get("page_size") == _SIZE,
              f"{label}查询账号、分页或范围不符。")
        total = data.get("total")
        check(type(total) is int and 0 <= total <= 200000 and (page == 1 or pages[0]["total"] == total)
              and isinstance(data.get("rows"), list) and len(data["rows"]) == min(_SIZE, total - (page - 1) * _SIZE),
              f"{label}第 {page} 页记录数异常。")
        if window and total > _SIZE:
            left, right = (datetime.fromisoformat(t) for t in window)
            check(left < right, "同秒交易超过单页上限，无法无损核对。")
            middle = left + timedelta(seconds=int((right - left).total_seconds()) // 2)
            halves = ([str(left), str(middle)], [str(middle + timedelta(seconds=1)), str(right)])
            rows = [r for w in halves for r in _retrieve(app, context, month, report, update, window=w)]
            check(len(rows) == total, "二级时间分段查询前后条数不一致。")
            return rows
        pages.append(data)
        if page * _SIZE >= total:
            break
        page += 1
    rows = page_rows(report, pages, size=_SIZE)
    check(not window or all(window[0] <= text(r, "trade_time") <= window[1] for r in rows),
          "二级时间分段查询返回超出范围的记录。")
    check(not numbers or all(waybill(r) in numbers for r in rows), f"{label}返回了查询范围外的运单。")
    return rows


def pull(app, context, month, update):
    def supplement(kind, numbers):
        numbers = sorted(set(numbers))
        for start in range(0, len(numbers), BATCH):
            sources[kind].extend(_retrieve(app, context, month, kind, update, numbers[start:start + BATCH]))

    sources = {k: _retrieve(app, context, month, k, update) for k in REPORTS if k != "send"}
    repair_secondary(month, sources, lambda day: _retrieve(
        app, context, month, "secondary_waybill", update, window=[day + " 00:00:00", day + " 23:59:59"]))
    numbers = set(evidence_numbers(sources["primary_waybill"]))
    costs = {explicit_number(r) for r in sources["primary_waybill"]
             if category(text(r, "project_parent_name"), text(r, "project_sub_name"))} - {""}
    # The date filter selects this month's cash. A historic lookup only supplies the branch, never a new charge.
    direct = {waybill(r) for r in sources["secondary_bill"] if text(r, "exp_type_name") in DELIVERY | RECEIPT}
    supplement("secondary_bill", costs - direct)
    observed = {waybill(r) for r in sources["dispatch"]}
    supplement("dispatch", numbers - direct - observed)
    # A verified non-local sender cannot be our sending-side debit. Avoid pulling that third party's records.
    local = {text(r, "branch_code") for r in sources["primary_waybill"]}
    senders = {}
    for row in sources["dispatch"]:
        if text(row, "data_status_name") == "否":
            senders.setdefault(waybill(row), set()).add(text(row, "send_parent_site_id"))
    foreign = {n for n, codes in senders.items() if len(codes) == 1 and "" not in codes and codes.isdisjoint(local)}
    sources["send"] = []
    supplement("send", costs - foreign)
    update("核对资金流水、运单归属及已扣费用")
    return reconcile(month, sources)


class PullJobs:
    """Progress is transient and owner-bound. Only complete, validated snapshots reach the ledger."""

    def __init__(self):
        self.lock = Lock()
        self.jobs = {}

    def start(self, app, context, ledger, month, actor, request_id):
        check(context and context.get("_console_principal"), "请使用后台账号重新登录。")
        ledger.check_yunda_pull()
        owner = (actor.actor_id, ledger.book_id, month)
        with self.lock:
            self.jobs = {k: j for k, j in self.jobs.items()
                         if j["status"] == "running" or monotonic() - j["touched"] < 1800}
            for k, job in self.jobs.items():
                if job["request"] == request_id and job["owner"] == owner:
                    return {"job": k}
                if job["status"] == "running" and job["owner"][1:] == owner[1:]:
                    if job["owner"] == owner:
                        return {"job": k}
                    raise FinanceError("YUNDA_PULL_BUSY", "该账套本月正在读取，请稍后查看。")
            check(sum(j["status"] == "running" for j in self.jobs.values()) < 2, "韵达正在核对其他账期，请稍后重试。")
            key = uuid4().hex
            self.jobs[key] = dict(owner=owner, request=request_id, status="running", message="正在准备查询",
                                  touched=monotonic())
        try:
            Thread(target=self.run, args=(app, context, ledger, month, key, actor, request_id),
                   daemon=True, name="yunda-branch-read").start()
        except RuntimeError:
            with self.lock:
                self.jobs.pop(key, None)
            raise FinanceError("YUNDA_PULL_BUSY", "未能启动查询，请稍后重试。") from None
        return {"job": key}

    def run(self, app, context, ledger, month, key, actor, request_id):
        def update(message, status="running"):
            with self.lock:
                self.jobs[key].update(message=message, status=status, touched=monotonic())
        try:
            snapshot = pull(app, context, month, update)
            ledger.save_yunda_statement(snapshot, actor=actor, request_id=request_id)
            update("已完成核对", "ready")
        except FinanceError as exc:
            update(exc.message, "failed")
        except Exception:
            update("原站数据异常或保存失败，请核对来源并重新查询。", "failed")

    def get(self, ledger, month, job):
        ledger.check_yunda_pull()
        with self.lock:
            item = self.jobs.get(job)
            check(item and item["owner"] == (ledger.principal.actor_id, ledger.book_id, month),
                  "未找到本次查询进度，请重新读取该月已保存的账单。")
            return {k: item[k] for k in ("status", "message")}


def dispatch(app, handler, path, query, ledger, *, write):
    jobs = vars(app).setdefault("_yunda_branch_pulls", PullJobs())
    if write:
        parsed = app._finance_write_body(handler)
        if not parsed:
            return True
        body, actor, request_id = parsed
        month = parse_month(body.pop("month", ""))
        if path == ROOT + "/pull":
            check(not body, "只可指定账期。")
            app._finance_run(handler, lambda: jobs.start(
                app, app._receipt_attachment_context(), ledger, month, actor, request_id))
        else:
            app._finance_run(handler, lambda: ledger.review_yunda(month, body, actor=actor, request_id=request_id))
        return True
    month = parse_month(app._finance_query(query, "month"))
    if path == ROOT + "/progress":
        app._finance_run(handler, lambda: jobs.get(ledger, month, app._finance_query(query, "job")))
    elif path == ROOT + "/export":
        data = ledger.yunda_statement(month)
        check(data and data["revision"] == app._finance_query(query, "revision"), "账单已更新，请重新查看后导出。")
        filename, content = branch_workbook(data, app._finance_query(query, "branch"))
        app._send_bytes(handler, HTTPStatus.OK, content,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", cache_control="no-store",
                        extra_headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename)})
    else:
        app._finance_run(handler, lambda: ledger.yunda_statement(month))
    return True
