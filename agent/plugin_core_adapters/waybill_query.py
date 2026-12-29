"""Host composition for reviewed native waybill collectors and SQL publication."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timezone
from typing import Any, Callable, Mapping

from agent.send_waybills_business import WaybillQuerySource
from shared.waybill_source_coverage import WaybillSourceRepository, WaybillSourceScope


@contextmanager
def waybill_connection():
    from tools.phase7_mysql_store import _connect
    connection = _connect()
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def resolve_source_scope(source: str, account_id: str) -> WaybillSourceScope:
    """Observe the exact active binding's current upstream query profile."""
    from agent.tms_runtime.account_manager import get_account_manager
    from plugin_core_adapters.waybill_query_scope import observe_query_scope, source_session
    descriptor = get_account_manager().require_active_binding_descriptor(account_id)
    if descriptor["system"] != source:
        raise ValueError("WAYBILL_ACCOUNT_BINDING_MISMATCH")
    session = source_session(descriptor)
    try:
        return observe_query_scope(source, account_id, session)
    finally:
        session.close()


RONGHUI_SEND_SYNC_PLUGIN = "sync_daily_send_orders_v2"
RONGHUI_SEND_SYNC_ACCOUNT_ROLE = "daily_send_source"


def ronghui_send_sync_accounts(catalog) -> tuple[str, ...]:
    """Ronghui accounts of the enabled nightly send-order sync instances.

    Page refreshes follow exactly the sites the business syncs; the general
    default account may see other branches and is not used for Ronghui.
    """
    accounts = set()
    # One snapshot connection for the whole listing: outside a read scope every
    # project opens its own cross-region connection and the refresh timed out.
    with catalog.read_scope():
        entries = catalog.list(include_disabled=False)
    for entry in entries:
        if entry.plugin_id != RONGHUI_SEND_SYNC_PLUGIN:
            continue
        account_id = dict(entry.account_bindings).get(RONGHUI_SEND_SYNC_ACCOUNT_ROLE)
        if not isinstance(account_id, str) or not account_id.strip():
            raise ValueError("WAYBILL_ACCOUNT_BINDING_UNAVAILABLE")
        accounts.add(account_id)
    return tuple(sorted(accounts))


def prepare_waybill_sources(providers, *, catalog=None, fresh=False, only_account=None):
    accounts, resolve, _ = _prepare_sources(providers, catalog=catalog, fresh=fresh, only_account=only_account)
    return accounts, resolve


def prepare_shipping_sources(source, account, *, catalog):
    """Expose notes only for accounts selected from this same registry snapshot."""
    accounts, resolve, available = _prepare_sources([source], catalog=catalog, fresh=True, only_account=account, finance_shipping=True)
    names = {}
    if account is None:
        for row in available:
            key = row["account_id"]
            if key not in accounts:
                continue
            if key in names or row["system"] != source or row["is_active"] is not True:
                raise ValueError("WAYBILL_ACCOUNT_BINDING_MISMATCH")
            names[key] = row["name"].strip() or key
        if len(names) != len(accounts):
            raise ValueError("WAYBILL_ACCOUNT_BINDING_UNAVAILABLE")
    return accounts, resolve, names


def _prepare_sources(providers, *, catalog, fresh, only_account, finance_shipping=False):
    """Bind actual configured accounts before network I/O and credential admission.

    With a catalog, Ronghui uses every enabled send-order sync account and each
    one keeps only waybills sent by its own login site.
    """
    from agent.tms_runtime.account_manager import get_account_manager
    from plugin_core_adapters.waybill_query_scope import observe_query_scope, source_session
    manager = get_account_manager()
    available = manager.list_accounts(include_status=False)
    bindings, failures = {}, {}
    for provider in providers:
        if provider == "ronghui" and catalog is not None:
            try:
                account_ids = ronghui_send_sync_accounts(catalog)
            except ValueError as exc:
                failures[provider] = str(exc)
                continue
            if only_account:
                account_ids = tuple(item for item in account_ids if item == only_account)
            if not account_ids:
                failures[provider] = "WAYBILL_ACCOUNT_BINDING_UNAVAILABLE"
                continue
            bindings[provider] = [manager.require_active_binding_descriptor(item) for item in account_ids]
            continue
        candidates = [row for row in available if row.get("system") == provider
                      and row.get("account_purpose", "general") == "general"
                      and row.get("is_active") is True and row.get("is_default") is True]
        if len(candidates) != 1 or (only_account and candidates[0]["account_id"] != only_account):
            failures[provider] = "WAYBILL_ACCOUNT_BINDING_UNAVAILABLE"
            continue
        bindings[provider] = manager.require_active_binding_descriptor(candidates[0]["account_id"])

    def bind(provider, descriptor, *, own_site_only):
        if provider == "best":
            return _best_shipping_source(manager, descriptor)

        def observe():
            if manager.require_active_binding_descriptor(descriptor["account_id"]) != descriptor:
                raise ValueError("WAYBILL_ACCOUNT_BINDING_CHANGED")
            session = source_session(descriptor)
            try:
                return observe_query_scope(provider, descriptor["account_id"], session)
            finally:
                session.close()

        return build_reviewed_provider_source(scope=observe(), descriptor=descriptor, verify_scope=observe,
                                              own_site_only=own_site_only, fresh=fresh, finance_shipping=finance_shipping)

    def resolve(provider):
        if provider in failures or provider not in bindings:
            raise ValueError(failures.get(provider, "WAYBILL_ACCOUNT_BINDING_UNAVAILABLE"))
        descriptor = bindings[provider]
        if isinstance(descriptor, list):
            return tuple(bind(provider, item, own_site_only=True) for item in descriptor)
        return bind(provider, descriptor, own_site_only=False)

    accounts = [item for value in bindings.values() for item in (value if isinstance(value, list) else [value])]
    return tuple(sorted(item["account_id"] for item in accounts)), resolve, available


def _best_shipping_source(manager, descriptor):
    """Use the same active BEST binding for the site check and the complete parcel list."""
    from agent.tms_runtime.scripts import best_send_waybills
    from agent.tms_runtime.session_broker import get_session_broker

    account = descriptor["account_id"]
    profile = descriptor.get("session_profile")
    if descriptor.get("system") != "best" or not isinstance(profile, str) or not profile.startswith("best_"):
        raise ValueError("WAYBILL_ACCOUNT_BINDING_MISMATCH")
    broker = get_session_broker(profile)

    def observe():
        if manager.require_active_binding_descriptor(account) != descriptor:
            raise ValueError("WAYBILL_ACCOUNT_BINDING_CHANGED")
        return best_send_waybills.current_site(broker)

    site = observe()

    def collect(day):
        if observe() != site:
            raise ValueError("WAYBILL_SOURCE_SCOPE_CHANGED")
        rows = best_send_waybills.collect_day(broker, day, site)
        if observe() != site:
            raise ValueError("WAYBILL_SOURCE_SCOPE_CHANGED")
        return rows

    return WaybillQuerySource(WaybillSourceScope("best", "best:trans-order", "site:" + site, account), collect)


def publish_collected_waybills(records, *, source, target_date, account_id,
                              complete, scope_resolver=None, connection_factory=None):
    """One SQL path shared by nightly collectors and partial refreshes.

    Without source evidence no mutation is made, including no legacy day-wide
    replacement. The caller receives an explicit partial result.
    """
    resolver = scope_resolver or resolve_source_scope
    try:
        scope = resolver(source, account_id)
        if not isinstance(scope, WaybillSourceScope) or scope.source != source or scope.account_id != account_id:
            raise ValueError("WAYBILL_SOURCE_SCOPE_UNVERIFIED")
    except ValueError:
        return {"ok": False, "complete": False, "partial": True,
                "error_code": "WAYBILL_SOURCE_SCOPE_UNVERIFIED", "upserted": 0,
                "creates": 0, "updates": 0, "deleted_stale": 0}
    normalized = [{**row, "source_record_id": row["waybill_no"]} for row in records]
    day = date.fromisoformat(str(target_date))
    observed = datetime.now(timezone.utc)
    repository = WaybillSourceRepository(connection_factory or waybill_connection)
    if resolver(source, account_id) != scope:
        raise ValueError("WAYBILL_SOURCE_SCOPE_CHANGED")
    return repository.publish(normalized, scope=scope, business_date=day,
        captured_at=observed, complete=complete, expected_total=len(records) if complete else None)


def publish_verified_waybills(records, *, source, target_date, account_id,
                              scope_resolver=None, connection_factory=None):
    """Publish a complete signed collector result and verify scoped SQL fields."""
    from agent.automation_plugins.errors import PluginExecutionError
    from shared.runtime_repositories import PRESERVED_WHEN_EMPTY_FIELDS, WaybillRepository
    from shared.automation_project_authorization import canonical_sha256
    resolver = scope_resolver or resolve_source_scope
    scope = resolver(source, account_id)
    if not isinstance(scope, WaybillSourceScope) or scope.source != source or scope.account_id != account_id:
        raise ValueError("WAYBILL_SOURCE_SCOPE_UNVERIFIED")
    repository = WaybillSourceRepository(connection_factory or waybill_connection)
    day = date.fromisoformat(str(target_date))
    expected = {row["waybill_no"]: WaybillRepository._normalized_record(row) for row in records}
    if len(expected) != len(records) or any(row is None for row in expected.values()):
        raise ValueError("WAYBILL_SOURCE_IDENTITY_INVALID")
    before = repository.publication_baseline(
        [{**row, "source_record_id": row["waybill_no"]} for row in records], scope=scope, business_date=day)
    def same_scope(provider, identity):
        if resolver(provider, identity) != scope:
            raise ValueError("WAYBILL_SOURCE_SCOPE_CHANGED")
        return scope
    result = None
    try:
        result = publish_collected_waybills(records, source=source, target_date=day,
            account_id=account_id, complete=True, scope_resolver=same_scope,
            connection_factory=connection_factory)
    except ValueError:
        raise
    except Exception:
        # Only an exact fresh scoped read can recover an ambiguous commit.
        pass
    if result is not None and result.get("ok") is not True:
        return result
    after = repository.read_scope(scope, day)
    actual = {}
    for row in after:
        identity = row["waybill_no"]
        if row.get("status") == "cancelled" and identity not in expected:
            continue
        if identity in actual:
            raise PluginExecutionError("duplicate projection readback identity", code="WRITE_OUTCOME_UNKNOWN")
        actual[identity] = WaybillRepository._normalized_record(row)
    valid = set(actual) == set(expected)
    for identity, wanted in expected.items():
        observed = actual.get(identity)
        if observed is None:
            valid = False
            continue
        valid = valid and all(observed[key] == value or (key == "status" and observed[key] == "cancelled")
                              or (key in PRESERVED_WHEN_EMPTY_FIELDS and value == "")
                              for key, value in wanted.items())
    if not valid:
        raise PluginExecutionError("projection fresh readback mismatch", code="WRITE_OUTCOME_UNKNOWN")
    existed = {row["waybill_no"] for row in before}
    active_before = {row["waybill_no"] for row in before if row.get("status") != "cancelled"}
    updates = len(existed & set(expected))
    counts = ({key: result[key] for key in ("updates", "creates", "deleted_stale")}
              if result is not None else {"updates": updates, "creates": len(expected)-updates,
                                         "deleted_stale": len(active_before-set(actual))})
    return {"ok": True, "complete": True, "verified": True, "upserted": len(expected),
            **counts, "record_count": len(expected),
            "readback_count": len(actual),
            "readback_sha256": canonical_sha256([actual[key] for key in sorted(actual)])}

def _own_site_rows(session, rows):
    """Keep rows sent by the session's login site; a missing site code fails."""
    from plugin_core_adapters.waybill_query_scope import read_ronghui_site
    site_code, _site_name = read_ronghui_site(session)
    if any(not str(row.get("SEND_SITE_CODE") or "").strip() for row in rows):
        raise ValueError("WAYBILL_SOURCE_SEND_SITE_MISSING")
    return [row for row in rows if str(row.get("SEND_SITE_CODE")).strip() == site_code]


def collect_ronghui_day(session, day: date, *, site_code=None, check_deadline=None):
    """One complete native list protocol shared by waybill and weight readers."""
    from agent.tms_runtime.scripts import Send_order
    from shared.waybill_pagination import collect_complete_pages

    def fetch(page):
        if check_deadline is not None:
            check_deadline()
        return Send_order.fetch_send_orders(session, Send_order._build_date_range(day),
            page_index=page, page_size=100, referer=Send_order.DEFAULT_REFERER,
            extra_filters={"SEND_SITE_CODE": site_code} if site_code is not None else None)

    return collect_complete_pages(fetch, rows_from=lambda payload: payload.get("data"),
        total_from=lambda payload: payload.get("total"), identity="BILL_CODE",
        first_page=0, page_size=100, max_pages=50)


def _stored_scope_rows(scope: WaybillSourceScope, day: date) -> dict[str, dict[str, Any]]:
    """Already published rows of this exact source scope and day, by waybill number.

    Used only to skip decrypting unchanged waybills; when it cannot be read,
    every waybill is decrypted again.
    """
    import logging
    try:
        rows = WaybillSourceRepository(waybill_connection).read_scope(scope, day)
    except Exception as exc:
        logging.getLogger(__name__).warning("stored waybill rows unavailable reason=%s", type(exc).__name__)
        return {}
    return {str(row.get("waybill_no") or ""): row for row in rows if row.get("waybill_no")}


def build_reviewed_provider_source(*, scope: WaybillSourceScope, descriptor: Mapping[str, Any],
                                   verify_scope: Callable[[], WaybillSourceScope],
                                   own_site_only: bool = False, fresh: bool = False,
                                   finance_shipping: bool = False) -> WaybillQuerySource:
    """Use the actual reviewed list protocols after fresh scope verification.

    The callback checks source ownership and permission coverage, not merely an
    account name or a configurable 'verified' flag. Without that provider proof
    the caller must not assemble this source.
    """
    if descriptor.get("account_id") != scope.account_id or descriptor.get("system") != scope.source:
        raise ValueError("WAYBILL_ACCOUNT_BINDING_MISMATCH")
    profile = str(descriptor.get("session_profile") or "").strip()
    if not profile:
        raise ValueError("WAYBILL_ACCOUNT_PROFILE_MISSING")

    def fetch_day(day: date):
        if verify_scope() != scope:
            raise ValueError("WAYBILL_SOURCE_SCOPE_CHANGED")
        if scope.source == "ronghui":
            from agent.tms_runtime.scripts import Send_order
            from tools.send_order_sync_tool import _console_waybill_records, _date_from_value
            session = Send_order.TMSAuth(profile=profile).login_and_get_session()
            if session is None:
                raise ValueError("WAYBILL_SOURCE_LOGIN_REQUIRED")
            raw, _total = collect_ronghui_day(session, day)
            if any(_date_from_value(row.get("REGISTER_DATE")) != day.isoformat() for row in raw):
                raise ValueError("WAYBILL_SOURCE_DATE_MISMATCH")
            if own_site_only:
                raw = _own_site_rows(session, raw)
            normalized = Send_order.normalize_records({"data": raw})
            records = _console_waybill_records(normalized, target_date=day)
        else:
            from agent.tms_runtime.scripts import yunda_send_waybills as yunda
            from agent.tms_runtime.session_broker import get_session_broker
            from tools.yunda_send_waybills_sync_tool import _console_waybill_records
            session = get_session_broker(profile).build_requests_session(validate=False)
            send, _send_total = yunda.collect_send_rows(session, {}, target_date=day, page_size=100, max_pages=100)
            special, _special_total = yunda.collect_special_line_rows(session, {}, target_date=day, page_size=100, max_pages=100)
            merged = yunda._merge_rows_by_waybill(yunda._with_source(send, yunda.SOURCE_SEND_WAYBILL),
                                                  yunda._with_source(special, yunda.SOURCE_SPECIAL_LINE))
            if finance_shipping:
                from agent.xinxiang_reconciliation import finance_routes
                if (_send_total, _special_total) != (len(send), len(special)):
                    raise ValueError("WAYBILL_SOURCE_INCOMPLETE")
                routes = finance_routes(session, day, send, special)
                merged = [r for r in merged if routes[str(r["Logistics_Id"]).strip()] == "ordinary"]
            # A fresh issue check must not compare against a previously published contact.
            known = {} if fresh else _stored_scope_rows(scope, day)
            normalized = yunda.enrich_records(session, merged, {}, target_date=day, known=known)
            records = _console_waybill_records(normalized, target_date=day)
        if len(records) != len(normalized):
            raise ValueError("WAYBILL_SOURCE_NORMALIZATION_LOST_ROWS")
        if finance_shipping and scope.source == "yunda":
            # No addresses, contacts or prices are needed for the skipped tickets.
            for record in records:
                if routes.get(record["waybill_no"]) != "ordinary":
                    raise ValueError("WAYBILL_SOURCE_NORMALIZATION_MISMATCH")
                record["finance_route"] = "ordinary"
            records.extend({"waybill_no": number, "open_date": day.isoformat(), "finance_route": route}
                           for number, route in sorted(routes.items()) if route != "ordinary")
            if len(records) != len(routes):
                raise ValueError("WAYBILL_SOURCE_ROUTING_INCOMPLETE")
        if verify_scope() != scope:
            raise ValueError("WAYBILL_SOURCE_SCOPE_CHANGED")
        return [{**row, "source_record_id": row["waybill_no"]} for row in records], len(records)

    def fetch_exact(wanted: str):
        if verify_scope() != scope:
            raise ValueError("WAYBILL_SOURCE_SCOPE_CHANGED")
        from tools.send_order_sync_tool import _date_from_value
        if scope.source == "ronghui":
            from agent.tms_runtime.scripts import Send_order, query_waybill_detail
            from tools.send_order_sync_tool import _console_waybill_records
            session = Send_order.TMSAuth(profile=profile).login_and_get_session()
            if session is None:
                raise ValueError("WAYBILL_SOURCE_LOGIN_REQUIRED")
            response = session.post(query_waybill_detail.DETAIL_URL,
                data={"billCode": wanted, "isView": "true"},
                headers=query_waybill_detail._build_headers(), allow_redirects=False, timeout=20)
            response.raise_for_status()
            payload = response.json()
            items = payload.get("result", {}).get("data") if isinstance(payload, dict) else None
            if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
                raise ValueError("WAYBILL_EXACT_QUERY_EMPTY_OR_AMBIGUOUS")
            raw = items[0]
            if str(raw.get("BILL_CODE") or "").strip() != wanted:
                raise ValueError("WAYBILL_EXACT_QUERY_IDENTITY_MISMATCH")
            # The detail endpoint answers any branch's waybill.
            if own_site_only and not _own_site_rows(session, [raw]):
                raise ValueError("WAYBILL_EXACT_QUERY_OUT_OF_SCOPE")
            day_text = _date_from_value(raw.get("REGISTER_DATE"))
            if not day_text:
                raise ValueError("WAYBILL_EXACT_QUERY_DATE_UNAVAILABLE")
            records = _console_waybill_records([Send_order.normalize_record(raw)], target_date=date.fromisoformat(day_text))
        else:
            from agent.tms_runtime.scripts import yunda_send_waybills as yunda
            from agent.tms_runtime.session_broker import get_session_broker
            from tools.yunda_send_waybills_sync_tool import _console_waybill_records
            session = get_session_broker(profile).build_requests_session(validate=False)
            raw = yunda.fetch_waybill_detail(session, wanted, {})
            if str(raw.get("Logistics_Id") or "").strip() != wanted:
                raise ValueError("WAYBILL_EXACT_QUERY_EMPTY_OR_AMBIGUOUS")
            # The native send list and mail detail both expose Mail_Date.
            # Create_Time is a different date and is not a substitute.
            day_text = _date_from_value(raw.get("Mail_Date"))
            if not day_text:
                raise ValueError("WAYBILL_EXACT_QUERY_DATE_UNAVAILABLE")
            day = date.fromisoformat(day_text)
            original = yunda.fetch_original_data(session, wanted, {})
            renderer = yunda.fetch_send_waybill_renderer(session, wanted, raw, {})
            normalized = yunda.normalize_record(raw, raw, original, renderer, target_date=day)
            records = _console_waybill_records([normalized], target_date=day)
        if len(records) != 1 or verify_scope() != scope:
            raise ValueError("WAYBILL_SOURCE_SCOPE_CHANGED")
        return [{**records[0], "source_record_id": wanted}]

    return WaybillQuerySource(scope=scope, fetch_day=fetch_day, fetch_exact=fetch_exact)
