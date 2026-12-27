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
    return Request(state["attempt"], key, state["quote"]["accounts"][key], state["fields"], offer)


def check_price(request: Request, estimate: Estimate):
    if (not isinstance(estimate, Estimate) or not estimate.reference or not estimate.account
            or estimate.account != request.account or estimate.fingerprint != request.fingerprint):
        raise OrderError("承运商最终试算与本票资料或账号不符，未提交。")
    return (parse_decimal(estimate.amount) == parse_decimal(request.offer["amount"])
            and estimate.site == request.offer["site"]
            and estimate.surcharges == tuple(request.offer["surcharges"]))


def check_receipt(request: Request, result: Readback | None, number):
    if (not isinstance(result, Readback) or result.platform != request.platform
            or result.account != request.account or result.fingerprint != request.fingerprint
            or not result.reference or not result.number or (number and result.number != number)
            or ((not number or result.attempt is not None) and result.attempt != request.attempt)):
        raise OrderError("尚未查回并核实同一票主单，请只查询原单。")
    platform, main = normalize_waybill_link(result.platform, result.number)
    if main != result.number or transport._main_bill(platform, main) != main:
        raise OrderError("承运商未返回有效主单号。")
    # The issued price is evidence from the carrier, never backfilled from a quote.
    changed = parse_decimal(result.system_price) != parse_decimal(request.offer["amount"])
    return {"platform": platform, "number": main, "account": result.account,
            "evidence": canonical_sha256(result.reference), "system_price": result.system_price,
            "confirmed_price": request.offer["amount"], "price_changed": changed}
