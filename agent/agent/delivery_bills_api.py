"""Signed Console API for 财务 → 派件账单（邵阳大祥S站，2026-11-24）.

The request middleware already checked the live identity against
``shared.identity_routes.agent_permission`` (``/internal/v1/admin/finance`` → 财务 view for
GET, operate for POST); changing the 派送费 rule or the settings also needs a super
administrator, re-checked here.

A query composes the bill once: the 每日到货表 rows across original destinations (``arrivals_reader``,
injected because this package may not import ``tools``), the Ronghui 结算明细 of the 大祥S站
account read live through the ordinary business service (``delivery-bill-settlements``,
which also records the account use), the 派送费 rule versions and what people saved
(``shared.finance`` repository). The result is kept in this process for 30 minutes as a
snapshot: confirming, saving 增值费 and revoking name the snapshot and act on rows the
server composed, never on amounts sent by the browser; after each write the snapshot is
rebuilt from the same platform data and fresh database state. Since 2026-11-26 增值费 and
其他收入 come straight from the 融辉 结算明细 (the 结算类型 lists are in the settings) and
an initially exempt 配送方式 such as 自提 is rechecked against the current waybill before pricing.
Explicit driver edits and manually confirmed driver-only entries are audited separately
and never replace Ronghui receipts.
Since 2026-12-03 a row can carry a manual 其他增值费 (``/extra-fee``: amount ≥ 0 with a reason, counted in the
payable, editable only before confirmation).
Since 2026-12-03 ``/refresh`` re-reads 融辉 for given 单号 and re-confirms the confirmed, unsettled rows with the
latest data and current rules (as if revoked and confirmed again; the 其他增值费 stays).
Since 2026-12-01 rows of the snapshot can be given to a 司机 (``/assign``; a driver may have their own 派送费 rule,
otherwise the default applies), and 司机结算单 are made from the database alone (confirmed rows only, the amounts
recorded at confirmation); voiding a 结算单 needs a super administrator.
For explicit waybill queries and refreshes, a missing arrival can be priced using the earliest
付派送费 settlement date and the verified dispatch method. Date-range queries still use only actual arrivals.
Rules and arithmetic live in ``shared.finance.delivery_bills``.
"""
from __future__ import annotations

import datetime as dt
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from agent.api_contracts import EnvelopedRoute
from agent.tms_runtime.direct_business import DirectBusinessError
from shared.contracts import api_failure, api_success
from shared.finance.delivery_bills import (
    DELIVERY_FEE_TYPE,
    MAX_BATCH,
    SETTLEMENT_ACCOUNT_ID,
    as_unconfirmed,
    STATION_NAME,
    bill_range,
    build_bill,
    manual_pricing_rows,
    method_check_codes,
    delivery_fee,
    describe_rule,
    segment_examples,
    parse_codes,
    parse_day,
    parse_driver_id,
    parse_rule_form,
    refresh_plan,
    settlement_entries,
)
from shared.finance.errors import FinanceError, FinanceValidationError
from shared.finance.models import FinanceActor
from shared.handbook_fee_rules import FeeRuleError
from shared.redaction import redact_text

CHINA_TZ = ZoneInfo("Asia/Shanghai")
SNAPSHOT_SECONDS = 30 * 60
MAX_SNAPSHOTS = 16
SETTLEMENT_TIMEOUT = 85
BALANCE_TYPES_TIMEOUT = 45


class _Snapshot:
    def __init__(self, inputs: dict[str, Any]) -> None:
        self.id = str(uuid.uuid4())
        self.created = time.monotonic()
        self.inputs = inputs
        self.bill: dict[str, Any] = {}
        self.lock = threading.Lock()

    def row(self, code: str) -> dict[str, Any]:
        for row in self.bill.get("rows", ()):
            if row["tracking_number"] == code:
                return row
        raise FinanceError("DELIVERY_BILL_NOT_IN_SNAPSHOT", "这单不在本次查询的账单里（融辉未结算或不在日期范围内）。")


class _Snapshots:
    def __init__(self) -> None:
        self._items: OrderedDict[str, _Snapshot] = OrderedDict()
        self._lock = threading.Lock()

    def add(self, snapshot: _Snapshot) -> None:
        with self._lock:
            self._items[snapshot.id] = snapshot
            while len(self._items) > MAX_SNAPSHOTS:
                self._items.popitem(last=False)

    def get(self, snapshot_id: Any) -> _Snapshot:
        with self._lock:
            snapshot = self._items.get(str(snapshot_id or ""))
            if snapshot is None or time.monotonic() - snapshot.created > SNAPSHOT_SECONDS:
                self._items.pop(str(snapshot_id or ""), None)
                raise FinanceError("DELIVERY_SNAPSHOT_EXPIRED", "查询结果已过期（超过 30 分钟或服务重启），请重新查询。")
            return snapshot


def _failure(code: str, message: str, status: int) -> JSONResponse:
    return JSONResponse(status_code=status, content=api_failure(code, redact_text(message)))


def _finance_actor(actor: Any) -> FinanceActor:
    return FinanceActor(str(actor.actor_id), str(getattr(actor, "display_name", "") or ""))


def _today() -> dt.date:
    return dt.datetime.now(CHINA_TZ).date()


def _dict(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise FinanceValidationError("请求内容无效。")
    return body


def _code(value: Any) -> str:
    code = str(value or "").strip().upper()
    if not code or len(code) > 64 or not code.replace("-", "").isalnum():
        raise FinanceValidationError("运单号无效。")
    return code


def create_delivery_bills_router(
    *,
    finance_provider: Callable[[], Any],
    arrivals_reader: Callable[[dt.date, dt.date, dt.date], dict[str, Any]],
    delivery_suggestions: Callable[[list[str]], dict[str, Any]] | None = None,
    code_arrivals_reader: Callable[[list[str], dt.date], dict[str, Any]] | None = None,
    settlement_reader: Callable[..., Awaitable[dict[str, Any]]],
    admin_provider: Callable[[Request], Any],
    super_admin_provider: Callable[[Request], Any],
    handbook_fees_provider: Callable[[], Sequence[Mapping[str, Any]]] | None = None,
    balance_types_reader: Callable[[Any], Awaitable[dict[str, Any]]] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/internal/v1/admin/finance/delivery-bills", route_class=EnvelopedRoute)
    snapshots = _Snapshots()

    def finance():
        repository = finance_provider()
        if repository is None:
            raise FinanceError("FINANCE_UNAVAILABLE", "财务服务当前不可用。", http_status=503)
        return repository

    async def run(call, *args):
        try:
            result = call(*args)
            if hasattr(result, "__await__"):
                result = await result
            return api_success(result)
        except FinanceError as exc:
            return _failure(exc.code, exc.message, exc.http_status)
        except FeeRuleError as exc:
            return _failure(exc.code, exc.message, 422)
        except DirectBusinessError as exc:
            return _failure(exc.code, f"原平台读取失败：{exc}", 502)

    def rebuild(snapshot: _Snapshot) -> dict[str, Any]:
        inputs = snapshot.inputs
        repository = finance()
        codes = inputs.get("codes") or [item["tracking_number"] for item in inputs["arrivals"]]
        preview_driver_id = inputs["preview_driver_id"]
        if inputs.get("manual_pricing"):
            rows = manual_pricing_rows(codes=codes, arrivals=inputs["arrivals"], settlements=inputs["settlements"],
                                       settings=inputs["settings"], items=repository.delivery_items(codes),
                                       drivers=repository.delivery_driver_names(require_active=preview_driver_id))
            snapshot.bill = {"manual_rows": rows}
            return {**snapshot.bill, "snapshot_id": snapshot.id, "preview_driver_id": preview_driver_id}
        bill = build_bill(arrivals=inputs["arrivals"],
                          settlements=inputs["settlements"], known_arrivals=inputs["known"],
                          delivery_methods=inputs["delivery_methods"],
                          missing_dates=inputs["missing_dates"], settings=inputs["settings"],
                          rules=repository.delivery_rules(), items=repository.delivery_items(codes),
                          codes=inputs.get("codes"), preview_driver_id=preview_driver_id,
                          drivers=repository.delivery_driver_names(require_active=preview_driver_id))
        if delivery_suggestions:
            suggested = delivery_suggestions(codes)
            for line in bill["rows"]:
                if line.get("driver_id") is None and line.get("status") != "confirmed":
                    line["suggested_driver"] = suggested.get(line["tracking_number"])
        snapshot.bill = bill
        return view(snapshot)

    def view(snapshot: _Snapshot) -> dict[str, Any]:
        inputs = snapshot.inputs
        if inputs.get("codes"):
            days = [row["arrival_date"] for key in ("rows", "unsettled") for row in snapshot.bill[key]]
            start, end = min(days, default=None), max(days, default=None)
        else:
            start, end = inputs["start"].isoformat(), inputs["end"].isoformat()
        return {**snapshot.bill, "snapshot_id": snapshot.id, "station": STATION_NAME,
                "start": start, "end": end,
                "fetched_at": inputs["fetched_at"], "settings": inputs["settings"],
                "by_codes": bool(inputs.get("codes")), "settlement_read": inputs["settlement_read"],
                "preview_driver_id": inputs["preview_driver_id"]}

    # -- 账单 ------------------------------------------------------------------------------

    async def compose(actor: Any, start: Any, end: Any, codes: list[str] | None,
                      preview_driver_id: int | None = None, *, manual_pricing: bool = False) -> dict[str, Any]:
        """日期只筛选到货运单。扫码、上传、刷新及日期账单共用按单号查结算的入口。"""
        if codes:
            if code_arrivals_reader is None:
                raise FinanceError("FINANCE_UNAVAILABLE", "按单号查询当前不可用。", http_status=503)
            arrivals = await run_in_threadpool(code_arrivals_reader, codes, _today())
            first = last = None
        else:
            first, last = bill_range(start, end)
            arrivals = await run_in_threadpool(arrivals_reader, first, last, last)
        settings = await run_in_threadpool(finance().delivery_settings)
        # 按日期查仍只读到货清单，按单号查则连整批缺到货记录的单也要核对融辉。
        requested = codes or [item["tracking_number"] for item in arrivals["arrivals"]]
        checks = [] if manual_pricing else method_check_codes(requested, arrivals, settings)
        read = bool(requested)
        platform = await settlement_reader(requested, actor, method_check_codes=checks) if read else {"rows": []}
        if not isinstance(platform, dict) or not isinstance(platform.get("rows"), list):
            raise FinanceError("DELIVERY_SETTLEMENT_UNAVAILABLE", "融辉结算明细响应不完整。", http_status=502)
        methods = platform.get("delivery_methods", {})
        if not isinstance(methods, dict) or not set(methods).issubset(checks):
            raise FinanceError("DELIVERY_SETTLEMENT_UNAVAILABLE", "融辉配送方式响应与查询单号不符。", http_status=502)
        snapshot = _Snapshot({
            "delivery_methods": methods, "manual_pricing": manual_pricing,
            "start": first, "end": last, "settings": settings, "codes": codes, "preview_driver_id": preview_driver_id,
            "settlement_read": read, "settlements": settlement_entries(platform["rows"]),
            "arrivals": arrivals["arrivals"], "known": arrivals["known"], "missing_dates": arrivals["missing_dates"],
            "fetched_at": str(platform.get("fetched_at") or ""),
        })
        result = await run_in_threadpool(rebuild, snapshot)
        snapshots.add(snapshot)
        return result

    @router.get("")
    async def query(request: Request, start: str = "", end: str = ""):
        actor = admin_provider(request)
        return await run(lambda: compose(actor, start, end, None))

    @router.post("/query")
    async def query_codes(request: Request):
        """按单号查询（2026-11-29）：只读，单号清单太长放不进地址栏所以用 POST；给了单号就不看日期。"""
        actor = admin_provider(request)

        async def work() -> dict[str, Any]:
            body = _dict(await request.json())
            if set(body) - {"start", "end", "codes", "preview_driver_id", "manual_pricing"}:
                raise FinanceValidationError("查询内容无效。")
            codes = parse_codes(body.get("codes"))
            preview_driver_id = None
            if "preview_driver_id" in body:
                if not codes:
                    raise FinanceValidationError("按司机预览派送费时请提供单号。")
                preview_driver_id = parse_driver_id(body["preview_driver_id"])
            manual = body.get("manual_pricing", False)
            if not isinstance(manual, bool) or (manual and not codes):
                raise FinanceValidationError("人工填费请先输入运单号。")
            return await compose(actor, body.get("start"), body.get("end"), codes, preview_driver_id,
                                 manual_pricing=manual)

        return await run(work)

    @router.post("/confirm")
    async def confirm(request: Request):
        actor = admin_provider(request)
        body = _dict(await request.json())

        def work() -> dict[str, Any]:
            if set(body) - {"request_id", "snapshot_id", "items"}:
                raise FinanceValidationError("确认内容无效。")
            items = body.get("items")
            if not isinstance(items, list) or not 1 <= len(items) <= MAX_BATCH:
                raise FinanceValidationError(f"一次最多确认 {MAX_BATCH} 单。")
            snapshot = snapshots.get(body.get("snapshot_id"))
            with snapshot.lock:
                rows, stale = [], []
                for item in items:
                    if not isinstance(item, dict) or set(item) - {"tracking_number", "fingerprint"}:
                        raise FinanceValidationError("确认内容无效。")
                    code = _code(item.get("tracking_number"))
                    row = snapshot.row(code)
                    if row.get("entry_source") == "manual":
                        stale.append({"tracking_number": code, "ok": False, "error_code": "DELIVERY_MANUAL_LOCKED",
                                      "message": "手工单请在司机结算中核实和填写费用。"})
                        continue
                    preview_driver_id = snapshot.inputs["preview_driver_id"]
                    if preview_driver_id is not None and row.get("driver_id") != preview_driver_id:
                        stale.append({"tracking_number": code, "ok": False, "error_code": "DELIVERY_DRIVER_MISMATCH",
                                      "message": "请先将运单分给预览时选择的司机，再确认。"})
                        continue
                    if row["fingerprint"] != item.get("fingerprint"):
                        stale.append({"tracking_number": code, "ok": False, "error_code": "DELIVERY_BILL_CHANGED",
                                      "message": "这单的内容已变化，请看最新数据后再确认。"})
                        continue
                    rows.append(row)
                result = {"results": [], "succeeded": 0, "failed": 0}
                if rows:
                    result = finance().confirm_delivery_bills(rows, request_id=body.get("request_id"),
                                                              actor=_finance_actor(actor))
                result["results"] = [*result["results"], *stale]
                result["failed"] += len(stale)
                return {**result, "bill": rebuild(snapshot)}

        return await run(lambda: run_in_threadpool(work))

    @router.post("/income-sync")
    async def sync_income(request: Request):
        """按本次明确指定的单号同步融辉收入，绝不向平台申报费用。"""
        from shared.finance.delivery_income import save_income

        actor = admin_provider(request)

        async def work():
            body = _dict(await request.json())
            codes = parse_codes(body.get("codes"), max_codes=MAX_BATCH)
            if not codes or set(body) - {"request_id", "codes"}:
                raise FinanceValidationError("请指定需要核对的运单。")
            repo = finance()
            opts = {"request_id": body.get("request_id"), "actor": _finance_actor(actor)}
            try:
                result = await settlement_reader(codes, actor, method_check_codes=[])
                if not isinstance(result, dict) or not isinstance(result.get("rows"), list):
                    raise FinanceValidationError("融辉明细响应异常。")
            except (DirectBusinessError, FinanceError, TimeoutError, OSError):
                await run_in_threadpool(save_income, repo, codes, [], failed=True, **opts)
                raise
            return await run_in_threadpool(save_income, repo, codes, result["rows"], **opts)

        return await run(work)

    @router.post("/refresh")
    async def refresh(request: Request):
        """刷新金额（2026-12-03 用户定：全部按最新重算）：按单号重新读融辉，已确认、没进结算单的单按最新数据和
        当前规则重新确认（相当于撤销再确认，其他增值费照旧）；没变化的不写，已结算的、不能确认的只说明原因。"""
        actor = admin_provider(request)

        async def work() -> dict[str, Any]:
            body = _dict(await request.json())
            if set(body) - {"request_id", "codes"}:
                raise FinanceValidationError("刷新内容无效。")
            codes = parse_codes(body.get("codes"))
            if not codes or len(codes) > MAX_BATCH:
                raise FinanceValidationError(f"请给出要刷新的单号，一次最多 {MAX_BATCH} 单。")
            snapshot = snapshots.get((await compose(actor, None, None, codes))["snapshot_id"])

            def write() -> dict[str, Any]:
                inputs = snapshot.inputs
                with snapshot.lock:
                    repository = finance()
                    saved_items = repository.delivery_items(codes, include_settlement_details=True)
                    fresh = build_bill(arrivals=inputs["arrivals"],
                                       settlements=inputs["settlements"], known_arrivals=inputs["known"],
                                       delivery_methods=inputs["delivery_methods"],
                                       missing_dates=inputs["missing_dates"], settings=inputs["settings"],
                                       rules=repository.delivery_rules(),
                                       items=as_unconfirmed(saved_items), codes=codes,
                                       drivers=repository.delivery_driver_names())
                    rebuild(snapshot)
                    rows, results = refresh_plan(codes, snapshot.bill["rows"], fresh["rows"], saved_items=saved_items)
                    reasons = {r["tracking_number"]: r["reason"] for r in snapshot.bill["missing_in_arrival"] if r.get("reason")}
                    absent = {r["tracking_number"]: r["reason"] for r in snapshot.bill["codes"]["absent"]}
                    absent.update({r["tracking_number"]: "融辉大祥S站尚未结算这单的付派送费。"
                                   for r in snapshot.bill["unsettled"]})
                    for result in results:
                        code = result["tracking_number"]
                        if code in reasons:
                            result.update(outcome="failed", message=reasons[code])
                        elif code in absent:
                            result["message"] = absent[code]
                    written = repository.refresh_delivery_bills(rows, request_id=body.get("request_id"),
                                                                actor=_finance_actor(actor)) if rows else {}
                    for result in results:
                        if result["outcome"] != "refresh":
                            continue
                        done = written[result["tracking_number"]]
                        result["outcome"] = "refreshed" if done["ok"] else "failed"
                        if not done["ok"]:
                            result["message"] = f"没有刷新：{done['message']}"
                    counts = {key: sum(1 for item in results if item["outcome"] == key)
                              for key in ("refreshed", "unchanged", "skipped", "failed")}
                    return {"results": results, **counts, "bill": rebuild(snapshot)}

            return await run_in_threadpool(write)

        return await run(work)

    @router.post("/revoke")
    async def revoke(request: Request):
        actor = admin_provider(request)
        body = _dict(await request.json())

        def work() -> dict[str, Any]:
            if set(body) - {"request_id", "snapshot_id", "tracking_number", "expected_revision"}:
                raise FinanceValidationError("撤销内容无效。")
            snapshot = snapshots.get(body.get("snapshot_id"))
            code = _code(body.get("tracking_number"))
            with snapshot.lock:
                snapshot.row(code)
                result = finance().revoke_delivery_bill(code, {"expected_revision": body.get("expected_revision")},
                                                        request_id=body.get("request_id"), actor=_finance_actor(actor))
                return {**result, "bill": rebuild(snapshot)}

        return await run(lambda: run_in_threadpool(work))

    @router.post("/extra-fee")
    async def extra_fee(request: Request):
        """其他增值费（2026-12-03）：人工录入金额和原因，只认本次查询快照里的行，确认前才能改。"""
        actor = admin_provider(request)
        body = _dict(await request.json())

        def work() -> dict[str, Any]:
            if set(body) - {"request_id", "snapshot_id", "tracking_number", "fingerprint", "amount", "reason"}:
                raise FinanceValidationError("其他增值费内容无效。")
            snapshot = snapshots.get(body.get("snapshot_id"))
            code = _code(body.get("tracking_number"))
            with snapshot.lock:
                row = snapshot.row(code)
                if row["fingerprint"] != body.get("fingerprint"):
                    raise FinanceError("DELIVERY_BILL_CHANGED", "这单的内容已变化，请看最新数据后再改。")
                result = finance().save_delivery_extra_fee(
                    row, {"amount": body.get("amount"), "reason": body.get("reason")},
                    request_id=body.get("request_id"), actor=_finance_actor(actor))
                return {**result, "bill": rebuild(snapshot)}

        return await run(lambda: run_in_threadpool(work))

    @router.post("/assign")
    async def assign(request: Request):
        """分给司机（2026-12-01）：只认本次查询快照里的行；``driver_id`` 为空＝取消分配。"""
        actor = admin_provider(request)
        body = _dict(await request.json())

        def work() -> dict[str, Any]:
            if set(body) - {"request_id", "snapshot_id", "items", "driver_id"}:
                raise FinanceValidationError("分配内容无效。")
            driver_id = parse_driver_id(body.get("driver_id"), allow_none=True)
            items = body.get("items")
            if not isinstance(items, list) or not 1 <= len(items) <= MAX_BATCH:
                raise FinanceValidationError(f"一次最多分配 {MAX_BATCH} 单。")
            snapshot = snapshots.get(body.get("snapshot_id"))
            preview_driver_id = snapshot.inputs["preview_driver_id"]
            if preview_driver_id is not None and driver_id != preview_driver_id:
                raise FinanceValidationError("分配司机与预览不一致，请重新扫码查询。")
            with snapshot.lock:
                rows, stale = [], []
                for item in items:
                    if not isinstance(item, dict) or set(item) - {"tracking_number", "fingerprint"}:
                        raise FinanceValidationError("分配内容无效。")
                    code = _code(item.get("tracking_number"))
                    row = snapshot.row(code)
                    if preview_driver_id is not None and row.get("driver_id") not in (None, preview_driver_id):
                        stale.append({"tracking_number": code, "ok": False, "error_code": "DELIVERY_DRIVER_MISMATCH",
                                      "message": "这单已分给其他司机，不能通过扫码预览改派。"})
                        continue
                    if row["fingerprint"] != item.get("fingerprint"):
                        stale.append({"tracking_number": code, "ok": False, "error_code": "DELIVERY_BILL_CHANGED",
                                      "message": "这单的内容已变化，请看最新数据后再分。"})
                        continue
                    rows.append(row)
                result: dict[str, Any] = {"results": [], "succeeded": 0, "failed": 0}
                if rows:
                    result = finance().assign_delivery_drivers(rows, driver_id, request_id=body.get("request_id"),
                                                               actor=_finance_actor(actor))
                result["results"] = [*result["results"], *stale]
                result["failed"] += len(stale)
                return {**result, "bill": rebuild(snapshot)}

        return await run(lambda: run_in_threadpool(work))

    # -- 司机与司机结算单（2026-12-01）只读写库，不读融辉 -------------------------------------

    @router.get("/drivers")
    async def list_drivers(request: Request):
        admin_provider(request)
        return await run(lambda: run_in_threadpool(lambda: {"drivers": finance().delivery_drivers()}))

    @router.post("/drivers")
    async def create_driver(request: Request):
        actor = admin_provider(request)
        body = _dict(await request.json())

        def work() -> dict[str, Any]:
            payload = {key: value for key, value in body.items() if key != "request_id"}
            result = finance().create_delivery_driver(payload, request_id=body.get("request_id"),
                                                      actor=_finance_actor(actor))
            return {**result, "drivers": finance().delivery_drivers()}

        return await run(lambda: run_in_threadpool(work))

    @router.post("/drivers/{driver_id}")
    async def update_driver(driver_id: int, request: Request):
        actor = admin_provider(request)
        body = _dict(await request.json())

        def work() -> dict[str, Any]:
            payload = {key: value for key, value in body.items() if key != "request_id"}
            result = finance().update_delivery_driver(driver_id, payload, request_id=body.get("request_id"),
                                                      actor=_finance_actor(actor))
            return {**result, "drivers": finance().delivery_drivers()}

        return await run(lambda: run_in_threadpool(work))

    @router.post("/driver-claims")
    async def claims(request: Request):
        from shared.finance.driver_claims import office

        actor = admin_provider(request)
        body = _dict(await request.json())
        request_id = body.pop("request_id", None)
        person = _finance_actor(actor)
        if body.get("action") == "month":
            super_admin_provider(request)
            person = FinanceActor(person.actor_id, person.name, is_super_admin=True)
        return await run(lambda: run_in_threadpool(lambda: office(finance(), body, person, request_id)))

    @router.post("/driver-drafts")
    async def change_draft(request: Request):
        actor = admin_provider(request)
        body = _dict(await request.json())
        request_id = body.pop("request_id", None)
        return await run(lambda: run_in_threadpool(lambda: finance().change_delivery_draft(
            body, request_id=request_id, actor=_finance_actor(actor))))

    @router.post("/driver-manual")
    async def manual_candidate(request: Request):
        actor = admin_provider(request)
        body = _dict(await request.json())
        request_id = body.pop("request_id", None)

        def work():
            if "items" not in body:
                return finance().add_manual_delivery(body, request_id=request_id, actor=_finance_actor(actor))
            snapshot = snapshots.get(body.get("snapshot_id"))
            if (not snapshot.inputs.get("manual_pricing")
                    or snapshot.inputs["preview_driver_id"] != parse_driver_id(body.get("driver_id"))):
                raise FinanceValidationError("请重新按所选司机查询人工填费单。")
            return finance().add_manual_batch(body, snapshot.bill["manual_rows"], request_id=request_id,
                                              actor=_finance_actor(actor))

        return await run(lambda: run_in_threadpool(work))

    @router.post("/driver-edits")
    async def edit_candidates(request: Request):
        actor = admin_provider(request)
        body = _dict(await request.json())
        request_id = body.pop("request_id", None)
        return await run(lambda: run_in_threadpool(lambda: finance().edit_delivery_candidates(
            body, request_id=request_id, actor=_finance_actor(actor))))

    @router.get("/driver-settlements/candidates")
    async def settlement_candidates(request: Request, driver_id: str = "", start: str = "", end: str = "",
                                    draft_id: str = "", include_ronghui: list[str] | None = Query(None)):
        admin_provider(request)

        def work() -> dict[str, Any]:
            first = parse_day(start, "开始日期") if start else None
            last = parse_day(end, "结束日期") if end else None
            if first and last and last < first:
                raise FinanceValidationError("结束日期不能早于开始日期。")
            driver = parse_driver_id(driver_id)
            if draft_id and (not draft_id.isascii() or not draft_id.isdigit() or not 1 <= len(draft_id) <= 18 or int(draft_id) < 1):
                raise FinanceValidationError("草稿编号无效。")
            if include_ronghui is not None and include_ronghui != ["1"]:
                raise FinanceValidationError("融辉明细参数无效。")
            options = {"include_ronghui": True} if include_ronghui else {}
            return finance().driver_settlement_candidates(driver, first, last, int(draft_id) if draft_id else None, **options)

        return await run(lambda: run_in_threadpool(work))

    @router.get("/driver-settlements")
    async def list_settlements(request: Request, driver_id: str = ""):
        admin_provider(request)

        def work() -> dict[str, Any]:
            scope = parse_driver_id(driver_id) if driver_id else None
            return {"settlements": finance().driver_settlements(scope)}

        return await run(lambda: run_in_threadpool(work))

    @router.get("/driver-settlements/{settlement_id}")
    async def get_settlement(settlement_id: int, request: Request):
        admin_provider(request)
        return await run(lambda: run_in_threadpool(lambda: finance().driver_settlement(settlement_id)))

    @router.post("/driver-settlements")
    async def create_settlement(request: Request):
        actor = admin_provider(request)
        body = _dict(await request.json())

        def work() -> dict[str, Any]:
            payload = {key: value for key, value in body.items() if key != "request_id"}
            return finance().create_driver_settlement(payload, request_id=body.get("request_id"),
                                                      actor=_finance_actor(actor))

        return await run(lambda: run_in_threadpool(work))

    @router.post("/driver-settlements/{settlement_id}/paid")
    async def settlement_paid(settlement_id: int, request: Request):
        actor = admin_provider(request)
        body = _dict(await request.json())

        def work() -> dict[str, Any]:
            payload = {key: value for key, value in body.items() if key != "request_id"}
            return finance().change_driver_settlement(settlement_id, "paid", payload, request_id=body.get("request_id"),
                                                      actor=_finance_actor(actor))

        return await run(lambda: run_in_threadpool(work))

    @router.post("/driver-settlements/{settlement_id}/edit")
    async def settlement_edit(settlement_id: int, request: Request):
        actor = super_admin_provider(request)
        body = _dict(await request.json())
        request_id = body.pop("request_id", None)
        return await run(lambda: run_in_threadpool(lambda: finance().change_driver_settlement(
            settlement_id, "edit", body, request_id=request_id, actor=_finance_actor(actor))))

    @router.post("/driver-settlements/{settlement_id}/void")
    async def settlement_void(settlement_id: int, request: Request):
        actor = super_admin_provider(request)  # 作废会解锁已结算的单，只允许超级管理员
        body = _dict(await request.json())

        def work() -> dict[str, Any]:
            payload = {key: value for key, value in body.items() if key != "request_id"}
            return finance().change_driver_settlement(settlement_id, "void", payload, request_id=body.get("request_id"),
                                                      actor=_finance_actor(actor))

        return await run(lambda: run_in_threadpool(work))

    # -- 派送费规则与设置 -------------------------------------------------------------------

    def rules_view() -> dict[str, Any]:
        repository = finance()
        rules = repository.delivery_rules()
        for rule in rules:
            rule["description"] = describe_rule(rule)
            try:
                rule["examples"] = segment_examples(rule)
            except FinanceValidationError:
                rule["examples"] = None  # a stored rule the engine cannot evaluate shows no examples
        drivers = [{"id": item["id"], "name": item["name"], "status": item["status"]}
                   for item in repository.delivery_drivers()]
        settings = repository.delivery_settings()
        # 下拉的完整类型另由 /ronghui-types 每次从原站读（2026-12-06）；这里只给规则和设置里已经用到的。
        known = set(settings["value_added_types"])
        for rule in rules:
            known.update(item["ronghui_type"] for item in rule.get("value_added") or ())
        known = {kind for kind in known if kind and not kind.startswith(DELIVERY_FEE_TYPE)}
        try:
            fees, fees_error = handbook_fees(), ""
        except Exception:  # 读不到业务手册只影响勾选，不影响看规则
            fees, fees_error = [], "业务手册的计算规则暂时读不到，请稍后重新打开。"
        return {"rules": rules, "drivers": drivers, "handbook_fees": fees, "handbook_fees_error": fees_error,
                "ronghui_types": sorted(known), "settings_value_added_types": settings["value_added_types"]}

    def handbook_fees() -> list[dict[str, str]]:
        """业务手册“计算规则”里已生效的费用（每种费用一项），供勾选算给司机的增值费（2026-12-04）。"""
        if handbook_fees_provider is None:
            return []
        fees: dict[str, str] = {}
        for record in handbook_fees_provider() or ():
            kind, name = str(record.get("fee_kind") or ""), str(record.get("fee_name") or "")
            if kind and name:
                fees[kind] = name
        return [{"fee_kind": kind, "fee_name": name} for kind, name in sorted(fees.items(), key=lambda pair: pair[1])]

    @router.get("/rules")
    async def list_rules(request: Request):
        admin_provider(request)
        return await run(lambda: run_in_threadpool(rules_view))

    @router.get("/ronghui-types")
    async def ronghui_types(request: Request):
        """派送费规则选增值费对应的融辉结算类型（2026-12-06）：每次打开都从原站读完整列表和近三个月各类型合计，
        只给“付”开头、不以“付派送费”开头的；近期结过钱的排前面。读不到就说明原因，不给旧列表。"""
        actor = admin_provider(request)

        async def work() -> dict[str, Any]:
            if balance_types_reader is None:
                raise FinanceError("DELIVERY_TYPES_UNAVAILABLE", "融辉结算类型暂时读不到，可以直接输入类型名。", http_status=503)
            return ronghui_type_options(await balance_types_reader(actor))

        return await run(work)

    @router.post("/rules/trial")
    async def trial(request: Request):
        """试算：按表单内容算每段示例金额，给了结算重量再算这一单的派送费；不保存。"""
        admin_provider(request)
        body = _dict(await request.json())

        def work() -> dict[str, Any]:
            form = body.get("rule")
            weight = body.get("settlement_weight")
            if set(body) - {"rule", "settlement_weight"} or not isinstance(form, dict):
                raise FinanceValidationError("试算内容无效。")
            parsed = parse_rule_form({"effective_from": _today().isoformat(), **form})
            result: dict[str, Any] = {"examples": segment_examples(parsed)}
            if weight is None or not str(weight).strip():
                return result
            try:
                number = Decimal(str(weight).strip())
            except Exception:
                raise FinanceValidationError("结算重量不是有效数字。") from None
            if not number.is_finite() or number < 0 or number > 100000:
                raise FinanceValidationError("结算重量必须在 0 到 100000 之间。")
            amount, steps = delivery_fee({"content": parsed["content"]}, number)
            return {**result, "amount": format(amount, "f"), "steps": steps}

        return await run(lambda: run_in_threadpool(work))

    @router.post("/rules")
    async def create_rule(request: Request):
        actor = super_admin_provider(request)
        body = _dict(await request.json())

        def work() -> dict[str, Any]:
            form = {key: value for key, value in body.items() if key != "request_id"}
            result = finance().create_delivery_rule(form, request_id=body.get("request_id"), actor=_finance_actor(actor))
            return {**result, **rules_view()}

        return await run(lambda: run_in_threadpool(work))

    @router.post("/rules/reprice/preview")
    async def preview_reprice(request: Request):
        super_admin_provider(request)
        body = _dict(await request.json())
        body.pop("request_id", None)
        return await run(lambda: run_in_threadpool(lambda: finance().preview_delivery_reprice(body)))

    @router.post("/rules/reprice")
    async def reprice(request: Request):
        actor = super_admin_provider(request)
        body = _dict(await request.json())
        request_id = body.pop("request_id", None)
        return await run(lambda: run_in_threadpool(lambda: finance().reprice_delivery_fees(
            body, request_id=request_id, actor=_finance_actor(actor))))

    @router.post("/rules/{rule_id}/effective-date/preview")
    async def preview_rule_date(rule_id: int, request: Request):
        super_admin_provider(request)
        body = _dict(await request.json())
        body.pop("request_id", None)
        return await run(lambda: run_in_threadpool(lambda: finance().preview_delivery_rule_date(rule_id, body)))

    @router.post("/rules/{rule_id}/effective-date")
    async def change_rule_date(rule_id: int, request: Request):
        actor = super_admin_provider(request)
        body = _dict(await request.json())
        request_id = body.pop("request_id", None)
        return await run(lambda: run_in_threadpool(lambda: finance().update_delivery_rule_date(
            rule_id, body, request_id=request_id, actor=_finance_actor(actor))))

    @router.post("/rules/{rule_id}/value-added")
    async def rule_value_added(rule_id: int, request: Request):
        actor = super_admin_provider(request)
        body = _dict(await request.json())

        def work() -> dict[str, Any]:
            payload = {key: value for key, value in body.items() if key != "request_id"}
            result = finance().update_delivery_rule_value_added(rule_id, payload, request_id=body.get("request_id"),
                                                                actor=_finance_actor(actor))
            return {**result, **rules_view()}

        return await run(lambda: run_in_threadpool(work))

    @router.post("/rules/{rule_id}/retire")
    async def retire_rule(rule_id: int, request: Request):
        actor = super_admin_provider(request)
        body = _dict(await request.json())

        def work() -> dict[str, Any]:
            payload = {key: value for key, value in body.items() if key != "request_id"}
            result = finance().retire_delivery_rule(rule_id, payload, request_id=body.get("request_id"),
                                                    actor=_finance_actor(actor))
            return {**result, **rules_view()}

        return await run(lambda: run_in_threadpool(work))

    @router.get("/settings")
    async def get_settings(request: Request):
        admin_provider(request)
        return await run(lambda: run_in_threadpool(lambda: finance().delivery_settings()))

    @router.post("/settings")
    async def save_settings(request: Request):
        actor = super_admin_provider(request)
        body = _dict(await request.json())

        def work() -> dict[str, Any]:
            payload = {key: value for key, value in body.items() if key != "request_id"}
            return finance().save_delivery_settings(payload, request_id=body.get("request_id"),
                                                    actor=_finance_actor(actor))

        return await run(lambda: run_in_threadpool(work))

    return router


def ronghui_type_options(data: Mapping[str, Any]) -> dict[str, Any]:
    """原站类型列表 → 下拉选项：只要“付”开头、不以“付派送费”开头的；近三个月结过钱的按金额从大到小排前面。"""
    types, recent = data.get("types"), data.get("recent")
    if not isinstance(types, list) or not isinstance(recent, Mapping):
        raise FinanceError("DELIVERY_TYPES_UNAVAILABLE", "融辉结算类型读取结果格式不对，可以直接输入类型名。", http_status=502)
    names = [str(kind).strip() for kind in types if str(kind).strip().startswith("付")
             and not str(kind).strip().startswith(DELIVERY_FEE_TYPE)]
    amounts = {str(kind).strip(): Decimal(str(value)) for kind, value in recent.items()}
    used = sorted((kind for kind in dict.fromkeys(names) if kind in amounts), key=lambda kind: (-abs(amounts[kind]), kind))
    unused = [kind for kind in dict.fromkeys(names) if kind not in amounts]
    return {"options": [{"type": kind, "recent_amount": format(amounts[kind], "f")} for kind in used]
            + [{"type": kind, "recent_amount": None} for kind in unused],
            "recent_start": data.get("recent_start"), "recent_end": data.get("recent_end"),
            "fetched_at": data.get("fetched_at")}


def balance_types_reader_for(business_service: Any) -> Callable[[Any], Awaitable[dict[str, Any]]]:
    """融辉结算类型列表经普通业务接口读取（大祥S站账号、按本人身份）；失败说明原因。"""

    async def read(actor: Any) -> dict[str, Any]:
        try:
            result = await business_service.invoke(
                "delivery-bill-balance-types", {"account_id": SETTLEMENT_ACCOUNT_ID},
                principal={"actor_id": actor.actor_id, "roles": list(actor.roles)}, request_id=str(uuid.uuid4()),
                timeout_sec=BALANCE_TYPES_TIMEOUT)
        except DirectBusinessError as exc:
            raise FinanceError(exc.code, f"融辉结算类型读取失败：{exc}", http_status=502) from exc
        data = result.get("data") if result.get("ok") else None
        if not isinstance(data, dict) or not isinstance(data.get("types"), list):
            error = result.get("error")
            message = (error.get("message") if isinstance(error, dict) else error) or "请稍后重试。"
            raise FinanceError("DELIVERY_TYPES_UNAVAILABLE", f"融辉结算类型读取失败：{message}", http_status=502)
        return data

    return read


def settlement_reader_for(business_service: Any) -> Callable[..., Awaitable[dict[str, Any]]]:
    """融辉结算明细经普通业务接口读取（登记账号使用、按本人身份）；失败原样说明原因，不给旧数据。"""

    async def read(codes: list[str], actor: Any, *, method_check_codes: list[str] | None = None) -> dict[str, Any]:
        params = {"account_id": SETTLEMENT_ACCOUNT_ID, "codes": codes}
        if method_check_codes:
            params["method_check_codes"] = method_check_codes
        try:
            result = await business_service.invoke(
                "delivery-bill-settlements", params,
                principal={"actor_id": actor.actor_id, "roles": list(actor.roles)}, request_id=str(uuid.uuid4()),
                timeout_sec=SETTLEMENT_TIMEOUT)
        except DirectBusinessError as exc:
            raise FinanceError(exc.code, f"融辉结算明细读取失败：{exc}", http_status=502) from exc
        data = result.get("data") if result.get("ok") else None
        if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
            error = result.get("error")
            message = (error.get("message") if isinstance(error, dict) else error) or "融辉结算明细读取失败，请稍后重试。"
            raise FinanceError("DELIVERY_SETTLEMENT_UNAVAILABLE", f"融辉结算明细读取失败：{message}", http_status=502)
        return data

    return read
