"""DB-04 (money exactness) and DB-07 (balance logic for every payment/refund case)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from tests import db_helpers as h

pytestmark = pytest.mark.integration
D = Decimal


async def test_money_columns_are_exact_numeric_12_2(conn: AsyncConnection) -> None:
    rows = await conn.execute(
        text(
            "SELECT table_name, column_name, data_type, numeric_precision, numeric_scale "
            "FROM information_schema.columns WHERE table_schema='public' AND "
            "(table_name, column_name) IN (('invoice_lines','amount'),('payments','amount'),"
            "('refunds','amount'),('invoices','discount_amount'),('fee_structures','amount'))"
        )
    )
    found = rows.all()
    assert len(found) == 5
    for row in found:
        assert (row.data_type, row.numeric_precision, row.numeric_scale) == ("numeric", 12, 2)


async def test_money_decimal_exactness_0_10_plus_0_20_is_0_30(conn: AsyncConnection) -> None:
    assert 0.1 + 0.2 != 0.3  # the float trap we are avoiding
    year, student = await h.make_year(conn), await h.make_student(conn)
    invoice = await h.make_invoice(conn, student, year, [D("0.10"), D("0.20")])
    row = (
        await conn.execute(
            text("SELECT gross, net_amount FROM v_invoice_balance WHERE invoice_id=:i"),
            {"i": invoice},
        )
    ).one()
    assert isinstance(row.gross, Decimal)
    assert row.gross == D("0.30") and row.net_amount == D("0.30")
    assert str(row.gross) == "0.30"


@dataclass
class Case:
    id: str
    lines: list[Decimal]
    payments: list[tuple[str, str]] = field(default_factory=list)  # (amount, status)
    refunds: list[tuple[str, str]] = field(default_factory=list)  # (amount, status) on payment #1
    discount: str = "0"
    status: str = "ISSUED"
    due_offset_days: int = 30  # due date = today + offset
    expect: dict[str, object] = field(default_factory=dict)


CASES = [
    Case(
        "unpaid",
        [D(12000), D(3000)],
        discount="1000",
        expect=dict(
            net_amount=D("14000.00"),
            paid_amount=D(0),
            outstanding=D("14000.00"),
            payment_status="UNPAID",
            is_overdue=False,
        ),
    ),
    Case(
        "partial",
        [D(14000)],
        payments=[("5000", "SUCCESS")],
        expect=dict(
            paid_amount=D("5000.00"), outstanding=D("9000.00"), payment_status="PARTIALLY_PAID"
        ),
    ),
    Case(
        "two partials add up",
        [D(14000)],
        payments=[("5000", "SUCCESS"), ("2500.50", "SUCCESS")],
        expect=dict(
            paid_amount=D("7500.50"), outstanding=D("6499.50"), payment_status="PARTIALLY_PAID"
        ),
    ),
    Case(
        "fully paid",
        [D(14000)],
        payments=[("14000", "SUCCESS")],
        expect=dict(outstanding=D(0), payment_status="PAID", is_overdue=False),
    ),
    Case(
        "failed payment ignored",
        [D(14000)],
        payments=[("14000", "FAILED")],
        expect=dict(paid_amount=D(0), outstanding=D("14000.00"), payment_status="UNPAID"),
    ),
    Case(
        "pending payment ignored",
        [D(14000)],
        payments=[("14000", "PENDING")],
        expect=dict(paid_amount=D(0), outstanding=D("14000.00"), payment_status="UNPAID"),
    ),
    Case(
        "reversed payment ignored",
        [D(14000)],
        payments=[("14000", "REVERSED")],
        expect=dict(paid_amount=D(0), outstanding=D("14000.00"), payment_status="UNPAID"),
    ),
    Case(
        "success plus failed plus reversed counts only success",
        [D(14000)],
        payments=[("5000", "SUCCESS"), ("9000", "FAILED"), ("9000", "REVERSED")],
        expect=dict(paid_amount=D("5000.00"), outstanding=D("9000.00")),
    ),
    Case(
        "completed refund raises outstanding (docs worked example)",
        [D(15000)],
        payments=[("5000", "SUCCESS")],
        refunds=[("500", "COMPLETED")],
        discount="1000",
        expect=dict(
            net_amount=D("14000.00"),
            paid_amount=D("5000.00"),
            refunded_amount=D("500.00"),
            outstanding=D("9500.00"),
        ),
    ),
    Case(
        "pending and failed refunds ignored",
        [D(14000)],
        payments=[("5000", "SUCCESS")],
        refunds=[("500", "PENDING"), ("700", "FAILED")],
        expect=dict(refunded_amount=D(0), outstanding=D("9000.00")),
    ),
    Case(
        "full refund returns invoice to unpaid",
        [D(1000)],
        payments=[("1000", "SUCCESS")],
        refunds=[("1000", "COMPLETED")],
        expect=dict(outstanding=D("1000.00"), payment_status="UNPAID"),
    ),
    Case(
        "overpayment: balance negative, outstanding shown as 0",
        [D(14000)],
        payments=[("15000", "SUCCESS")],
        expect=dict(balance=D("-1000.00"), outstanding=D(0), payment_status="PAID"),
    ),
    Case(
        "draft invoice has no derived status",
        [D(100)],
        status="DRAFT",
        expect=dict(payment_status=None, is_overdue=False),
    ),
    Case(
        "cancelled invoice has no derived status",
        [D(100)],
        status="CANCELLED",
        due_offset_days=-10,
        expect=dict(payment_status=None, is_overdue=False),
    ),
    Case(
        "overdue: unpaid and past due",
        [D(500)],
        due_offset_days=-1,
        expect=dict(is_overdue=True, payment_status="UNPAID"),
    ),
    Case("due today is not overdue", [D(500)], due_offset_days=0, expect=dict(is_overdue=False)),
    Case(
        "paid in full after due date is not overdue",
        [D(500)],
        payments=[("500", "SUCCESS")],
        due_offset_days=-30,
        expect=dict(is_overdue=False, payment_status="PAID"),
    ),
    Case(
        "partially paid and past due is overdue",
        [D(500)],
        payments=[("100", "SUCCESS")],
        due_offset_days=-5,
        expect=dict(is_overdue=True, payment_status="PARTIALLY_PAID"),
    ),
    Case(
        "draft past due is not overdue",
        [D(500)],
        status="DRAFT",
        due_offset_days=-5,
        expect=dict(is_overdue=False),
    ),
]


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
async def test_invoice_balance(conn: AsyncConnection, case: Case) -> None:
    today = await h.scalar(conn, "SELECT school_today()")
    year, student, user = (
        await h.make_year(conn),
        await h.make_student(conn),
        await h.make_user(conn),
    )
    invoice = await h.make_invoice(
        conn,
        student,
        year,
        case.lines,
        discount=D(case.discount),
        status=case.status,
        due=today + timedelta(days=case.due_offset_days),
    )
    first_payment = None
    for amount, status in case.payments:
        pid = await h.make_payment(conn, invoice, student, user, D(amount), status=status)
        first_payment = first_payment or pid
    for amount, status in case.refunds:
        assert first_payment is not None
        await h.make_refund(conn, first_payment, user, D(amount), status)
    row = (
        (
            await conn.execute(
                text("SELECT * FROM v_invoice_balance WHERE invoice_id=:i"), {"i": invoice}
            )
        )
        .mappings()
        .one()
    )
    for key, expected in case.expect.items():
        assert row[key] == expected, f"{case.id}: {key} = {row[key]!r}, expected {expected!r}"


async def test_student_fee_summary_counts_only_issued_invoices(conn: AsyncConnection) -> None:
    today = await h.scalar(conn, "SELECT school_today()")
    year, user = await h.make_year(conn), await h.make_user(conn)
    student, nothing = await h.make_student(conn), await h.make_student(conn)
    overdue = await h.make_invoice(conn, student, year, [D(1000)], due=today - timedelta(days=3))
    await h.make_payment(conn, overdue, student, user, D(400))
    await h.make_invoice(conn, student, year, [D(2000)], due=today + timedelta(days=10))
    await h.make_invoice(conn, student, year, [D(9999)], status="DRAFT")
    await h.make_invoice(conn, student, year, [D(8888)], status="CANCELLED")
    summary = (
        (
            await conn.execute(
                text("SELECT * FROM v_student_fee_summary WHERE student_id=:s"), {"s": student}
            )
        )
        .mappings()
        .one()
    )
    assert summary["issued_invoices"] == 2
    assert summary["total_net"] == D("3000.00")
    assert summary["total_paid"] == D("400.00")
    assert summary["total_outstanding"] == D("2600.00")
    assert summary["overdue_outstanding"] == D("600.00")
    assert summary["pending_invoices"] == 2
    empty = (
        (
            await conn.execute(
                text("SELECT * FROM v_student_fee_summary WHERE student_id=:s"), {"s": nothing}
            )
        )
        .mappings()
        .one()
    )
    assert empty["issued_invoices"] == 0 and empty["total_outstanding"] == D(0)


async def test_school_today_uses_the_school_timezone(conn: AsyncConnection) -> None:
    ist = await h.scalar(conn, "SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date")
    assert await h.scalar(conn, "SELECT school_today()") == ist
    await conn.execute(text("UPDATE school_settings SET timezone = 'Pacific/Kiritimati'"))
    kiritimati = await h.scalar(conn, "SELECT (now() AT TIME ZONE 'Pacific/Kiritimati')::date")
    assert await h.scalar(conn, "SELECT school_today()") == kiritimati
