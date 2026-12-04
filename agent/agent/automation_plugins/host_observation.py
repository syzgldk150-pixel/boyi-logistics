"""Python-only facts about the exact service resolved by the Host."""
from __future__ import annotations



class ServiceInvocationResult(dict):
    """Public business data with a non-serializing Host provenance side channel."""

    def __init__(self, data, *, service: str, operation: str, effect: str):
        super().__init__(data)
        self.service_target = {"service": service, "operation": operation, "effect": effect}
