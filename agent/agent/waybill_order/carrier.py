"""Host-side dispatch boundary. The quote ZIP never has issuance authority."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from agent.boyi_mcp import transport
from agent.boyi_mcp.quote_results import parse_decimal
from agent.waybill_order.contract import OrderError
from shared.automation_project_authorization import canonical_sha256
from shared.waybill_links import normalize_waybill_link


@dataclass(frozen=True, repr=False)
class Request:
    attempt: str
    platform: str
    account: str
    fields: dict
    offer: dict
    boyi_number: str = ""

    @property
    def fingerprint(self):
        return canonical_sha256([self.platform, self.account, self.fields, self.offer["product"],
                                 self.offer["delivery"], self.offer["service"], self.offer["site"]])


@dataclass(frozen=True, repr=False)
class Estimate:
    """Final platform read without allocating a number. Not a trial or operator input."""
    account: str
    fingerprint: str
    amount: str
    surcharges: tuple[str, ...]
    site: str
    reference: str
    details: tuple[str, ...] = ()
    chargeable_weight: str = ""


@dataclass(frozen=True, repr=False)
class Readback:
    """Independent platform query result, not the response from submit()."""
    platform: str
    account: str
    number: str
    fingerprint: str
    reference: str
    system_price: str
    # Must be read back from a carrier-side correlation, never copied from the request.
    attempt: str | None = None


class NotIssued(Exception):
    """Only an explicit correlated rejection can release an attempt."""

    def __init__(self, *, account, attempt, reference, no_reservation):
        super().__init__("承运商拒绝了本次请求。")
        self.account, self.attempt = account, attempt
        self.reference, self.no_reservation = reference, no_reservation

    def verified(self, request):
        return (self.no_reservation is True and self.account == request.account and self.attempt == request.attempt
                and isinstance(self.reference, str) and bool(self.reference.strip()))


class Carrier(Protocol):
    async def final_price(self, request: Request) -> Estimate: ...
    async def submit(self, request: Request, estimate: Estimate) -> str: ...
    async def lookup(self, request: Request, number: str | None) -> Readback | None: ...


def verified_carriers() -> dict[str, Carrier]:
    """Code-reviewed ports only. Adding a quote ZIP or a browser flag does not qualify a writer."""
    # None of the three sites has supplied a sandbox-backed submit/readback contract yet.
    return {}


def request_for(state, offer):
    key = offer["platform"]
    return Request(state["attempt"], key, state["quote"]["accounts"][key], state["fields"], offer, state.get("manual_number", ""))


def price_terms(request: Request, estimate: Estimate):
    """Only independently confirmed offer terms may be shown for acceptance."""
    if (not isinstance(estimate, Estimate) or not isinstance(estimate.reference, str) or not estimate.reference.strip()
            or not estimate.account or estimate.account != request.account or estimate.fingerprint != request.fingerprint
            or not estimate.site or estimate.site != request.offer["site"]
            or not isinstance(estimate.surcharges, tuple) or not isinstance(estimate.details, tuple)
            or any(not isinstance(x, str) or not x.strip() for x in (*estimate.surcharges, *estimate.details))):
        raise OrderError("承运商核价与本票资料、网点或账号不符，未提交。")
    parse_decimal(estimate.amount)
    if estimate.chargeable_weight != "" and parse_decimal(estimate.chargeable_weight) <= 0:
        raise OrderError("平台计费重量无效，未提交。")
    return {"fingerprint": request.fingerprint, "amount": estimate.amount, "site": estimate.site,
            "details": list(estimate.details), "surcharges": list(estimate.surcharges),
            "chargeable_weight": estimate.chargeable_weight}


def check_receipt(request: Request, result: Readback | None, number, confirmed_price):
    if (not isinstance(result, Readback) or result.platform != request.platform
            or result.account != request.account or result.fingerprint != request.fingerprint
            or not isinstance(result.reference, str) or not result.reference.strip()
            or not result.number or (number and result.number != number)
            or result.attempt != request.attempt):
        raise OrderError("尚未查回并核实同一票主单，请只查询原单。")
    platform, main = normalize_waybill_link(result.platform, result.number)
    if main != result.number or transport._main_bill(platform, main) != main:
        raise OrderError("承运商未返回有效主单号。")
    # The issued price is evidence from the carrier, never backfilled from a quote.
    changed = parse_decimal(result.system_price) != parse_decimal(confirmed_price)
    return {"platform": platform, "number": main, "account": result.account,
            "evidence": canonical_sha256(result.reference), "system_price": result.system_price,
            "confirmed_price": confirmed_price, "price_changed": changed}
