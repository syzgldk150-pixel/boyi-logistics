"""Waybill formats used by the Agent router and Console tracking page."""

BEST_MAIN_LENGTHS = (10, 11)
BEST_CHILD_SUFFIX_LENGTH = 3
BEST_CHILD_LENGTH = 14
# Explicit BEST queries also allow other prefixes. Keep the automatic pattern
# compatible with both Python and the browser's RegExp.
BEST_TRACKING_PATTERN = r"^(?:8[0-9]{9}|82[0-9]{9}(?:[0-9]{3})?)$"
