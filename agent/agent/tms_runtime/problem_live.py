"""问题件实时读取（2026-12-04 用户定：问题件只认原平台一个来源，不再采集进博益）。

客服 AI 建议、存案例、首页“待确认”、问题件自动回复候选与学习扫描都从这里读原平台，
用的是问题件处理页同一个查询（``customer_service_problem`` 的 ``_ronghui_query`` / ``_yunda_query``）：

- 每个账号“发布给我的”最近 ``OPEN_WINDOW_DAYS`` 天：融辉“收到问题件查询”全部记录（含操作场账号口径），
  韵达“问题件查询”发布给我的未完结（未处理/处理中）记录。结果只在进程内留 ``CACHE_TTL_SEC`` 秒供几处共用，不落库；
- 单条：先看这份短缓存，没有（或要求现读）就按运单号在原平台现查，再按原平台编号对上；
- 读不到就抛出原因，不用旧数据，也不猜。
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Mapping, Sequence

from shared import read_performance as metrics
from agent.tms_runtime.errors import TMSAuthStateError
from agent.tms_runtime.scripts import customer_service_problem as problem_page

CACHE_TTL_SEC = 55
OPEN_WINDOW_DAYS = 30
"""等待回复的问题件按登记/发布日期往回看这么多天。"""
READ_ONE_WINDOW_DAYS = 60
PAGE_SIZE = 200
MAX_ROWS = 3000
YUNDA_OPEN_STATUSES = ("0", "1")
_FIELDS = ("platform", "account_id", "account_label", "source_direction", "external_id", "waybill_no", "status",
           "problem_type", "problem_text", "reply_text", "registered_at", "registered_site", "updated_at")

DescribeAccount = Callable[[str], Mapping[str, str]]


class ProblemReadError(RuntimeError):
    """原平台没读到；消息直接给用户看。"""


def _today() -> dt.date:
    return dt.datetime.now(problem_page.SHANGHAI_TZ).date()


def _record(row: Mapping[str, Any], *, login_site: str = "") -> dict[str, Any]:
    record = {field: str(row.get(field) or "") for field in _FIELDS}
    raw = row.get("raw") if isinstance(row.get("raw"), Mapping) else {}
    # 融辉问题件只有通知网点能回复（原页规则，shared/problem_reply_rules.py）：学习扫描用它确认是我方回的。
    record["notify_site"] = str(raw.get("SEND_SITE") or "").strip()
    record["login_site"] = login_site
    return record


def _login_site(session: Any) -> str:
    return str(problem_page._read_user_info_cookie(session).get("loginSiteName") or "").strip()


class LiveProblems:
    def __init__(self, describe_account: DescribeAccount, *, labels: Mapping[str, str] | None = None,
                 open_session: Callable[[str, str], Any] | None = None, clock: Callable[[], float] = time.time) -> None:
        self._describe = describe_account
        self._labels = dict(labels or {})
        self._open_session = open_session or (lambda system, profile: problem_page._build_session(
            system, {"session_profile": profile}))
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._account_locks: dict[str, threading.Lock] = {}

    # -- accounts ---------------------------------------------------------------------------

    def _descriptor(self, account_id: str) -> dict[str, str]:
        try:
            descriptor = dict(self._describe(account_id))
        except Exception as exc:  # noqa: BLE001 - the account registry's own reason
            raise ProblemReadError(f"业务账号 {account_id} 不可用：{exc}") from exc
        system = str(descriptor.get("system") or "").lower()
        if system not in {"ronghui", "yunda"} or str(descriptor.get("account_id") or "") != account_id:
            raise ProblemReadError(f"业务账号 {account_id} 不是融辉或韵达账号。")
        return {"account_id": account_id, "system": system, "session_profile": str(descriptor.get("session_profile") or "")}

    def _with_session(self, descriptor: Mapping[str, str], work: Callable[[Any], Any]) -> Any:
        session = self._open_session(descriptor["system"], descriptor["session_profile"])
        try:
            return work(session)
        except TMSAuthStateError as exc:
            raise ProblemReadError(f"{self._label(descriptor['account_id'])}登录已失效，请到业务账号重新登录。") from exc
        except problem_page.CustomerServiceProblemError as exc:
            raise ProblemReadError(f"{self._label(descriptor['account_id'])}：{exc}") from exc
        finally:
            close = getattr(session, "close", None)
            if callable(close):
                close()

    def _label(self, account_id: str) -> str:
        return self._labels.get(account_id, account_id)

    def _query(self, session: Any, descriptor: Mapping[str, str], filters: Mapping[str, Any]) -> list[dict[str, Any]]:
        """All pages of one query of the problem page, as normalized rows."""
        query = problem_page._ronghui_query if descriptor["system"] == "ronghui" else problem_page._yunda_query
        rows: list[dict[str, Any]] = []
        page = 1
        while True:
            result = query(session, {"filters": {**filters, "page": page, "page_size": PAGE_SIZE, "rows": PAGE_SIZE},
                                     "account_id": descriptor["account_id"],
                                     "account_label": self._label(descriptor["account_id"])})
            batch = list(result.get("rows") or [])
            rows.extend(batch)
            stats = result.get("stats") or {}
            total = stats.get("total")
            if not isinstance(total, int) or isinstance(total, bool):
                raise ProblemReadError(f"{self._label(descriptor['account_id'])}：原平台没有返回问题件总数，请打开原系统核对。")
            if total > MAX_ROWS:
                raise ProblemReadError(f"{self._label(descriptor['account_id'])}：问题件超过 {MAX_ROWS} 条，请打开原系统处理。")
            # 融辉可能整页都是被操作场规则排除的下属网点记录，原平台总数仍包含这些记录。
            if page * PAGE_SIZE >= total or (not batch and not stats.get("site_hidden")):
                return rows
            page += 1

    # -- published to me, shared short cache ------------------------------------------------

    def _read_account(self, account_id: str) -> list[dict[str, Any]]:
        descriptor = self._descriptor(account_id)
        end = _today()
        start = end - dt.timedelta(days=OPEN_WINDOW_DAYS - 1)
        window = {"date_from": start.isoformat(), "date_to": end.isoformat()}
        if descriptor["system"] == "ronghui":
            def work(session: Any) -> list[dict[str, Any]]:
                login_site = _login_site(session)
                with problem_page.menu_read_scope(session):
                    return [_record(row, login_site=login_site)
                            for row in self._query(session, descriptor, {"direction": "received", **window})]
        else:
            # 韵达“问题件查询”里发布给我的（issuer_site=1）、按发布时间（time=1）、未完结（未处理/处理中），
            # 与消息中心同一组条件（monitoring_yunda.PROBLEM_OPEN_STATUSES）。
            def work(session: Any) -> list[dict[str, Any]]:
                merged: dict[str, dict[str, Any]] = {}
                for status in YUNDA_OPEN_STATUSES:
                    for row in self._query(session, descriptor, {"direction": "query", "issuer_site": "1", "time": "1",
                                                                 "prob_status": status, **window}):
                        merged.setdefault(str(row.get("external_id") or ""), _record(row))
                return list(merged.values())
        return self._with_session(descriptor, work)

    def _account_rows(self, account_id: str, fresh: bool) -> list[dict[str, Any]]:
        with self._lock:
            cached = self._cache.get(account_id)
            if cached and not fresh and self._clock() - cached[0] <= CACHE_TTL_SEC:
                return cached[1]
            lock = self._account_locks.setdefault(account_id, threading.Lock())
            started = self._clock()
        with lock:
            with self._lock:
                cached = self._cache.get(account_id)
                # Someone else finished a read while this caller waited: share it.
                if cached and cached[0] >= started:
                    return cached[1]
            rows = self._read_account(account_id)
            with self._lock:
                self._cache[account_id] = (self._clock(), rows)
            return rows

    def open_problems(self, account_ids: Sequence[str], fresh: bool = False) -> dict[str, Any]:
        """Every listed account's “published to me” problems; one failing account is reported, not hidden."""
        accounts = list(dict.fromkeys(str(item) for item in account_ids if str(item or "").strip()))
        records: list[dict[str, Any]] = []
        failures: list[dict[str, str]] = []
        if not accounts:
            return {"records": records, "failures": failures}
        with ThreadPoolExecutor(max_workers=min(5, len(accounts)), thread_name_prefix="problem-live") as executor:
            futures = {
                account: executor.submit(metrics.measured_worker(f"pending_account_{i}_ms", self._account_rows,
                                                                 account, fresh))
                for i, account in enumerate(accounts)
            }
        for account, future in futures.items():
            try:
                records.extend(dict(row) for row in future.result())
            except ProblemReadError as exc:
                failures.append({"account_id": account, "message": str(exc)})
            except Exception as exc:  # noqa: BLE001 - one account never hides the others
                failures.append({"account_id": account, "message": f"{self._label(account)}：读取失败（{type(exc).__name__}）"})
        return {"records": records, "failures": failures}

    # -- one problem --------------------------------------------------------------------------

    def read(self, ref: Mapping[str, str], fresh: bool = False) -> dict[str, Any]:
        account_id, external_id, direction = ref["account_id"], ref["external_id"], ref["source_direction"]
        if not fresh:
            with self._lock:
                cached = self._cache.get(account_id)
                rows = cached[1] if cached and self._clock() - cached[0] <= CACHE_TTL_SEC else []
            for row in rows:
                if (row["external_id"], row["source_direction"]) == (external_id, direction):
                    return dict(row)
        waybill_no = str(ref.get("waybill_no") or "").strip()
        if not waybill_no:
            raise ProblemReadError("这条问题件缺少运单号，无法到原平台查询，请刷新后重试。")
        descriptor = self._descriptor(account_id)
        end = _today()
        registered = str(ref.get("registered_at") or "")[:10].replace("/", "-")
        try:
            start = min(dt.date.fromisoformat(registered), end)
        except ValueError:
            start = end - dt.timedelta(days=READ_ONE_WINDOW_DAYS - 1)
        filters = {"direction": direction, "q": waybill_no, "date_from": start.isoformat(), "date_to": end.isoformat()}

        def work(session: Any) -> list[dict[str, Any]]:
            login_site = _login_site(session) if descriptor["system"] == "ronghui" else ""
            return [_record(row, login_site=login_site) for row in self._query(session, descriptor, filters)]

        matches = [row for row in self._with_session(descriptor, work)
                   if (row["external_id"], row["source_direction"]) == (external_id, direction)]
        if len(matches) != 1:
            raise ProblemReadError("原平台按运单号查不到这条问题件（可能已被删除或超出查询范围），请刷新后重试。")
        return matches[0]

    # -- learning scan --------------------------------------------------------------------------

    def own_replies(self, account_ids: Sequence[str], days: int) -> dict[str, Any]:
        """融辉“收到问题件”里我方（通知网点＝登录网点，原页只有通知网点能回复）最近 ``days`` 天在原站回复过的问题件。

        韵达暂不收：原平台回复记录里分辨“哪个网点回的”的字段还没有按原页核实（2026-12-04）。
        """
        ronghui = [account for account in account_ids if self._descriptor_system(account) == "ronghui"]
        result = self.open_problems(ronghui, True)
        since = (_today() - dt.timedelta(days=max(1, int(days)) - 1)).isoformat()
        records = []
        for record in result["records"]:
            replied_on = record["updated_at"][:10].replace("/", "-")
            ours = bool(record["login_site"]) and record["notify_site"] == record["login_site"]
            if record["reply_text"].strip() and ours and replied_on >= since:
                records.append(record)
        return {"records": records, "failures": result["failures"]}

    def _descriptor_system(self, account_id: str) -> str:
        try:
            return self._descriptor(account_id)["system"]
        except ProblemReadError:
            return "ronghui"  # let the read report the account's own failure


__all__ = ["CACHE_TTL_SEC", "LiveProblems", "OPEN_WINDOW_DAYS", "ProblemReadError"]
