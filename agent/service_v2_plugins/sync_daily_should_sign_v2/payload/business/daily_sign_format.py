"""Maintain the daily-sign alert and quantity formats on the actual data rows."""
from copy import deepcopy
import re

from agent import feishu_readback


QUANTITY_FORMULA = '=AND($L2<>"",$I2<>"",VALUE($L2)<>VALUE($I2))'
QUANTITY_COLOR = "#FFFF00"
ALERT_COLOR = "#F76964"

# The sheet connector accepts one expression per rule and reads the whole tab.
_MAX_FORMULA_LENGTH = 16384
_MAX_RULES = 20
# The marker is outside the delimiters used for matching real tracking numbers.
_MARKER = "DAILY_SIGN_V1|"
_ALERT = 'ISNUMBER(FIND("|"&IF(ISNUMBER($A2),TEXT($A2,"0"),$A2)&"|",{}))'
_TEMPLATES = {
    "alert": "=" + _ALERT,
    "quantity": "=AND(NOT(" + _ALERT + ")," + QUANTITY_FORMULA[1:] + ")",
}


def dispatch_color(sign_class, expected, arrived):
    """Mirror the two mutually exclusive Sheet rules for an already rendered A:L row."""
    if sign_class == "due":
        return "red"
    # The nonnumeric "无数据" cell cannot satisfy the Sheet's VALUE comparison.
    if type(expected) is int and type(arrived) is int and expected != arrived:
        return "yellow"
    return ""


def _formulas(alert_tracking_numbers):
    if alert_tracking_numbers is None:
        return {"quantity": QUANTITY_FORMULA}, 0
    if isinstance(alert_tracking_numbers, (str, bytes)):
        raise ValueError("DAILY_SIGN_ALERT_TRACKING_NUMBER_INVALID")
    codes = set(alert_tracking_numbers)
    if any(
        not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", code)
        for code in codes
    ):
        raise ValueError("DAILY_SIGN_ALERT_TRACKING_NUMBER_INVALID")
    # FIND is literal and case-sensitive. Boundary delimiters avoid substring
    # matches, and only numeric Sheet cells need decimal formatting. Never run
    # text through VALUE: leading zeroes and long identifiers must stay intact.
    members = _MARKER + "".join(code + "|" for code in sorted(codes))
    # Use short quoted literals even for large batches. Both rules share the
    # exact same predicate, so they never depend on Sheet rule priority.
    literals = "&".join(f'"{members[i:i+240]}"' for i in range(0, len(members), 240))
    formulas = {name: template.format(literals) for name, template in _TEMPLATES.items()}
    if any(len(formula) > _MAX_FORMULA_LENGTH for formula in formulas.values()):
        raise ValueError("DAILY_SIGN_ALERT_FORMULA_TOO_LONG")
    return formulas, len(codes)


def validate_alert_tracking_numbers(alert_tracking_numbers):
    """Reject unrepresentable alert sets before publishing any rows."""
    _formulas(alert_tracking_numbers)


def _rule_name(properties, *, alerts):
    if properties.get("rule_type") != "expression":
        return None
    attrs = properties.get("attrs")
    if attrs == [{"formula": [QUANTITY_FORMULA]}]:
        return "quantity"
    if not alerts or not isinstance(attrs, list) or not attrs or not isinstance(attrs[0], dict):
        return None
    formulas = attrs[0].get("formula")
    if not isinstance(formulas, list) or not formulas or not isinstance(formulas[0], str):
        return None
    formula = formulas[0]
    if _MARKER not in formula:
        return None
    # Identify our prior day's rule by its complete template, independent of
    # color, dynamic members and range. Never take over an edited lookalike.
    if attrs == [{"formula": [formula]}]:
        for name, template in _TEMPLATES.items():
            prefix, suffix = template.split("{}")
            literal = formula[len(prefix):-len(suffix)]
            if (formula == template.format(literal) and literal.startswith('"' + _MARKER) and literal.endswith('|"')
                    and re.fullmatch(r'"[A-Za-z0-9_.|-]+"(?:&"[A-Za-z0-9_.|-]+")*', literal)):
                return name
    raise RuntimeError("DAILY_SIGN_FORMAT_AMBIGUOUS")


def sync_quantity_format(operation, spreadsheet_token, sheet, row_count, *, alert_tracking_numbers=None):
    # The existing empty-publication guard refuses to erase a nonempty report.
    # An already empty target has no data rows to format; a later run recreates
    # the rule if row deletion removed it.
    if row_count == 0:
        return {"verified": True, "skipped": True, "reason": "no_data_rows"}
    cells = f"A2:L{row_count + 1}"
    target = {"spreadsheet_token": spreadsheet_token, "range": f"{sheet}!{cells}"}
    alerts = alert_tracking_numbers is not None
    formulas, alert_count = _formulas(alert_tracking_numbers)

    def read_rules():
        result = operation("read_sheet_formats", target)
        if not isinstance(result, dict) or not isinstance(result.get("rules"), list):
            raise RuntimeError("DAILY_SIGN_FORMAT_READ_FAILED")
        matches = {}
        for rule in result["rules"]:
            name = _rule_name(rule["properties"], alerts=alerts)
            if name is None:
                continue
            if name in matches:
                raise RuntimeError("DAILY_SIGN_FORMAT_AMBIGUOUS")
            matches[name] = rule
        if len(result["rules"]) + len(formulas) - len(matches) > _MAX_RULES:
            raise RuntimeError("DAILY_SIGN_FORMAT_RULE_LIMIT")
        return matches

    current = read_rules()
    expected = {}

    def matches(observed):
        return all(observed.get(key, {}).get("properties") == value for key, value in expected.items())

    for name, formula in formulas.items():
        rule = current.get(name)
        old = rule["properties"] if rule else {}
        properties = {
            "rule_type": "expression", "attrs": [{"formula": [formula]}],
            "style": {**deepcopy(old.get("style", {})),
                      "back_color": ALERT_COLOR if name == "alert" else QUANTITY_COLOR},
        }
        if "has_ref" in old:
            properties["has_ref"] = old["has_ref"]
        expected[name] = {**properties, "ranges": [cells]}
        if matches(current):
            continue
        arguments = {**target, "properties": properties}
        if rule:
            arguments["rule_id"] = rule["rule_id"]
        error = None
        try:
            result = operation("write_sheet_format", arguments)
            if not isinstance(result, dict) or result.get("ok") is not True:
                raise RuntimeError("DAILY_SIGN_FORMAT_WRITE_FAILED")
        except Exception as exc:
            # Reconcile uncertain creates/updates by readback, never replay.
            error = exc
        current = feishu_readback.retry_readback(read_rules, matches,
            label="daily-sign conditional format", initial_error=error, convert_non_retryable=True)

    summary = {"verified": True, "range": cells, "background_color": QUANTITY_COLOR,
               "rule_id": current["quantity"]["rule_id"]}
    if alerts:
        # Dynamic formulas contain waybills and must stay out of diagnostics.
        summary.update(alert_count=alert_count, alert_rule_id=current["alert"]["rule_id"],
                       alert_background_color=ALERT_COLOR)
    else:
        summary["formula"] = QUANTITY_FORMULA
    return summary
