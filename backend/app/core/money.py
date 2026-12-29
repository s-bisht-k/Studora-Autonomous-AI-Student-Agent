"""Money helpers. Always Decimal, never float (INV-10). JSON money is a string like "5000.00"."""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from app.core.errors import AppError

_PLAIN = re.compile(r"^-?[0-9]{1,12}(\.[0-9]{1,2})?$")
CENT = Decimal("0.01")
MAX_AMOUNT = Decimal("9999999999.99")


def parse_money(value: str | int | Decimal, field: str = "amount") -> Decimal:
    """Parse an amount with at most 2 decimals. Floats are refused outright."""
    if isinstance(value, float):
        raise AppError("INVALID_AMOUNT", f"{field} must be a string or integer, not a float.", 422)
    text = str(value).strip()
    if not _PLAIN.match(text):  # no exponents, no 'NaN', no thousands separators
        raise AppError("INVALID_AMOUNT", f"{field} is not a valid amount.", 422)
    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise AppError("INVALID_AMOUNT", f"{field} is not a valid amount.", 422) from None
    if not amount.is_finite() or amount != amount.quantize(CENT, rounding=ROUND_HALF_UP):
        raise AppError("INVALID_AMOUNT", f"{field} must have at most 2 decimal places.", 422)
    if abs(amount) > MAX_AMOUNT:
        raise AppError("INVALID_AMOUNT", f"{field} is too large.", 422)
    return amount.quantize(CENT)


def money_str(value: Decimal | int | None) -> str:
    return str((Decimal(value or 0)).quantize(CENT, rounding=ROUND_HALF_UP))


def format_inr(value: Decimal) -> str:
    """Indian digit grouping: 125000 -> ₹1,25,000.00"""
    sign = "-" if value < 0 else ""
    whole, _, frac = f"{abs(value).quantize(CENT):.2f}".partition(".")
    head, tail = whole[:-3], whole[-3:]
    groups: list[str] = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    grouped = ",".join([*groups, tail]) if groups else tail
    return f"{sign}₹{grouped}.{frac}"
