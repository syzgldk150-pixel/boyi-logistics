"""公式结转的取数公式（财务第②期，2026-12-05，参考用友 T+ 自定义结转的 QM/FS/JE 取数函数）.

A formula is arithmetic over numbers and fetch functions; it is parsed by a
small recursive-descent parser (never ``eval``) into a tree and evaluated with
Decimals. Functions take one account code (a group account sums its leaves):

    期末余额(科目)    balance at month end, in the account's normal direction
    本期借方(科目)    debit movement of the month
    本期贷方(科目)    credit movement of the month
    本期净额(科目)    net movement of the month, in the normal direction
    本年累计净额(科目) net movement from January to month end, normal direction
    借贷差额          the amount that balances the voucher (alone, one line only)

Operators: + - * / × ÷ and parentheses; numbers may have decimals or end in %.
"""

from __future__ import annotations

import re
from decimal import Decimal, DivisionByZero, InvalidOperation
from typing import Any, Callable

from shared.finance.errors import FinanceValidationError

FUNCTIONS = ("期末余额", "本期借方", "本期贷方", "本期净额", "本年累计净额")
BALANCING = "借贷差额"
MAX_FORMULA = 500
_TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d+)?%?)|(" + "|".join(FUNCTIONS) + r")\s*\(\s*(\d{4,12})\s*\)|([-+*/×÷()]))")


def _tokens(text: str) -> list[tuple[str, Any]]:
    result: list[tuple[str, Any]] = []
    position = 0
    while position < len(text):
        if text[position:].strip() == "":
            break
        match = _TOKEN.match(text, position)
        if not match:
            raise FinanceValidationError(f"公式第 {position + 1} 个字附近无法识别：{text[position:position + 8]}。",
                                         code="TRANSFER_FORMULA_INVALID")
        number, function, account, operator = match.groups()
        if number is not None:
            value = Decimal(number[:-1]) / 100 if number.endswith("%") else Decimal(number)
            result.append(("num", value))
        elif function is not None:
            result.append(("fn", (function, account)))
        else:
            result.append(("op", {"×": "*", "÷": "/"}.get(operator, operator)))
        position = match.end()
    return result


def parse_formula(text: Any) -> Any:
    """Return a tree: ``("num", Decimal)``, ``("fn", name, code)``, ``("neg", x)`` or ``(op, a, b)``; or BALANCING."""

    if not isinstance(text, str) or not text.strip():
        raise FinanceValidationError("请填写公式。", code="TRANSFER_FORMULA_INVALID")
    text = text.strip()
    if len(text) > MAX_FORMULA:
        raise FinanceValidationError(f"公式最多 {MAX_FORMULA} 个字。", code="TRANSFER_FORMULA_INVALID")
    if text == BALANCING:
        return BALANCING
    if BALANCING in text:
        raise FinanceValidationError("“借贷差额”只能单独作为一行的公式。", code="TRANSFER_FORMULA_INVALID")
    tokens = _tokens(text)
    index = 0

    def peek() -> tuple[str, Any] | None:
        return tokens[index] if index < len(tokens) else None

    def take() -> tuple[str, Any]:
        nonlocal index
        token = tokens[index]
        index += 1
        return token

    def expression() -> Any:
        node = term()
        while peek() in (("op", "+"), ("op", "-")):
            node = (take()[1], node, term())
        return node

    def term() -> Any:
        node = factor()
        while peek() in (("op", "*"), ("op", "/")):
            node = (take()[1], node, factor())
        return node

    def factor() -> Any:
        token = peek()
        if token is None:
            raise FinanceValidationError("公式不完整。", code="TRANSFER_FORMULA_INVALID")
        if token == ("op", "-"):
            take()
            return ("neg", factor())
        if token == ("op", "+"):
            take()
            return factor()
        if token == ("op", "("):
            take()
            node = expression()
            if peek() != ("op", ")"):
                raise FinanceValidationError("公式括号不配对。", code="TRANSFER_FORMULA_INVALID")
            take()
            return node
        kind, value = take()
        if kind == "num":
            return ("num", value)
        if kind == "fn":
            return ("fn", value[0], value[1])
        raise FinanceValidationError("公式运算符位置不对。", code="TRANSFER_FORMULA_INVALID")

    tree = expression()
    if index != len(tokens):
        raise FinanceValidationError("公式括号不配对或有多余内容。", code="TRANSFER_FORMULA_INVALID")
    return tree


def formula_accounts(tree: Any) -> set[str]:
    if tree == BALANCING or tree[0] == "num":
        return set()
    if tree[0] == "fn":
        return {tree[2]}
    if tree[0] == "neg":
        return formula_accounts(tree[1])
    return formula_accounts(tree[1]) | formula_accounts(tree[2])


def evaluate(tree: Any, fetch: Callable[[str, str], Decimal]) -> Decimal:
    kind = tree[0]
    if kind == "num":
        return tree[1]
    if kind == "fn":
        return fetch(tree[1], tree[2])
    if kind == "neg":
        return -evaluate(tree[1], fetch)
    left, right = evaluate(tree[1], fetch), evaluate(tree[2], fetch)
    if kind == "+":
        return left + right
    if kind == "-":
        return left - right
    if kind == "*":
        return left * right
    try:
        return left / right
    except (DivisionByZero, InvalidOperation):
        raise FinanceValidationError("公式出现除以 0。", code="TRANSFER_FORMULA_DIVIDE_BY_ZERO") from None
