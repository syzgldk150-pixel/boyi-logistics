"""Direct, database-first send-waybill refresh; never starts a nightly plugin.

The provider resolver is host-owned and must resolve a reviewed source and its
current access binding. Missing scope evidence is a visible partial-data result,
not permission to declare a platform-wide snapshot complete.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Mapping

from shared.waybill_source_coverage import WaybillSourceRepository, WaybillSourceScope, coverage_satisfies
from agent.tms_runtime.mcp_contracts import WAYBILL_QUERY_KEYS
from agent.tms_runtime.direct_execution import call_blocking

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class WaybillQuerySource:
    scope: WaybillSourceScope
    # Full page collection and normalization; must return real source_record_id.
    fetch_day: Callable[[date], tuple[list[dict[str, Any]], int]]
    fetch_exact: Callable[[str], list[dict[str, Any]]] | None = None


class DirectWaybillQueryService:
    def __init__(self, repository: WaybillSourceRepository,
                 source_resolver: Callable[[str], WaybillQuerySource], *, prepare_sources=None, read_lifecycle=None):
        self.repository = repository
        self.source_resolver = source_resolver
        self.prepare_sources = prepare_sources
        self.read_lifecycle = read_lifecycle

    async def __call__(self, params: Mapping[str, Any], timeout_sec: int) -> dict[str, Any]:
        resolver = self.source_resolver
        accounts = ()
        if self.prepare_sources is not None:
            provider = params.get("source", "all")
            if provider not in {"all", "ronghui", "yunda"}:
                raise ValueError("unsupported waybill query source")
            # Catalog and account reads hit the cross-region database; keep them off the event loop.
            providers = ["ronghui", "yunda"] if provider == "all" else [provider]
            accounts, resolver = await call_blocking(lambda: self.prepare_sources(providers),
                                                     timeout_sec=max(1, min(int(timeout_sec), 30)))

        async def work():
            return await call_blocking(lambda: self.query(dict(params), timeout_sec=timeout_sec,
                source_resolver=resolver), timeout_sec=timeout_sec)

        if self.prepare_sources is not None:
            if self.read_lifecycle is None:
                raise ValueError("WAYBILL_READ_LIFECYCLE_REQUIRED")
            return await self.read_lifecycle.call_read(operation="send-waybills-provider-query",
                account_ids=accounts, handler=work)
        return await work()

    def query(self, params: dict[str, Any], *, timeout_sec: int = 90, source_resolver=None) -> dict[str, Any]:
        if set(params) - WAYBILL_QUERY_KEYS:
            raise ValueError("unsupported waybill query parameter")
        provider = str(params.get("source") or "all")
        if provider not in {"all", "ronghui", "yunda"}:
            raise ValueError("unsupported waybill query source")
        if type(params.get("force_refresh", False)) is not bool:
            raise ValueError("force_refresh must be boolean")
        wanted = str(params.get("waybill_no") or "").strip()
        if len(wanted) > 128:
            raise ValueError("waybill identity is too long")
        started = datetime.now(timezone.utc)
        deadline = started + timedelta(seconds=max(1, min(int(timeout_sec), 180)))
        start = date.fromisoformat(str(params["date_from"])) if params.get("date_from") else None
        end = date.fromisoformat(str(params["date_to"])) if params.get("date_to") else start
        if start is None and not wanted:
            raise ValueError("waybill query requires a date range or exact identity")
        if start and (end is None or end < start or (end-start).days >= 31):
            raise ValueError("waybill date range must be within 31 days")
        if wanted and not params.get("force_refresh"):
            cached = self.repository.read_cached(source=provider, date_from=start, date_to=end, waybill_no=wanted)
            if cached["total"] == 1:
                return {"ok": True, "complete": True, "data_status": "cached_exact",
                        "publications": [], "errors": [], "data": cached}

        def refresh(source: str) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
            publications: list[dict[str, Any]] = []
            try:
                resolved = (source_resolver or self.source_resolver)(source)
                # A platform may map to several accounts (one per synced site).
                bindings = list(resolved) if isinstance(resolved, tuple) else [resolved]
                if not bindings or any(not isinstance(binding, WaybillQuerySource)
                                       or binding.scope.source != source for binding in bindings):
                    raise ValueError("WAYBILL_SOURCE_SCOPE_UNVERIFIED")
                # One connection per provider for its whole refresh.
                with self.repository.session() as repository:
                    if wanted:
                        matched = None
                        for binding in bindings:
                            if binding.fetch_exact is None:
                                raise ValueError("WAYBILL_EXACT_QUERY_UNAVAILABLE")
                            try:
                                records = binding.fetch_exact(wanted)
                            except ValueError as exc:
                                if str(exc) == "WAYBILL_EXACT_QUERY_OUT_OF_SCOPE":
                                    continue
                                raise
                            matched = binding
                            break
                        if matched is None:
                            raise ValueError("WAYBILL_EXACT_QUERY_OUT_OF_SCOPE")
                        if any(str(row.get("waybill_no") or "").strip() != wanted for row in records):
                            raise ValueError("WAYBILL_EXACT_QUERY_IDENTITY_MISMATCH")
                        by_day: dict[date, list[dict[str, Any]]] = {}
                        for row in records:
                            by_day.setdefault(date.fromisoformat(row["open_date"]), []).append(row)
                        for day, values in by_day.items():
                            if datetime.now(timezone.utc) > deadline:
                                raise ValueError("WAYBILL_QUERY_TIMEOUT_BEFORE_PUBLISH")
                            publications.append(repository.publish(values, scope=matched.scope,
                                business_date=day, captured_at=started, complete=False))
                        return publications, []
                    days = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
                    plans = []
                    for binding in bindings:
                        coverage = repository.coverage_range(binding.scope, start, end)
                        plans.append([(day, params.get("force_refresh") or not coverage_satisfies(
                            coverage.get(day), binding.scope, day, requested_at=started)) for day in days])

                    def fetch(binding: WaybillQuerySource, plan) -> tuple[list[tuple], Exception | None]:
                        # One account's days stay sequential: no extra load on any platform account.
                        fetched = []
                        try:
                            for day, needed in plan:
                                if needed:
                                    observed = datetime.now(timezone.utc)
                                    fetched.append((day, observed, *binding.fetch_day(day)))
                                else:
                                    fetched.append((day, None, None, None))
                        except Exception as exc:  # published below in order, then reported
                            return fetched, exc
                        return fetched, None

                    if len(bindings) > 1:
                        # Accounts of one platform (one per synced site) are fetched in
                        # parallel; publishing below stays sequential on one connection.
                        with ThreadPoolExecutor(max_workers=len(bindings),
                                                thread_name_prefix="waybill-account") as pool:
                            outcomes = list(pool.map(fetch, bindings, plans))
                    else:
                        outcomes = [fetch(bindings[0], plans[0])]
                    # A failed account still lets the other accounts' fetched days publish.
                    first_failure = next((failure for _fetched, failure in outcomes if failure is not None), None)
                    for binding, (fetched, _failure) in zip(bindings, outcomes):
                        for day, observed, records, total in fetched:
                            if observed is None:
                                publications.append({"source": source, "target_date": day.isoformat(),
                                                     "complete": True, "from_database": True})
                                continue
                            if datetime.now(timezone.utc) > deadline:
                                raise ValueError("WAYBILL_QUERY_TIMEOUT_BEFORE_PUBLISH")
                            publications.append(repository.publish(records, scope=binding.scope,
                                business_date=day, captured_at=observed, complete=True, expected_total=total))
                    if first_failure is not None:
                        raise first_failure
            except Exception as exc:
                # No raw provider response, credentials or arbitrary error text:
                # only our own codes, a login state code and the exception class.
                code = str(exc) if str(exc).startswith("WAYBILL_") and str(exc).replace("_", "").isalnum() else "WAYBILL_SOURCE_QUERY_FAILED"
                auth_code = str(getattr(exc, "code", "") or "")
                if code == "WAYBILL_SOURCE_QUERY_FAILED" and auth_code.startswith("AUTH_"):
                    code = "WAYBILL_SOURCE_LOGIN_REQUIRED"
                reason = _failure_reason(exc)
                LOGGER.warning("send-waybills-query source failed source=%s code=%s reason=%s", source, code, reason)
                return publications, [{"source": source, "code": code, "reason": reason}]
            return publications, []

        sources = ["ronghui", "yunda"] if provider == "all" else [provider]
        if len(sources) > 1:
            # Different platforms, accounts and connections: their wall times
            # no longer add up. Results keep the fixed source order.
            with ThreadPoolExecutor(max_workers=len(sources), thread_name_prefix="waybill-source") as pool:
                outcomes = list(pool.map(refresh, sources))
        else:
            outcomes = [refresh(sources[0])]
        publications = [item for published, _errors in outcomes for item in published]
        errors = [item for _published, failures in outcomes for item in failures]
        cached = self.repository.read_cached(source=provider, date_from=start, date_to=end, waybill_no=wanted)
        return {"ok": not errors, "complete": not errors, "publications": publications, "data": cached,
                "coverage_kind": "current_query_profile", "all_organization_complete": False,
                "errors": errors, "data_status": "complete" if not errors else "partial",
                "error_code": errors[0]["code"] if errors else "",
                "error": "原平台数据未完整更新，列表仅展示本地已保存数据。" if errors else ""}


def _failure_reason(exc: BaseException) -> str:
    """Exception class plus, for an HTTP error, its status and endpoint file name.

    Only these safe parts: never the message, query string or response body.
    """
    parts = [type(exc).__name__]
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(status, int):
        parts.append(str(status))
        url = str(getattr(getattr(response, "request", None), "url", "") or getattr(response, "url", "") or "")
        tail = url.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
        if tail and all(ch.isalnum() or ch in "._-" for ch in tail):
            parts.append(tail[:60])
    return " ".join(parts)


def build_direct_waybill_query_service(*, connection_factory, source_resolver=None,
                                      prepare_sources=None, read_lifecycle=None):
    """Composition entry for main; absent proof is an explicit source problem.

    A resolver is host code, never supplied by a browser or plugin. It must
    verify the active account and upstream data/permission scope before returning
    WaybillQuerySource. See build_reviewed_provider_source for real collectors.
    """
    if source_resolver is None:
        def source_resolver(_provider):
            raise ValueError("WAYBILL_SOURCE_SCOPE_UNVERIFIED")
    return DirectWaybillQueryService(WaybillSourceRepository(connection_factory), source_resolver,
        prepare_sources=prepare_sources, read_lifecycle=read_lifecycle)
