"""Tiny row factories for database tests. Plain SQL so the schema, not the ORM, is under test."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


async def scalar(conn: AsyncConnection, sql: str, **params: Any) -> Any:
    return (await conn.execute(text(sql), params)).scalar_one()


def uniq(prefix: str = "x") -> str:
    return f"{prefix}{uuid.uuid4().hex[:10]}"


async def make_year(conn: AsyncConnection, *, current: bool = True) -> uuid.UUID:
    label = uniq("AY")[:20]
    return await scalar(
        conn,
        "INSERT INTO academic_years (label, start_date, end_date, is_current) "
        "VALUES (:l, '2026-04-01', '2027-03-31', :c) RETURNING id",
        l=label,
        c=current,
    )


async def make_user(conn: AsyncConnection, role: str = "TEACHER") -> uuid.UUID:
    return await scalar(
        conn,
        "INSERT INTO users (email, password_hash, role) VALUES (:e, 'not-a-real-hash', :r) RETURNING id",
        e=f"{uniq('u')}@school.test",
        r=role,
    )


async def make_class(
    conn: AsyncConnection, year: uuid.UUID, grade: str = "8", section: str | None = None
) -> uuid.UUID:
    return await scalar(
        conn,
        "INSERT INTO classes (grade, section, academic_year_id) VALUES (:g, :s, :y) RETURNING id",
        g=grade,
        s=section or uniq("S")[:5],
        y=year,
    )


async def make_student(
    conn: AsyncConnection,
    name: str = "Test Student",
    admission: str | None = None,
    admitted: date = date(2026, 4, 1),
) -> uuid.UUID:
    return await scalar(
        conn,
        "INSERT INTO students (admission_number, full_name, admission_date) "
        "VALUES (:a, :n, :d) RETURNING id",
        a=admission if admission is not None else uniq("ADM").upper(),
        n=name,
        d=admitted,
    )


async def enroll(
    conn: AsyncConnection,
    student: uuid.UUID,
    klass: uuid.UUID,
    year: uuid.UUID,
    roll: int | None = None,
) -> uuid.UUID:
    return await scalar(
        conn,
        "INSERT INTO enrollments (student_id, class_id, academic_year_id, roll_number) "
        "VALUES (:s, :c, :y, :r) RETURNING id",
        s=student,
        c=klass,
        y=year,
        r=roll,
    )


async def make_session(
    conn: AsyncConnection, klass: uuid.UUID, day: date, user: uuid.UUID
) -> uuid.UUID:
    return await scalar(
        conn,
        "INSERT INTO attendance_sessions (class_id, attendance_date, marked_by_user_id) "
        "VALUES (:c, :d, :u) RETURNING id",
        c=klass,
        d=day,
        u=user,
    )


async def make_record(
    conn: AsyncConnection, session: uuid.UUID, student: uuid.UUID, status: str
) -> uuid.UUID:
    return await scalar(
        conn,
        "INSERT INTO attendance_records (session_id, student_id, status) VALUES (:s, :st, :x) RETURNING id",
        s=session,
        st=student,
        x=status,
    )


async def make_fee_type(conn: AsyncConnection) -> uuid.UUID:
    return await scalar(conn, "INSERT INTO fee_types (name) VALUES (:n) RETURNING id", n=uniq("FT"))


async def make_invoice(
    conn: AsyncConnection,
    student: uuid.UUID,
    year: uuid.UUID,
    lines: list[Decimal],
    *,
    discount: Decimal = Decimal(0),
    due: date = date(2027, 1, 15),
    status: str = "ISSUED",
    number: str | None = None,
) -> uuid.UUID:
    invoice = await scalar(
        conn,
        "INSERT INTO invoices (invoice_number, student_id, academic_year_id, fee_period, "
        "discount_amount, due_date, status) VALUES (:n, :s, :y, 'Term', :d, :due, :st) RETURNING id",
        n=number or uniq("INV"),
        s=student,
        y=year,
        d=discount,
        due=due,
        st=status,
    )
    fee_type = await make_fee_type(conn)
    for amount in lines:
        await conn.execute(
            text(
                "INSERT INTO invoice_lines (invoice_id, fee_type_id, description, amount) "
                "VALUES (:i, :f, 'line', :a)"
            ),
            {"i": invoice, "f": fee_type, "a": amount},
        )
    return invoice


async def make_payment(
    conn: AsyncConnection,
    invoice: uuid.UUID,
    student: uuid.UUID,
    user: uuid.UUID,
    amount: Decimal,
    *,
    status: str = "SUCCESS",
    key: str | None = None,
) -> uuid.UUID:
    reversed_cols = ", reversed_by, reversal_reason" if status == "REVERSED" else ""
    reversed_vals = ", :u, 'test reversal'" if status == "REVERSED" else ""
    return await scalar(
        conn,
        "INSERT INTO payments (invoice_id, student_id, amount, payment_date, method, status, "
        f"idempotency_key, recorded_by{reversed_cols}) VALUES (:i, :s, :a, '2026-12-01', 'UPI', :st, "
        f":k, :u{reversed_vals}) RETURNING id",
        i=invoice,
        s=student,
        a=amount,
        st=status,
        k=key or uniq("key"),
        u=user,
    )


async def make_refund(
    conn: AsyncConnection,
    payment: uuid.UUID,
    user: uuid.UUID,
    amount: Decimal,
    status: str = "COMPLETED",
) -> uuid.UUID:
    return await scalar(
        conn,
        "INSERT INTO refunds (payment_id, amount, status, reason, created_by) "
        "VALUES (:p, :a, :st, 'test', :u) RETURNING id",
        p=payment,
        a=amount,
        st=status,
        u=user,
    )
