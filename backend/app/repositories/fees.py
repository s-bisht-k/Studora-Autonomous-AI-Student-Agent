"""Fee, invoice and payment queries. Balances always come from the v_invoice_balance view (E4)."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Date,
    Select,
    Uuid,
    and_,
    bindparam,
    column,
    func,
    select,
    table,
    text,
    tuple_,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.fees import FeeType, Invoice, InvoiceLine, Payment
from app.models.school import Enrollment, SchoolClass, Student

VB = table(
    "v_invoice_balance",
    column("invoice_id"),
    column("invoice_number"),
    column("student_id"),
    column("fee_period"),
    column("due_date"),
    column("status"),
    column("gross"),
    column("discount_amount"),
    column("net_amount"),
    column("paid_amount"),
    column("refunded_amount"),
    column("balance"),
    column("outstanding"),
    column("payment_status"),
    column("is_overdue"),
)
VS = table(
    "v_student_fee_summary",
    column("student_id"),
    column("issued_invoices"),
    column("total_net"),
    column("total_paid"),
    column("total_refunded"),
    column("total_outstanding"),
    column("overdue_outstanding"),
    column("pending_invoices"),
)

PENDING_SORTS = {
    "due_date": VB.c.due_date,
    "outstanding": VB.c.outstanding,
    "invoice_number": VB.c.invoice_number,
}


def pending_stmt(
    year_id: uuid.UUID,
    *,
    grade: str | None,
    section: str | None,
    min_outstanding: Decimal | None,
    max_outstanding: Decimal | None,
    overdue_only: bool,
    due_from: date | None,
    due_to: date | None,
) -> Select[Any]:
    stmt = (
        select(
            VB.c.invoice_id,
            VB.c.invoice_number,
            VB.c.student_id,
            VB.c.fee_period,
            VB.c.due_date,
            VB.c.net_amount,
            VB.c.paid_amount,
            VB.c.refunded_amount,
            VB.c.outstanding,
            VB.c.is_overdue,
            VB.c.payment_status,
            Student.admission_number,
            Student.full_name,
            SchoolClass.grade.label("class"),
            SchoolClass.section,
        )
        .join(Student, Student.id == VB.c.student_id)
        .join(
            Enrollment,
            and_(Enrollment.student_id == Student.id, Enrollment.academic_year_id == year_id),
            isouter=True,
        )
        .join(SchoolClass, SchoolClass.id == Enrollment.class_id, isouter=True)
        .where(VB.c.status == "ISSUED", VB.c.outstanding > 0)
    )
    if grade:
        stmt = stmt.where(SchoolClass.grade == grade)
    if section:
        stmt = stmt.where(SchoolClass.section == section)
    if min_outstanding is not None:
        stmt = stmt.where(VB.c.outstanding >= min_outstanding)
    if max_outstanding is not None:
        stmt = stmt.where(VB.c.outstanding <= max_outstanding)
    if overdue_only:
        stmt = stmt.where(VB.c.is_overdue.is_(True))
    if due_from:
        stmt = stmt.where(VB.c.due_date >= due_from)
    if due_to:
        stmt = stmt.where(VB.c.due_date <= due_to)
    return stmt


async def page_pending(
    session: AsyncSession,
    stmt: Select[Any],
    *,
    sort: str,
    descending: bool,
    after: tuple[Any, uuid.UUID] | None,
    limit: int,
) -> list[Any]:
    col = PENDING_SORTS[sort]
    if after is not None:
        key = tuple_(col, VB.c.invoice_id)
        stmt = stmt.where(key < after if descending else key > after)
    order = (
        (col.desc(), VB.c.invoice_id.desc()) if descending else (col.asc(), VB.c.invoice_id.asc())
    )
    return list((await session.execute(stmt.order_by(*order).limit(limit))).all())


async def pending_totals(session: AsyncSession, stmt: Select[Any]) -> tuple[int, Decimal]:
    sub = stmt.subquery()
    row = (
        await session.execute(
            select(func.count(), func.coalesce(func.sum(sub.c.outstanding), 0)).select_from(sub)
        )
    ).one()
    return int(row[0]), Decimal(row[1])


async def balance(session: AsyncSession, invoice_id: uuid.UUID) -> Any | None:
    return (await session.execute(select(VB).where(VB.c.invoice_id == invoice_id))).first()


async def student_summary(session: AsyncSession, student_id: uuid.UUID) -> Any | None:
    return (await session.execute(select(VS).where(VS.c.student_id == student_id))).first()


async def lock_invoice(session: AsyncSession, invoice_id: uuid.UUID) -> Invoice | None:
    """Row lock: serialises concurrent payments on one invoice (no overpayment race)."""
    return (
        await session.execute(select(Invoice).where(Invoice.id == invoice_id).with_for_update())
    ).scalar_one_or_none()


async def get_invoice(session: AsyncSession, invoice_id: uuid.UUID) -> Invoice | None:
    return (
        await session.execute(select(Invoice).where(Invoice.id == invoice_id))
    ).scalar_one_or_none()


async def invoice_by_number(session: AsyncSession, number: str) -> Invoice | None:
    return (
        await session.execute(select(Invoice).where(Invoice.invoice_number == number))
    ).scalar_one_or_none()


async def invoice_lines(session: AsyncSession, invoice_id: uuid.UUID) -> list[Any]:
    stmt = (
        select(
            InvoiceLine.id,
            InvoiceLine.description,
            InvoiceLine.amount,
            FeeType.name.label("fee_type"),
        )
        .join(FeeType, FeeType.id == InvoiceLine.fee_type_id)
        .where(InvoiceLine.invoice_id == invoice_id)
        .order_by(InvoiceLine.description)
    )
    return list((await session.execute(stmt)).all())


async def payments_for(
    session: AsyncSession,
    *,
    invoice_id: uuid.UUID | None = None,
    student_id: uuid.UUID | None = None,
    limit: int = 100,
) -> list[Payment]:
    stmt = select(Payment).order_by(Payment.payment_date.desc(), Payment.id.desc()).limit(limit)
    if invoice_id:
        stmt = stmt.where(Payment.invoice_id == invoice_id)
    if student_id:
        stmt = stmt.where(Payment.student_id == student_id)
    return list((await session.execute(stmt)).scalars())


async def student_invoices(
    session: AsyncSession, student_id: uuid.UUID, limit: int = 100
) -> list[Any]:
    stmt = (
        select(VB).where(VB.c.student_id == student_id).order_by(VB.c.due_date.desc()).limit(limit)
    )
    return list((await session.execute(stmt)).all())


async def list_payments(
    session: AsyncSession,
    *,
    student_id: uuid.UUID | None,
    invoice_id: uuid.UUID | None,
    date_from: date | None,
    date_to: date | None,
    after: tuple[date, uuid.UUID] | None,
    limit: int,
) -> list[Payment]:
    stmt = select(Payment)
    if student_id:
        stmt = stmt.where(Payment.student_id == student_id)
    if invoice_id:
        stmt = stmt.where(Payment.invoice_id == invoice_id)
    if date_from:
        stmt = stmt.where(Payment.payment_date >= date_from)
    if date_to:
        stmt = stmt.where(Payment.payment_date <= date_to)
    if after is not None:
        stmt = stmt.where(tuple_(Payment.payment_date, Payment.id) < after)
    stmt = stmt.order_by(Payment.payment_date.desc(), Payment.id.desc()).limit(limit)
    return list((await session.execute(stmt)).scalars())


async def payment_by_key(session: AsyncSession, key: str) -> Payment | None:
    return (
        await session.execute(select(Payment).where(Payment.idempotency_key == key))
    ).scalar_one_or_none()


async def lock_payment(session: AsyncSession, payment_id: uuid.UUID) -> Payment | None:
    return (
        await session.execute(select(Payment).where(Payment.id == payment_id).with_for_update())
    ).scalar_one_or_none()


async def get_payment(session: AsyncSession, payment_id: uuid.UUID) -> Payment | None:
    return (
        await session.execute(select(Payment).where(Payment.id == payment_id))
    ).scalar_one_or_none()


async def fee_type_by_name(session: AsyncSession, name: str) -> FeeType | None:
    return (await session.execute(select(FeeType).where(FeeType.name == name))).scalar_one_or_none()


async def fee_type_ids(session: AsyncSession, ids: list[uuid.UUID]) -> set[uuid.UUID]:
    rows = await session.execute(select(FeeType.id).where(FeeType.id.in_(ids)))
    return set(rows.scalars())


async def next_invoice_number(session: AsyncSession, year: int) -> str:
    """INV-YYYY-NNNN. Advisory lock serialises numbering inside the transaction."""
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext('invoice_number'))"))
    prefix = f"INV-{year}-"
    last = await session.scalar(
        select(func.max(Invoice.invoice_number)).where(Invoice.invoice_number.like(f"{prefix}%"))
    )
    n = int(str(last).rsplit("-", 1)[1]) + 1 if last else 1
    return f"{prefix}{n:04d}"


async def has_success_payment(session: AsyncSession, invoice_id: uuid.UUID) -> bool:
    found = await session.scalar(
        select(Payment.id)
        .where(Payment.invoice_id == invoice_id, Payment.status == "SUCCESS")
        .limit(1)
    )
    return found is not None


# --------------------------------------------------------------------- collection summary
async def collection(
    session: AsyncSession,
    *,
    date_from: date,
    date_to: date,
    group_by: str,
    tz: str,
    grade: str | None,
    year_id: uuid.UUID,
) -> list[dict[str, Any]]:
    """SUCCESS payments by payment_date minus COMPLETED refunds by (local) created date.

    group_by: none | month | class | method. Refunds belong to the payment's method/class/month of
    the refund date.
    """
    if group_by not in {"none", "month", "class", "method"}:
        raise ValueError(group_by)
    keys = {
        "none": ("literal 'total'", "literal 'total'"),
        "month": (
            "to_char(p.payment_date, 'YYYY-MM')",
            "to_char((rf.created_at AT TIME ZONE :tz)::date, 'YYYY-MM')",
        ),
        "class": (
            "COALESCE(c.grade || c.section, 'UNASSIGNED')",
            "COALESCE(c.grade || c.section, 'UNASSIGNED')",
        ),
        "method": ("p.method", "p.method"),
    }
    pk, rk = keys[group_by]
    pk = pk.replace("literal ", "")
    rk = rk.replace("literal ", "")
    sql = f"""
    WITH pay AS (
        SELECT {pk} AS grp, SUM(p.amount) AS collected, COUNT(*) AS payments
        FROM payments p
        LEFT JOIN enrollments e ON e.student_id = p.student_id AND e.academic_year_id = :yid
        LEFT JOIN classes c ON c.id = e.class_id
        WHERE p.status = 'SUCCESS' AND p.payment_date BETWEEN :df AND :dt
          AND (CAST(:gr AS text) IS NULL OR c.grade = :gr)
        GROUP BY 1
    ), ref AS (
        SELECT {rk} AS grp, SUM(rf.amount) AS refunded
        FROM refunds rf JOIN payments p ON p.id = rf.payment_id
        LEFT JOIN enrollments e ON e.student_id = p.student_id AND e.academic_year_id = :yid
        LEFT JOIN classes c ON c.id = e.class_id
        WHERE rf.status = 'COMPLETED'
          AND (rf.created_at AT TIME ZONE :tz)::date BETWEEN :df AND :dt
          AND (CAST(:gr AS text) IS NULL OR c.grade = :gr)
        GROUP BY 1
    )
    SELECT COALESCE(pay.grp, ref.grp) AS grp, COALESCE(pay.collected, 0) AS collected,
           COALESCE(ref.refunded, 0) AS refunded,
           COALESCE(pay.collected, 0) - COALESCE(ref.refunded, 0) AS net,
           COALESCE(pay.payments, 0) AS payments
    FROM pay FULL JOIN ref ON ref.grp = pay.grp ORDER BY 1
    """  # noqa: S608  # nosec B608 - only whitelisted fragments are interpolated; values are bound
    stmt = text(sql).bindparams(
        bindparam("df", type_=Date()), bindparam("dt", type_=Date()), bindparam("yid", type_=Uuid())
    )
    rows = await session.execute(
        stmt, {"df": date_from, "dt": date_to, "tz": tz, "gr": grade, "yid": year_id}
    )
    return [dict(r._mapping) for r in rows]
