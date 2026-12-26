"""Non-delegable review rules for the server and the workstation."""
from __future__ import annotations


def restrict_next(kind, facts, proposed):
    """Never use a workflow recommendation to waive proof or a person's decision."""
    if kind == "service":
        if facts.get("risk") == "money":
            return "human_funds"
        if facts.get("risk") != "ordinary" or (proposed in {"acknowledge", "accept_pickup"} and facts.get("ready") is not True):
            return "human_exception"
    elif kind in {"shipping", "delivery"}:
        if facts.get("funds") == "due":
            return "human_funds"
        if facts.get("funds") != "zero":
            return "verify_funds"
        if kind == "shipping" and proposed == "first_copy" and (
                facts.get("platform") != "ronghui" or facts.get("printing") != "not_requested"
                or facts.get("shipment") not in {"pending", "in_transit"}):
            return "human_exception"
        if kind == "delivery" and proposed in {"sign", "sign_and_archive", "archive", "verified"}:
            if (facts.get("complete") is not True or facts.get("released") is not True
                    or facts.get("receipt") not in {"yes", "no"}):
                return "human_exception"
            if proposed == "sign" and (facts.get("proof"), facts["receipt"]) != ("ready", "no"):
                return "human_exception"
            if proposed == "sign_and_archive" and (
                    (facts.get("proof"), facts["receipt"]) != ("ready", "yes") or facts.get("original") is not True):
                return "human_exception"
            if proposed == "archive" and (facts.get("proof"), facts["receipt"], facts.get("archive")) != (
                    "signed", "yes", "ready"):
                return "human_exception"
            if proposed == "verified" and (facts.get("proof") != "signed"
                                           or facts["receipt"] == "yes" and facts.get("archive") != "archived"):
                return "human_exception"
    else:
        return "human_exception"
    return proposed
