"""DB-03, DB-05, DB-06 (database half): the database itself refuses bad data."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from tests import db_helpers as h

pytestmark = pytest.mark.integration


async def rejected(conn: AsyncConnection, action: Callable[[], Awaitable[object]]) -> str:
    """Run ``action`` in a savepoint, require an IntegrityError, return its message."""
    with pytest.raises(IntegrityError) as exc:
        async with conn.begin_nested():
            await action()
    return str(exc.value.orig)


async def test_admission_number_must_be_unique(conn: AsyncConnection) -> None:
    await h.make_student(conn, admission="2026-0001")
    message = await rejected(conn, lambda: h.make_student(conn, admission="2026-0001"))
    assert "uq_students_admission_number" in message


@pytest.mark.parametrize("bad", ["abc-1", " 2026-0002", "2026-0002 ", ""])
async def test_admission_number_must_be_normalized(conn: AsyncConnection, bad: str) -> None:
    message = await rejected(conn, lambda: h.make_student(conn, admission=bad))
    assert "ck_students_admission_normalized" in message


async def test_invoice_number_must_be_unique(conn: AsyncConnection) -> None:
    year, student = await h.make_year(conn), await h.make_student(conn)
    await h.make_invoice(conn, student, year, [Decimal(10)], number="INV-1")
    message = await rejected(
        conn, lambda: h.make_invoice(conn, student, year, [Decimal(10)], number="INV-1")
    )
    assert "uq_invoices_invoice_number" in message


async def test_user_email_unique_ignoring_case(conn: AsyncConnection) -> None:
    await conn.execute(
        text(
            "INSERT INTO users (email, password_hash, role) VALUES ('A@School.test','x','TEACHER')"
        )
    )
    message = await rejected(
        conn,
        lambda: conn.execute(
            text(
                "INSERT INTO users (email, password_hash, role) VALUES ('a@school.TEST','x','TEACHER')"
            )
        ),
    )
    assert "uq_users_email" in message


async def test_foreign_key_rejects_unknown_parent(conn: AsyncConnection) -> None:
    user = await h.make_user(conn)
    year = await h.make_year(conn)
    klass = await h.make_class(conn, year)
    session = await h.make_session(conn, klass, date(2026, 12, 1), user)
    ghost = "00000000-0000-0000-0000-000000000001"
    message = await rejected(conn, lambda: h.make_record(conn, session, ghost, "PRESENT"))  # type: ignore[arg-type]
    assert "fk_attendance_records_student_id_students" in message


async def test_cannot_delete_rows_that_money_or_attendance_depend_on(conn: AsyncConnection) -> None:
    year, student = await h.make_year(conn), await h.make_student(conn)
    await h.make_invoice(conn, student, year, [Decimal(100)])
    message = await rejected(
        conn, lambda: conn.execute(text("DELETE FROM students WHERE id = :i"), {"i": student})
    )
    assert "fk_invoices_student_id_students" in message


@pytest.mark.parametrize(
    ("sql", "constraint"),
    [
        (
            "INSERT INTO fee_structures (academic_year_id, fee_type_id, amount, frequency) "
            "VALUES (:y, :f, -1, 'MONTHLY')",
            "ck_fee_structures_amount_nonneg",
        ),
        (
            "INSERT INTO fee_structures (academic_year_id, fee_type_id, amount, frequency, due_day) "
            "VALUES (:y, :f, 1, 'MONTHLY', 31)",
            "ck_fee_structures_due_day_range",
        ),
        (
            "INSERT INTO fee_structures (academic_year_id, fee_type_id, amount, frequency) "
            "VALUES (:y, :f, 1, 'WEEKLY')",
            "ck_fee_structures_frequency_valid",
        ),
    ],
)
async def test_fee_structure_checks(conn: AsyncConnection, sql: str, constraint: str) -> None:
    year, fee_type = await h.make_year(conn), await h.make_fee_type(conn)
    message = await rejected(conn, lambda: conn.execute(text(sql), {"y": year, "f": fee_type}))
    assert constraint in message


async def test_money_checks_on_invoices_payments_refunds(conn: AsyncConnection) -> None:
    year, student, user = (
        await h.make_year(conn),
        await h.make_student(conn),
        await h.make_user(conn),
    )
    invoice = await h.make_invoice(conn, student, year, [Decimal(100)])
    fee_type = await h.make_fee_type(conn)
    assert "ck_invoices_discount_nonneg" in await rejected(
        conn, lambda: h.make_invoice(conn, student, year, [Decimal(100)], discount=Decimal(-1))
    )
    assert "ck_invoice_lines_amount_nonneg" in await rejected(
        conn,
        lambda: conn.execute(
            text(
                "INSERT INTO invoice_lines (invoice_id, fee_type_id, description, amount) "
                "VALUES (:i, :f, 'x', -0.01)"
            ),
            {"i": invoice, "f": fee_type},
        ),
    )
    assert "ck_payments_amount_positive" in await rejected(
        conn, lambda: h.make_payment(conn, invoice, student, user, Decimal(0))
    )
    payment = await h.make_payment(conn, invoice, student, user, Decimal(10))
    assert "ck_refunds_amount_positive" in await rejected(
        conn, lambda: h.make_refund(conn, payment, user, Decimal(0))
    )


async def test_invalid_status_values_are_rejected(conn: AsyncConnection) -> None:
    year, user = await h.make_year(conn), await h.make_user(conn)
    student = await h.make_student(conn)
    invoice = await h.make_invoice(conn, student, year, [Decimal(100)])
    klass = await h.make_class(conn, year)
    session = await h.make_session(conn, klass, date(2026, 12, 1), user)
    assert "ck_students_status_valid" in await rejected(
        conn,
        lambda: conn.execute(text("UPDATE students SET status='GONE' WHERE id=:i"), {"i": student}),
    )
    assert "ck_attendance_records_status_valid" in await rejected(
        conn, lambda: h.make_record(conn, session, student, "SICK")
    )
    assert "ck_payments_status_valid" in await rejected(
        conn, lambda: h.make_payment(conn, invoice, student, user, Decimal(5), status="DONE")
    )
    assert "ck_users_role_valid" in await rejected(
        conn, lambda: conn.execute(text("UPDATE users SET role='PARENT' WHERE id=:i"), {"i": user})
    )


async def test_reversed_payment_must_record_who_and_why(conn: AsyncConnection) -> None:
    year, student, user = (
        await h.make_year(conn),
        await h.make_student(conn),
        await h.make_user(conn),
    )
    invoice = await h.make_invoice(conn, student, year, [Decimal(100)])
    message = await rejected(
        conn,
        lambda: conn.execute(
            text(
                "INSERT INTO payments (invoice_id, student_id, amount, payment_date, method, status, "
                "idempotency_key, recorded_by) VALUES (:i, :s, 5, '2026-12-01', 'CASH', 'REVERSED', 'k1', :u)"
            ),
            {"i": invoice, "s": student, "u": user},
        ),
    )
    assert "ck_payments_reversal_documented" in message
    await h.make_payment(
        conn, invoice, student, user, Decimal(5), status="REVERSED"
    )  # documented: ok


async def test_duplicate_attendance_session_is_impossible(conn: AsyncConnection) -> None:
    year, user = await h.make_year(conn), await h.make_user(conn)
    klass = await h.make_class(conn, year)
    await h.make_session(conn, klass, date(2026, 12, 1), user)
    message = await rejected(conn, lambda: h.make_session(conn, klass, date(2026, 12, 1), user))
    assert "uq_attendance_sessions_class_date" in message
    await h.make_session(conn, klass, date(2026, 12, 2), user)  # another day is fine


async def test_duplicate_attendance_record_is_impossible(conn: AsyncConnection) -> None:
    year, user = await h.make_year(conn), await h.make_user(conn)
    klass, student = await h.make_class(conn, year), await h.make_student(conn)
    session = await h.make_session(conn, klass, date(2026, 12, 1), user)
    await h.make_record(conn, session, student, "PRESENT")
    message = await rejected(conn, lambda: h.make_record(conn, session, student, "ABSENT"))
    assert "uq_attendance_records_session_student" in message


async def test_payment_idempotency_key_is_unique(conn: AsyncConnection) -> None:
    year, student, user = (
        await h.make_year(conn),
        await h.make_student(conn),
        await h.make_user(conn),
    )
    invoice = await h.make_invoice(conn, student, year, [Decimal(100)])
    await h.make_payment(conn, invoice, student, user, Decimal(10), key="same-key")
    message = await rejected(
        conn, lambda: h.make_payment(conn, invoice, student, user, Decimal(10), key="same-key")
    )
    assert "uq_payments_idempotency_key" in message


async def test_discount_above_gross_is_rejected_when_the_transaction_commits(
    conn: AsyncConnection,
) -> None:
    year, student = await h.make_year(conn), await h.make_student(conn)
    await conn.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))  # fire the deferred trigger now
    message = await rejected(
        conn,
        lambda: h.make_invoice(conn, student, year, [Decimal(100)], discount=Decimal("100.01")),
    )
    assert "exceeds invoice gross" in message
    # equal to gross is allowed, and so is a discount on an invoice whose lines arrive later
    await conn.execute(text("SET CONSTRAINTS ALL DEFERRED"))
    await h.make_invoice(conn, student, year, [Decimal(100)], discount=Decimal(100))
    await conn.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))


async def test_removing_a_line_cannot_push_gross_below_discount(conn: AsyncConnection) -> None:
    year, student = await h.make_year(conn), await h.make_student(conn)
    invoice = await h.make_invoice(
        conn, student, year, [Decimal(60), Decimal(40)], discount=Decimal(70)
    )
    await conn.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    message = await rejected(
        conn,
        lambda: conn.execute(
            text("DELETE FROM invoice_lines WHERE invoice_id = :i AND amount = 40"), {"i": invoice}
        ),
    )
    assert "exceeds invoice gross" in message


async def test_school_settings_is_a_single_row(conn: AsyncConnection) -> None:
    message = await rejected(
        conn, lambda: conn.execute(text("INSERT INTO school_settings (id) VALUES (2)"))
    )
    assert "ck_school_settings_single_row" in message
    assert "late_weight_range" in await rejected(
        conn, lambda: conn.execute(text("UPDATE school_settings SET late_weight = 1.5"))
    )


async def test_only_one_academic_year_can_be_current(conn: AsyncConnection) -> None:
    await h.make_year(conn, current=True)
    message = await rejected(conn, lambda: h.make_year(conn, current=True))
    assert "uq_academic_years_single_current" in message
    await h.make_year(conn, current=False)


async def test_internal_notes_are_length_capped(conn: AsyncConnection) -> None:
    student = await h.make_student(conn)
    await conn.execute(
        text("UPDATE students SET internal_notes = :n WHERE id = :i"),
        {"n": "x" * 1000, "i": student},
    )
    message = await rejected(
        conn,
        lambda: conn.execute(
            text("UPDATE students SET internal_notes = :n WHERE id = :i"),
            {"n": "x" * 1001, "i": student},
        ),
    )
    assert "ck_students_notes_length" in message


async def test_one_enrollment_per_student_per_year_and_unique_roll_numbers(
    conn: AsyncConnection,
) -> None:
    year = await h.make_year(conn)
    c1, c2 = await h.make_class(conn, year), await h.make_class(conn, year)
    s1, s2 = await h.make_student(conn), await h.make_student(conn)
    await h.make_class(conn, year, grade="9", section="Q")
    await h.enroll(conn, s1, c1, year, roll=1)
    assert "uq_enrollments_student_year" in await rejected(
        conn, lambda: h.enroll(conn, s1, c2, year, roll=1)
    )
    assert "uq_enrollments_class_roll" in await rejected(
        conn, lambda: h.enroll(conn, s2, c1, year, roll=1)
    )
    await h.enroll(conn, s2, c1, year, roll=2)
