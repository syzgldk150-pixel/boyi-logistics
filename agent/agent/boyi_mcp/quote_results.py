"""Read-only display of a single verified set of estimates. No tariff rules or price decisions."""
from __future__ import annotations

from decimal import Decimal, localcontext
import re

PROVIDERS = ("ronghui", "yunda", "best")


def parse_decimal(text):
    if not isinstance(text, str) or not re.fullmatch(r"[0-9]{1,24}(?:[.][0-9]{1,24})?", text):
        raise ValueError
    return Decimal(text)


def compare_estimates(providers):
    """Order observations from this request only. Do not mix pickup with delivery or pick a product."""
    if len(providers) != len(PROVIDERS) or {p["platform"] for p in providers} != set(PROVIDERS):
        raise ValueError
    groups = []
    for mode in ("派送", "自提"):
        observed = []
        for provider in providers:
            if provider["status"] != "quoted":
                continue
            for index, quote in enumerate(provider["quotes"]):
                if quote["delivery_method"] == mode:
                    observed.append({"platform": provider["platform"], "quote_index": index,
                                     "product": quote["product"], "amount": quote["amount"]})
        observed.sort(key=lambda item: parse_decimal(item["amount"]))
        available = {item["platform"] for item in observed}
        missing = [key for key in PROVIDERS if key not in available]
        status = ("unavailable" if not observed else "single_platform" if len(available) == 1
                  else "partial" if missing else "complete")
        spread = None
        if len(available) >= 2:
            # An accepted source amount has at most 24 integral and 24 fractional digits.
            with localcontext() as context:
                context.prec = 50
                lowest = parse_decimal(observed[0]["amount"])
                for item in observed:
                    item["difference_from_low"] = format(parse_decimal(item["amount"]) - lowest, "f")
                spread = observed[-1]["difference_from_low"]
        groups.append({"delivery_method": mode, "status": status, "platform_count": len(available),
                       "missing_platforms": missing, "observed_spread": spread, "options": observed})
    return groups
