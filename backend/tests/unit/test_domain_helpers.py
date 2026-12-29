"""Unit tests: class-name parser (E2), money (E4/INV-10), school-timezone helpers (E1)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from app.core.classname import display_name, parse_class_name
from app.core.errors import AppError
from app.core.money import format_inr, money_str, parse_money
from app.core.timeutil import fmt_ddmmyyyy, local_date, month_range, school_today


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("8A", ("8", "A")), ("8-A", ("8", "A")), ("class 8 A", ("8", "A")), ("Class 10-B", ("10", "B")),
        ("VIII A", ("8", "A")), ("xii", ("12", None)), ("8", ("8", None)), ("08a", ("8", "A")),
        ("Nursery", ("Nursery", None)), ("LKG A", ("LKG", "A")), ("ukg", ("UKG", None)),
        ("std 5 c", ("5", "C")), ("7T3F", ("7", "T3F")),
    ],
)  # fmt: skip
def test_parse_class_name(text: str, expected: tuple[str, str | None]) -> None:
    assert parse_class_name(text) == expected


@pytest.mark.parametrize("bad", ["", "   ", "13A", "0A", "hello", "8 AAAAAA", "class", "8;DROP"])
def test_parse_class_name_rejects_garbage(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_class_name(bad)


def test_display_name() -> None:
    assert display_name("8", "A") == "8A"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("5000", "5000.00"), ("5000.5", "5000.50"), (" 12.34 ", "12.34"), (7, "7.00"),
     (Decimal("0.10"), "0.10"), ("-5.00", "-5.00"), ("0", "0.00")],
)  # fmt: skip
def test_parse_money_accepts(raw: object, expected: str) -> None:
    assert str(parse_money(raw)) == expected  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "raw",
    [1.5, 0.1, "1e3", "1E3", "NaN", "Infinity", "1,000", "₹500", "12.345", "", "abc", "1_000",
     "9999999999999", "5 000", "--5", "٣"],
)  # fmt: skip
def test_parse_money_rejects(raw: object) -> None:
    with pytest.raises(AppError) as exc:
        parse_money(raw)  # type: ignore[arg-type]
    assert exc.value.code == "INVALID_AMOUNT" and exc.value.status_code == 422


def test_decimal_arithmetic_has_no_float_drift() -> None:
    assert parse_money("0.10") + parse_money("0.20") == parse_money("0.30")
    assert money_str(Decimal("0.1") + Decimal("0.2")) == "0.30"
    assert money_str(None) == "0.00"


@pytest.mark.parametrize(
    ("value", "text"),
    [(Decimal("0"), "₹0.00"), (Decimal("999.5"), "₹999.50"), (Decimal("1000"), "₹1,000.00"),
     (Decimal("125000"), "₹1,25,000.00"), (Decimal("10000000"), "₹1,00,00,000.00"),
     (Decimal("-5000"), "-₹5,000.00")],
)  # fmt: skip
def test_format_inr_indian_grouping(value: Decimal, text: str) -> None:
    assert format_inr(value) == text


def test_school_today_is_ist_not_utc() -> None:
    # 20:00 UTC on 18 Dec is already 19 Dec 01:30 in India
    moment = datetime(2026, 12, 18, 20, 0, tzinfo=UTC)
    assert local_date(moment, "Asia/Kolkata") == date(2026, 12, 19)
    assert local_date(moment, "UTC") == date(2026, 12, 18)
    assert isinstance(school_today("Asia/Kolkata"), date)


@pytest.mark.parametrize(
    ("day", "first", "last"),
    [(date(2026, 12, 19), date(2026, 12, 1), date(2026, 12, 31)),
     (date(2028, 2, 10), date(2028, 2, 1), date(2028, 2, 29)),
     (date(2026, 2, 28), date(2026, 2, 1), date(2026, 2, 28)),
     (date(2026, 1, 1), date(2026, 1, 1), date(2026, 1, 31))],
)  # fmt: skip
def test_month_range(day: date, first: date, last: date) -> None:
    assert month_range(day) == (first, last)


def test_format_dd_mm_yyyy() -> None:
    assert fmt_ddmmyyyy(date(2026, 4, 1)) == "01/04/2026"
