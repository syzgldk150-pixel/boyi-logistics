"""财务新湘对账。每次按天只读原平台，整期预览和下载共用已核实的结果。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import cached_property
from http import HTTPStatus
from threading import BoundedSemaphore, Lock, Thread
from time import monotonic
from urllib.parse import quote
from uuid import uuid4
from zoneinfo import ZoneInfo

from console.app_support import current_admin_user
from console.services.business_calls import call_business
from console.services.xinxiang_pdf import PdfLayoutError, build_xinxiang_pdf, prepare_pdf_font
from console.services.xinxiang_workbook import build_xinxiang_workbook, read_xinxiang_workbook
from shared.finance.business import require
from shared.finance.errors import FinanceValidationError
from shared.finance.platform_bills import YUNDA_WAYBILL_ACTION, YUNDA_WAYBILL_BATCH, bill_account_ids
from shared.finance.xinxiang_sync import SYNC_TIMEOUT
from shared.xinxiang_reconciliation import COLUMNS, PICKERS, RATES, build_statement, parse_day

_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_PREVIEW_TTL = 30 * 60
_IDLE_TIMEOUT = 180


@dataclass
class _Preview:
    owner: str
    start: date
    end: date
    id: str = field(default_factory=lambda: uuid4().hex)
    touched: float = field(default_factory=monotonic)
    completed: int = 0
    statement: dict | None = None
    account_id: str | None = None

    @property
    def days(self):
        return (self.end - self.start).days + 1

    def response(self):
        data = self.statement or {
            "status": "running", "start": self.start.isoformat(), "end": self.end.isoformat(),
            "rows": [], "errors": [], "summary": None,
        }
        return {**data, "id": self.id, "completed_days": self.completed, "total_days": self.days}


def _read_day(app, context, day):
    result = call_business(app, "xinxiang-reconciliation", {"target_date": day},
                           trusted_context=context, timeout_sec=600)
    if not result.get("ok"):
        code = result.get("error_code")
        reason = {
            "BLOCKED_LOGIN": "韵达账号未登录或登录已过期",
            "WAYBILL_ACCOUNT_BINDING_UNAVAILABLE": "韵达默认寄件账号未配置或不唯一",
            "WAYBILL_ACCOUNT_BINDING_MISMATCH": "韵达账号绑定已更改",
            "XINXIANG_QUERY_TIMEOUT": "韵达查询超时",
            "agent_timeout": "对账服务响应超时",
            "PLATFORM_DATA_INVALID": "韵达运单数据格式异常",
            "PLATFORM_UNREACHABLE": "韵达平台连接失败",
        }.get(code, "韵达寄件与填仓读取失败，请检查权限和服务状态")
        raise ValueError(reason)
    data = result.get("data")
    if (not isinstance(data, dict) or data.get("date") != day or not isinstance(data.get("rows"), list)
            or not isinstance(data.get("account_id"), str) or not data["account_id"].strip()
            or not isinstance(data.get("errors"), list)
            or not all(isinstance(item, str) and item.strip() for item in data["errors"])
            or not all(isinstance(row, dict) and row.get("发件日期") == day and row.get("取件员") in PICKERS
                       for row in data["rows"])):
        raise ValueError("韵达返回的日期、人员或明细格式不符")
    return data


class XinxiangPreviews:
    """One current, owner-bound preview per administrator, held only in process."""

    def __init__(self):
        self.lock = Lock()
        self.slots = BoundedSemaphore(4)
        self.previews: dict[str | tuple[str, str, int], _Preview] = {}

    def _expire(self):
        now = monotonic()
        for owner, item in list(self.previews.items()):
            if now - item.touched > (_PREVIEW_TTL if item.statement else _IDLE_TIMEOUT):
                del self.previews[owner]

    def get(self, owner, preview_id):
        with self.lock:
            self._expire()
            item = self.previews.get(owner)
            if item is None or item.id != preview_id:
                return None
            item.touched = monotonic()
            return item.response()

    def workbook(self, owner, book_id, statement, account):
        item = _Preview(owner, parse_day(statement["start"]), parse_day(statement["end"]),
                        statement=statement, account_id=account)
        with self.lock:
            self._expire()
            self.previews[("excel", owner, book_id)] = item
        return {"id": item.id, "start": statement["start"], "end": statement["end"], "summary": statement["summary"]}

    def for_import(self, owner, book_id, preview_id, origin):
        require(origin in ("system", "excel"), "请选择账单来源。")
        key = owner if origin == "system" else ("excel", owner, book_id)
        with self.lock:
            self._expire()
            item = self.previews.get(key)
            require(item and item.id == preview_id and item.statement and item.statement["status"] == "ready"
                    and item.account_id and (origin == "excel" or item.completed == item.days),
                    "当前账单不完整、已过期或不属于当前操作人，请重新查询或导入。")
            item.touched = monotonic()
            return {**item.statement, "account_id": item.account_id}

    def start(self, app, context, owner, start, end):
        with self.lock:
            self._expire()
            old = self.previews.get(owner)
            if old and old.statement is None and (old.start, old.end) == (start, end):
                old.touched = monotonic()
                return old.response()
            if not self.slots.acquire(blocking=False):
                return None
            item = _Preview(owner, start, end)
            self.previews[owner] = item
            try:
                Thread(target=self._run, args=(app, context, item), daemon=True, name="xinxiang-read").start()
            except RuntimeError:
                self.slots.release()
                del self.previews[owner]
                return None
            return item.response()

    def _run(self, app, context, item):
        rows, errors = [], []
        account_id = None
        first, last = item.start.isoformat(), item.end.isoformat()
        try:
            try:
                prepare_pdf_font()
            except RuntimeError:
                pass  # 无法启动预热线程时仍可在实际导出时加载字体。
            for offset in range(item.days):
                with self.lock:
                    self._expire()
                    if self.previews.get(item.owner) is not item:
                        return  # The user changed dates or stopped polling.
                day = (item.start + timedelta(days=offset)).isoformat()
                try:
                    data = _read_day(app, context, day)
                except ValueError as exc:
                    errors.append(f"{day}：{exc}。本次查询已停止。")
                    break
                if account_id is not None and data["account_id"] != account_id:
                    errors.append(f"{day}：查询期间韵达寄件账号发生变化，请重新查询。")
                    break
                account_id = data["account_id"]
                rows.extend(data["rows"])
                errors.extend(f"{day} {message}" for message in data["errors"])
                with self.lock:
                    item.completed = offset + 1
            statement = build_statement(rows, start=first, end=last, errors=errors)
        except Exception:
            # Never pass upstream response bodies or customer details to the browser on failure.
            statement = build_statement([], start=first, end=last, errors=["对账处理异常，请重新查询。"])
        finally:
            self.slots.release()
        with self.lock:
            if self.previews.get(item.owner) is item:
                item.account_id = account_id
                item.statement = statement
                item.touched = monotonic()


def _read_charges(app, context, account, numbers):
    """Batch only exact, server-owned codes. A broken page invalidates the entire read."""
    require(account in bill_account_ids("yunda"), "这张结账单的业务账号尚未绑定韵达预付款查询，请核对账号。")
    require(context, "后台登录已失效，请重新登录后拉取实扣。")
    deadline = monotonic() + SYNC_TIMEOUT - 75
    rows, fetched = [], None
    for offset in range(0, len(numbers), YUNDA_WAYBILL_BATCH):
        require(monotonic() < deadline, "韵达查询超时，请稍后重新拉取实扣。")
        scope = numbers[offset:offset + YUNDA_WAYBILL_BATCH]
        params = {"platform": "yunda", "account_id": account, "action": YUNDA_WAYBILL_ACTION, "waybills": scope}
        result = call_business(app, "platform-prepay-bills", params, trusted_context=context, timeout_sec=55)
        require(isinstance(result, dict), "韵达响应异常，请重新拉取实扣。")
        if result.get("ok") is not True:
            code = result.get("error_code")
            if code in {"AUTH_REQUIRED", "BLOCKED_LOGIN", "TMS_LOGIN_REQUIRED", "LOGIN_REQUIRED"}:
                raise FinanceValidationError("韵达账号未登录或已失效，请在业务账号中登录后重新拉取。")
            if code in {"PLATFORM_DATA_INVALID", "INVALID_PLATFORM_BILL_QUERY", "PLATFORM_REJECTED"}:
                raise FinanceValidationError("韵达逐票明细查询被拒绝或数据不完整，请核对原站和运单号。")
            raise FinanceValidationError("韵达实扣读取失败，请检查账号权限和网络后重新拉取。")
        data = result.get("data")
        require(isinstance(data, dict) and all(data.get(k) == v for k, v in params.items())
                and isinstance(data.get("rows"), list) and type(data.get("total")) is int
                and len(data["rows"]) == data["total"] and isinstance(data.get("fetched_at"), str)
                and all(isinstance(r, dict) and r.get("shipment_id") in scope for r in data["rows"]),
                "韵达账号、运单范围或交易条数不一致，请核对后重新拉取。")
        fetched = datetime.strptime(data["fetched_at"], "%Y-%m-%d %H:%M:%S").isoformat(" ")
        rows.extend(data["rows"])
    return rows, fetched


def _match_charges(app, ledger, context, sid, job, actor):
    try:
        account, numbers = ledger.xinxiang_pull_scope(sid, job)
        rows, fetched = _read_charges(app, context, account, numbers)
    except FinanceValidationError as exc:
        message = exc.message
    except Exception:
        message = "未能完成韵达查询，请检查服务状态和账号权限后重新拉取。"
    else:
        try:
            ledger.finish_xinxiang(sid, job=job, actor=actor, rows=rows, fetched_at=fetched)
            return
        except FinanceValidationError:
            # Validation rolled the transaction back. Never retry an ambiguous database commit.
            message = "韵达流水重复、缺少关键字段或金额方向异常，请核对后重新拉取。"
    ledger.finish_xinxiang(sid, job=job, actor=actor, error=message)


class FinanceXinxiangServiceMixin:
    @cached_property
    def _xinxiang_charge_slots(self):
        return BoundedSemaphore(3)

    def _import_xinxiang(self, ledger, body, *, refresh, actor, request_id):
        context = self._receipt_attachment_context()
        job = str(uuid4())
        if refresh:
            require(set(body) == {"id"}, "请从已导入的结账单拉取实扣。")
            result = ledger.refresh_xinxiang(body["id"], job=job, actor=actor, request_id=request_id)
        else:
            require(set(body) == {"preview_id", "origin"}, "请从原账单导入，不能改写账单明细。")
            doc = self._xinxiang_previews.for_import(actor.actor_id, ledger.book_id, body["preview_id"], body["origin"])
            result = ledger.stage_xinxiang(doc, origin=body["origin"], job=job, actor=actor, request_id=request_id)
        if result.get("sync", {}).get("job") == job:
            sid = result["id"]
            slots = self._xinxiang_charge_slots

            def match():
                try:
                    _match_charges(self, ledger, context, sid, job, actor)
                except Exception:
                    # An expired job, revoked access or unknown write outcome must not trigger another write.
                    import logging
                    logging.getLogger(__name__).warning("新湘实扣任务未能确认完成，请查阅账套中的拉取状态。")
                finally:
                    slots.release()

            if slots.acquire(blocking=False):
                try:
                    Thread(target=match, daemon=True, name="xinxiang-charges").start()
                except RuntimeError:
                    slots.release()
                    ledger.finish_xinxiang(sid, job=job, actor=actor, error="拉取任务启动失败，请重新拉取。")
            else:
                ledger.finish_xinxiang(sid, job=job, actor=actor, error="韵达查询繁忙，请稍后重新拉取。")
        return {k: v for k, v in result.items() if k != "sync"}

    @cached_property
    def _xinxiang_previews(self):
        return XinxiangPreviews()

    def _preview_xinxiang_excel(self, handler, ledger):
        from urllib.parse import unquote
        try:
            size = int(handler.headers.get("Content-Length", "0"))
        except (TypeError, ValueError) as exc:
            raise FinanceValidationError("无法读取表格长度。") from exc
        require(0 < size <= 10 * 1024**2, "请上传 10 MB 以内的 .xlsx 新湘结账单。")
        account = unquote(handler.headers.get("X-Yunda-Account", ""))
        require(account in ledger.xinxiang_accounts(), "请先核实韵达扣款所属的业务账号。")
        content = handler.rfile.read(size)
        require(len(content) == size, "结账单上传不完整，请重新选择文件。")
        return self._xinxiang_previews.workbook(ledger.principal.actor_id, ledger.book_id,
                                                read_xinxiang_workbook(content), account)

    def _render_xinxiang(self, handler):
        user = getattr(handler, "current_admin_user", None) or current_admin_user() or {}
        can_manage = self._is_super_admin_user(user) or "finance:operate" in (user.get("access_permissions") or ())
        template = self.template_env.get_template("finance_xinxiang.html")
        self._send_html(handler, template.render(
            app_title=self.settings.app_title, can_manage=can_manage, today=datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(),
            columns=COLUMNS, pickers=PICKERS, rates={key: str(value) for key, value in RATES.items()},
        ))

    def _handle_xinxiang(self, handler, action, query):
        def fail(status, message):
            self._send_json(handler, status, {"ok": False, "message": message})

        context = self._receipt_attachment_context()
        if not context or handler.headers.get("X-Requested-With") != "XinxiangReconciliation":
            return fail(HTTPStatus.FORBIDDEN, "请从已登录的财务页面查询。")
        owner = context["_console_principal"]["actor_id"]
        if action == "query":
            if any(len(query.get(key, [])) != 1 for key in ("start", "end")):
                return fail(HTTPStatus.BAD_REQUEST, "请选择寄件起止日期。")
            try:
                start, end = (parse_day(query[key][0]) for key in ("start", "end"))
            except ValueError:
                return fail(HTTPStatus.BAD_REQUEST, "请选择有效的寄件日期。")
            if start > end:
                return fail(HTTPStatus.BAD_REQUEST, "开始日期不能晚于结束日期。")
            data = self._xinxiang_previews.start(self, context, owner, start, end)
            if data is None:
                return fail(HTTPStatus.SERVICE_UNAVAILABLE, "同时查询的人数较多，请稍后重试。")
        else:
            ids = query.get("id", [])
            data = self._xinxiang_previews.get(owner, ids[0]) if len(ids) == 1 else None
            if not data:
                return fail(HTTPStatus.NOT_FOUND, "本次预览已过期或被更新，请重新查询。")
        if action == "export":
            if data["status"] != "ready":
                return fail(HTTPStatus.CONFLICT, "尚无完整账单可供下载。")
            formats = query.get("format", ["xlsx"])
            if len(formats) != 1 or formats[0] not in ("xlsx", "pdf"):
                return fail(HTTPStatus.BAD_REQUEST, "请选择 Excel 或 PDF 格式。")
            extension = formats[0]
            try:
                if extension == "pdf":
                    body, mime = build_xinxiang_pdf(data), "application/pdf"
                else:
                    body, mime = build_xinxiang_workbook(data), _XLSX
            except PdfLayoutError as exc:
                return fail(HTTPStatus.UNPROCESSABLE_ENTITY, str(exc))
            except ValueError:
                return fail(HTTPStatus.CONFLICT, "账单明细未通过导出校验，请重新查询。")
            except Exception:
                return fail(HTTPStatus.INTERNAL_SERVER_ERROR, "文件生成失败，请稍后重试或更换导出格式。")
            filename = quote(f"新湘对账_{data['start']}_{data['end']}.{extension}")
            self._send_bytes(handler, HTTPStatus.OK, body, mime, cache_control="no-store",
                             extra_headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"})
            return
        self._send_json(handler, HTTPStatus.OK, {"ok": True, "data": data})
