"""FinanceRepository: the ledger mixins over a caller-supplied connection factory.

The caller owns connection configuration; this module never reads the
environment, credentials or runs DDL. Every write is one transaction that
records an idempotent ``finance_events`` row keyed by the browser request id.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from shared.finance.assets.imports import AssetImportMixin
from shared.finance.auxiliary.presets import PresetsMixin
from shared.finance.daily import DailyMixin
from shared.finance.cash.cod import CodMixin
from shared.finance.cash.flow import FlowMixin
from shared.finance.business import BusinessMixin
from shared.finance.order_posting import OrderPostingMixin
from shared.finance.shipments import ShippingMixin
from shared.finance.xinxiang import XinxiangMixin
from shared.finance.yunda_review import YundaReviewMixin
from shared.finance.scans import ScanInboxMixin
from shared.finance.settlement import SettlementMixin
from shared.finance.imports import ImportMixin
from shared.finance.books import BooksMixin
from shared.finance.book_scope import BookCursor, DeliveryCursor
from shared.finance.db import fetchone, is_duplicate_key, json_text, request_sha256
from shared.finance.assets.cards import AssetsMixin
from shared.finance.assets.reports import AssetReportsMixin
from shared.finance.auxiliary.projects import ProjectsMixin
from shared.finance.auxiliary.reports import AuxiliaryReportsMixin
from shared.finance.payroll.setup import PayrollSetupMixin
from shared.finance.payroll.sheets import PayrollMixin
from shared.finance.close_checks import CloseChecksMixin
from shared.finance.delivery_bill_repository import DeliveryBillsMixin
from shared.finance.driver_pickups import DriverPickupsMixin
from shared.finance.errors import FinanceError
from shared.finance.gl.accounts import AccountsMixin
from shared.finance.gl.documents import VoucherDocumentsMixin
from shared.finance.gl.balances import ReportsMixin
from shared.finance.gl.opening import OpeningBalancesMixin
from shared.finance.gl.posting import PostingMixin
from shared.finance.gl.review import VoucherReviewMixin
from shared.finance.gl.transfers import TransfersMixin
from shared.finance.gl.vouchers import VouchersMixin
from shared.finance.models import FinanceActor, parse_request_id
from shared.finance.party.ledger import PartyLedgerMixin
from shared.finance.party.parties import PartiesMixin
from shared.finance.rules.waybill_posting import WaybillPostingMixin
from shared.finance.intake.anomalies import AnomaliesMixin
from shared.finance.intake.sources import SourcesMixin
from shared.finance.cash.journal import JournalMixin
from shared.finance.cash.reconcile import ReconcileMixin
from shared.finance.cash.reports import CashReportsMixin
from shared.finance.cash.setup import CashSetupMixin
from shared.finance.cash.statements import StatementsImportMixin
from shared.finance.intake.batches import BatchIntakeMixin
from shared.finance.periods import PeriodCloseMixin
from shared.finance.reports import StatementsMixin
from shared.finance.settings import SettingsMixin
from shared.finance.line_haul import LineHaulMixin

ConnectionFactory = Callable[[], Any]


class FinanceRepository(
    BusinessMixin, ShippingMixin, XinxiangMixin, YundaReviewMixin, ScanInboxMixin, ImportMixin, OrderPostingMixin, SettlementMixin, BooksMixin, LineHaulMixin, SettingsMixin, AccountsMixin, VouchersMixin, VoucherDocumentsMixin, PostingMixin, ReportsMixin, PartiesMixin, PartyLedgerMixin,
    WaybillPostingMixin, AnomaliesMixin, SourcesMixin, BatchIntakeMixin, StatementsMixin, PeriodCloseMixin,
    DeliveryBillsMixin, DriverPickupsMixin, VoucherReviewMixin, OpeningBalancesMixin, TransfersMixin, CloseChecksMixin,
    DailyMixin, CodMixin, FlowMixin, CashSetupMixin, JournalMixin, StatementsImportMixin, ReconcileMixin, CashReportsMixin, AssetImportMixin, AssetsMixin, AssetReportsMixin,
    PayrollSetupMixin, PayrollMixin, ProjectsMixin, AuxiliaryReportsMixin, PresetsMixin,
):
    """General-ledger persistence; the only code that writes ``finance_*`` tables."""

    def __init__(self, connection_factory: ConnectionFactory, *, book_id=None, principal=None, capability="ledger") -> None:
        self.book_id, self.principal, self.capability = book_id, principal, capability
        if not callable(connection_factory):
            raise TypeError("connection_factory must be callable")
        self._connection_factory = connection_factory

    @contextmanager
    def _transaction(self, *, write=False, global_access=False) -> Iterator[Any]:
        resource = self._connection_factory()
        if hasattr(resource, "__enter__") and hasattr(resource, "__exit__"):
            with resource as connection:
                yield from self._cursor_scope(connection, write, global_access)
        else:
            try:
                yield from self._cursor_scope(resource, write, global_access)
            finally:
                resource.close()

    def _cursor_scope(self, connection: Any, write, global_access) -> Iterator[Any]:
        # SELECT FOR UPDATE, the business rows and finance_events share one transaction.
        # PyMySQL exposes the current server flag without an extra round trip.
        if connection.get_autocommit():
            raise RuntimeError("FinanceRepository requires autocommit=False")
        cursor = connection.cursor()
        try:
            # Each statement sees the latest committed rows instead of a snapshot
            # taken at the transaction's first read; applies to this transaction only.
            cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            if not global_access:
                self._book_lock(cursor, write)
            if global_access:
                yield cursor
            elif self.capability=="delivery":
                yield DeliveryCursor(cursor)
            else:
                yield BookCursor(cursor, self.book_id)
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            cursor.close()

    def _read(self, work: Callable[[Any], Any]) -> Any:
        with self._transaction() as cursor:
            return work(cursor)

    def _write(
        self,
        *,
        request_id: Any,
        action: str,
        target_type: str,
        target_id: Any,
        payload: Any,
        actor: FinanceActor,
        work: Callable[[Any], dict[str, Any]],
    ) -> dict[str, Any]:
        """Run ``work`` once per request id; a repeated id replays the stored result."""

        if not isinstance(actor, FinanceActor):
            raise TypeError("actor must be a FinanceActor")
        request_id = parse_request_id(request_id)
        digest = request_sha256(action, f"{actor.actor_id}:{target_type}:{target_id}", payload) if self.book_id else request_sha256(action, f"{target_type}:{target_id}", payload)
        for attempt in (1, 2):
            try:
                with self._transaction(write=True) as cursor:
                    cursor.execute(
                        "SELECT action, request_sha256, result_json FROM finance_events WHERE request_id=%s",
                        (request_id,),
                    )
                    existing = fetchone(cursor)
                    if existing:
                        if existing["action"] != action or existing["request_sha256"] != digest:
                            raise FinanceError("REQUEST_ID_REUSED", "该请求标识已用于其他操作，请刷新页面后重试。")
                        stored = existing["result_json"]
                        return json.loads(stored) if isinstance(stored, (str, bytes)) else stored
                    result = work(cursor)
                    cursor.execute(
                        "INSERT INTO finance_events (request_id, request_sha256, action, target_type, target_id,"
                        " actor_id, actor_name, result_json) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                        (request_id, digest, action, target_type, str(result.get("id", target_id) or ""),
                         actor.actor_id[:128], actor.label, json_text(result)),
                    )
                    return result
            except FinanceError:
                raise
            except Exception as exc:
                # A concurrent twin committed first: the retry replays its result.
                if attempt == 1 and is_duplicate_key(exc):
                    continue
                raise
        raise AssertionError("unreachable")
