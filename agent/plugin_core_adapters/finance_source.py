"""Production ports for finance source connectors: the shared finance repository."""

from __future__ import annotations

from agent.automation_plugins.finance_source_handlers import FinanceSourcePorts, build_finance_source_handler_map
from shared.finance import FinanceRepository


def _finance_connection():
    from tools.phase7_mysql_store import _connect
    return _connect(autocommit=False)


def build_production_finance_source_ports(*, connection_factory=None) -> FinanceSourcePorts:
    repository = FinanceRepository(connection_factory or _finance_connection)
    return FinanceSourcePorts(
        list_sources=lambda automation_id: repository.producer_book(automation_id).producer_sources(automation_id),
        read_file=lambda automation_id, file_id, offset, length: repository.producer_book(automation_id).read_source_file(automation_id,file_id,offset,length),
        submit_batch=lambda automation_id, plugin_version, batch, observed: repository.producer_book(automation_id).submit_source_batch(
            automation_id=automation_id, plugin_version=plugin_version, payload=batch, observed_read_refs=observed),
    )


def build_production_finance_source_handler_map(*, cursor_secret: bytes):
    return build_finance_source_handler_map(build_production_finance_source_ports(), cursor_secret=cursor_secret)


__all__ = ["build_production_finance_source_handler_map", "build_production_finance_source_ports"]
