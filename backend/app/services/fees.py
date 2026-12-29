"""Invoices, payments (idempotent, race-safe), pending lists and collection summaries."""

from __future__ import annotations

import re
import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.core.money import money_str, parse_money
from app.core.pagination import MAX_PAGE_SIZE
from app.core.permissions import (
    Actor,
    NotFoundError,
    Permission,
    ensure,
)
from app.core.timeutil import month_range
from app.models.fees import Invoice, InvoiceLine, Payment
from app.models.school import Student
from app.repositories import fees as repo
from app.repositories import school as school_repo
from app.services import audit
from app.services.common import (
    check_range,
    decode_key,
    encode_key,
    parse_date,
    parse_decimal,
    parse_uuid,
    require_year,
    today,
)
from app.services.students import resolve_class_filter

KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{8,100}$")


def _money_row(d: dict[str, Any], keys: tuple[str, ...]) -> None:
    for k in keys:
        if k in d and d[k] is not None:
            d[k] = money_str(d[k])


def _pending_item(row: Any) -> dict[str, Any]:
    d = dict(row._mapping)
    d["invoice_id"] = str(d["invoice_id"])
    d["student_id"] = str(d["student_id"])
    d["due_date"] = d["due_date"].isoformat()
    _money_row(d, ("net_amount", "paid_amount", "refunded_amount", "outstanding"))
    return d


async def pending_fees(
    session: AsyncSession,
    actor: Actor,
    settings: Settings,
    *,
    class_name: str | None,
    min_outstanding: str | None,
    max_outstanding: str | None,
    overdue_only: bool,
    due_from: date | None,
    due_to: date | None,
    sort: str,
    order: str,
    limit: int,
    cursor: str | None,
) -> dict[str, Any]:
    ensure(actor, Permission.INVOICE_READ)
    limit = max(1, min(limit, MAX_PAGE_SIZE))
    year = await require_year(session)
    grade, section = resolve_class_filter(class_name)
    lo = parse_money(min_outstanding, "min_outstanding") if min_outstanding else None
    hi = parse_money(max_outstanding, "max_outstanding") if max_outstanding else None
    if lo is not None and hi is not None and lo > hi:
        raise AppError("INVALID_RANGE", "min_outstanding is greater than max_outstanding.", 422)
    stmt = repo.pending_stmt(
        year.id,
        grade=grade,
        section=section,
        min_outstanding=lo,
        max_outstanding=hi,
        overdue_only=overdue_only,
        due_from=due_from,
        due_to=due_to,
    )
    after = None
    if cursor:
        v, i = decode_key(cursor, 2)
        val: Any = {"due_date": parse_date, "outstanding": parse_decimal}.get(sort, str)(v)
        after = (val, parse_uuid(i))
    rows = await repo.page_pending(
        session, stmt, sort=sort, descending=order == "desc", after=after, limit=limit + 1
    )
    more = len(rows) > limit
    rows = rows[:limit]
    count, total = await repo.pending_totals(session, stmt)
    nxt = None
    if more:
        last = rows[-1]
        nxt = encode_key(getattr(last, sort), last.invoice_id)
    return {
        "items": [_pending_item(r) for r in rows],
        "page": {"next_cursor": nxt, "limit": limit},
        "totals": {"invoices": count, "outstanding": money_str(total)},
        "definition": "Pending = ISSUED invoices with outstanding > 0; overdue = pending and "
        "due_date "
        "before today (school timezone). outstanding = net - paid(SUCCESS) + refunded(COMPLETED).",
        "as_of": today(settings).isoformat(),
    }


async def collection_summary(
    session: AsyncSession,
    actor: Actor,
    settings: Settings,
    *,
    date_from: date | None,
    date_to: date | None,
    group_by: str,
    class_name: str | None,
) -> dict[str, Any]:
    ensure(actor, Permission.PAYMENT_READ)
    day = today(settings)
    if date_from or date_to:
        start: date = date_from or date_to  # type: ignore[assignment]
        end: date = date_to or date_from  # type: ignore[assignment]
    else:
        start, end = month_range(day)
    school = await school_repo.get_settings(session)
    check_range(start, end, school.report_max_date_range_days)
    year = await require_year(session)
    grade, section = resolve_class_filter(class_name)
    if section is not None:
        raise AppError("INVALID_CLASS", "Use a grade (e.g. 8) for collection summaries.", 422)
    rows = await repo.collection(
        session,
        date_from=start,
        date_to=end,
        group_by=group_by,
        tz=settings.SCHOOL_TZ,
        grade=grade,
        year_id=year.id,
    )
    items = [
        {
            "group": r["grp"],
            "collected": money_str(r["collected"]),
            "refunded": money_str(r["refunded"]),
            "net": money_str(r["net"]),
            "payments": int(r["payments"]),
        }
        for r in rows
    ]
    total = sum((Decimal(r["net"]) for r in rows), Decimal(0))
    return {
        "range": {
            "from": start.isoformat(),
            "to": end.isoformat(),
            "defaulted": not (date_from or date_to),
        },
        "definition": "SUCCESS payments by payment_date in range, minus COMPLETED refunds "
        "created in range.",
        "items": items,
        "net_total": money_str(total),
    }


# ------------------------------------------------------------------ invoices
def _invoice_dict(inv: Invoice, bal: Any | None, lines: list[Any]) -> dict[str, Any]:
    d: dict[str, Any] = {
        "id": str(inv.id),
        "invoice_number": inv.invoice_number,
        "student_id": str(inv.student_id),
        "fee_period": inv.fee_period,
        "due_date": inv.due_date.isoformat(),
        "status": inv.status,
        "discount_amount": money_str(inv.discount_amount),
        "lines": [
            {
                "id": str(x.id),
                "fee_type": x.fee_type,
                "description": x.description,
                "amount": money_str(x.amount),
            }
            for x in lines
        ],
    }
    if bal is not None:
        d.update(
            net_amount=money_str(bal.net_amount),
            paid_amount=money_str(bal.paid_amount),
            refunded_amount=money_str(bal.refunded_amount),
            outstanding=money_str(bal.outstanding),
            payment_status=bal.payment_status,
            is_overdue=bool(bal.is_overdue),
        )
    return d


async def get_invoice(session: AsyncSession, actor: Actor, invoice_id: uuid.UUID) -> dict[str, Any]:
    ensure(actor, Permission.INVOICE_READ)
    inv = await repo.get_invoice(session, invoice_id)
    if inv is None:
        raise NotFoundError("Invoice not found.")
    return _invoice_dict(
        inv, await repo.balance(session, inv.id), await repo.invoice_lines(session, inv.id)
    )


async def create_invoice(
    session: AsyncSession, actor: Actor, settings: Settings, body: Any
) -> dict[str, Any]:
    ensure(actor, Permission.INVOICE_WRITE)
    if await session.get(Student, body.student_id) is None:
        raise NotFoundError("Student not found.")
    year = await require_year(session)
    amounts = [parse_money(x.amount, "line amount") for x in body.lines]
    if any(a < 0 for a in amounts):
        raise AppError("INVALID_AMOUNT", "Line amounts cannot be negative.", 422)
    discount = parse_money(body.discount_amount, "discount_amount")
    gross = sum(amounts, Decimal(0))
    if discount < 0 or discount > gross:
        raise AppError(
            "DISCOUNT_EXCEEDS_GROSS", "Discount must be between 0 and the invoice total.", 422
        )
    known = await repo.fee_type_ids(session, [x.fee_type_id for x in body.lines])
    if {x.fee_type_id for x in body.lines} - known:
        raise AppError("UNKNOWN_FEE_TYPE", "One or more fee types do not exist.", 422)
    number = await repo.next_invoice_number(session, today(settings).year)
    inv = Invoice(
        invoice_number=number,
        student_id=body.student_id,
        academic_year_id=year.id,
        fee_period=body.fee_period,
        discount_amount=discount,
        due_date=body.due_date,
        status=body.status,
        created_by=actor.user_id,
    )
    session.add(inv)
    await session.flush()
    for line, amount in zip(body.lines, amounts, strict=True):
        session.add(
            InvoiceLine(
                invoice_id=inv.id,
                fee_type_id=line.fee_type_id,
                description=line.description,
                amount=amount,
            )
        )
    await session.flush()
    await audit.log(
        session,
        action="INVOICE_CREATED",
        actor=actor,
        resource_type="invoice",
        resource_id=inv.id,
        metadata={"amount": money_str(gross - discount), "student_id": str(body.student_id)},
    )
    return await get_invoice(session, actor, inv.id)


async def cancel_invoice(
    session: AsyncSession, actor: Actor, invoice_id: uuid.UUID
) -> dict[str, Any]:
    ensure(actor, Permission.INVOICE_WRITE)
    inv = await repo.lock_invoice(session, invoice_id)
    if inv is None:
        raise NotFoundError("Invoice not found.")
    if inv.status == "CANCELLED":
        raise AppError("ALREADY_CANCELLED", "The invoice is already cancelled.", 409)
    if await repo.has_success_payment(session, inv.id):
        raise AppError("HAS_PAYMENTS", "Reverse the payments before cancelling this invoice.", 409)
    inv.status = "CANCELLED"
    await session.flush()
    await audit.log(
        session,
        action="INVOICE_CANCELLED",
        actor=actor,
        resource_type="invoice",
        resource_id=inv.id,
    )
    return await get_invoice(session, actor, inv.id)


async def student_fees(
    session: AsyncSession, actor: Actor, student_id: uuid.UUID
) -> dict[str, Any]:
    ensure(actor, Permission.INVOICE_READ)
    if await session.get(Student, student_id) is None:
        raise NotFoundError("Student not found.")
    s = await repo.student_summary(session, student_id)
    invoices = await repo.student_invoices(session, student_id)
    payments = await repo.payments_for(session, student_id=student_id)
    items = []
    for r in invoices:
        d = dict(r._mapping)
        items.append(
            {
                "invoice_id": str(d["invoice_id"]),
                "invoice_number": d["invoice_number"],
                "fee_period": d["fee_period"],
                "due_date": d["due_date"].isoformat(),
                "status": d["status"],
                "net_amount": money_str(d["net_amount"]),
                "paid_amount": money_str(d["paid_amount"]),
                "outstanding": money_str(d["outstanding"]),
                "payment_status": d["payment_status"],
                "is_overdue": bool(d["is_overdue"]),
            }
        )
    return {
        "student_id": str(student_id),
        "summary": None
        if s is None
        else {
            "total_invoiced": money_str(s.total_net),
            "total_paid": money_str(s.total_paid),
            "total_refunded": money_str(s.total_refunded),
            "outstanding": money_str(s.total_outstanding),
            "overdue_outstanding": money_str(s.overdue_outstanding),
            "pending_invoices": int(s.pending_invoices),
        },
        "invoices": items,
        "payments": [payment_dict(p) for p in payments],
    }


async def list_invoices(
    session: AsyncSession,
    actor: Actor,
    *,
    student_id: uuid.UUID | None,
    limit: int,
    invoice_number: str | None = None,
) -> list[dict[str, Any]]:
    ensure(actor, Permission.INVOICE_READ)
    if invoice_number is not None:  # exact lookup (used by the MCP prepare_record_payment tool)
        inv = await repo.invoice_by_number(session, invoice_number.strip().upper())
        if inv is None:
            return []
        return [await get_invoice(session, actor, inv.id)]
    if student_id is None:
        raise AppError(
            "FILTER_REQUIRED", "Filter invoices by student_id (use /fees/pending for lists).", 422
        )
    data = await student_fees(session, actor, student_id)
    invoices: list[dict[str, Any]] = data["invoices"]
    return invoices[: max(1, min(limit, MAX_PAGE_SIZE))]


# ------------------------------------------------------------------ payments
def payment_dict(p: Payment) -> dict[str, Any]:
    return {
        "id": str(p.id),
        "invoice_id": str(p.invoice_id),
        "student_id": str(p.student_id),
        "amount": money_str(p.amount),
        "payment_date": p.payment_date.isoformat(),
        "method": p.method,
        "reference_number": p.reference_number,
        "status": p.status,
        "reversal_reason": p.reversal_reason,
    }


def _same_request(
    p: Payment,
    actor: Actor,
    invoice_id: uuid.UUID,
    amount: Decimal,
    method: str,
    reference: str | None,
) -> bool:
    return (
        p.invoice_id == invoice_id
        and Decimal(p.amount) == amount
        and p.method == method
        and (p.reference_number or None) == (reference or None)
        and p.recorded_by == actor.user_id
    )


async def record_payment(
    session: AsyncSession,
    actor: Actor,
    settings: Settings,
    body: Any,
    idempotency_key: str,
    *,
    dry_run: bool = False,
) -> tuple[dict[str, Any], bool]:
    """Returns (payment, replayed). Same key + same request -> original result; same key +
    different request -> 409. The invoice row lock serialises concurrent payments."""
    ensure(actor, Permission.PAYMENT_RECORD)
    if not KEY_RE.match(idempotency_key or ""):
        raise AppError(
            "INVALID_IDEMPOTENCY_KEY", "Idempotency-Key must be 8-100 safe characters.", 422
        )
    amount = parse_money(body.amount)
    if amount <= 0:
        raise AppError("INVALID_AMOUNT", "Amount must be greater than zero.", 422)
    day = body.payment_date or today(settings)
    if day > today(settings):
        raise AppError("FUTURE_DATE", "Payment date cannot be in the future.", 422)

    def replay(p: Payment) -> tuple[dict[str, Any], bool]:
        if not _same_request(p, actor, body.invoice_id, amount, body.method, body.reference_number):
            raise AppError(
                "IDEMPOTENCY_CONFLICT",
                "That Idempotency-Key was already used for a different payment.",
                409,
            )
        return payment_dict(p), True

    if not dry_run and (prior := await repo.payment_by_key(session, idempotency_key)):
        return replay(prior)
    inv = await (
        repo.get_invoice(session, body.invoice_id)
        if dry_run
        else repo.lock_invoice(session, body.invoice_id)
    )
    if inv is None:
        raise NotFoundError("Invoice not found.")
    if not dry_run and (prior := await repo.payment_by_key(session, idempotency_key)):
        return replay(prior)  # a concurrent request with this key committed while we waited
    if inv.status != "ISSUED":
        raise AppError("INVOICE_NOT_PAYABLE", "Only ISSUED invoices accept payments.", 409)
    bal = await repo.balance(session, inv.id)
    outstanding = Decimal(bal.outstanding) if bal is not None else Decimal(0)
    school = await school_repo.get_settings(session)
    if amount > outstanding and not school.allow_overpayment:
        raise AppError(
            "OVERPAYMENT",
            "The payment is more than the outstanding amount.",
            409,
            [{"outstanding": money_str(outstanding)}],
        )
    if dry_run:
        return {
            "invoice_id": str(inv.id),
            "invoice_number": inv.invoice_number,
            "amount": money_str(amount),
            "outstanding_before": money_str(outstanding),
            "student_id": str(inv.student_id),
        }, False
    payment = Payment(
        invoice_id=inv.id,
        student_id=inv.student_id,
        amount=amount,
        payment_date=day,
        method=body.method,
        reference_number=body.reference_number,
        status="SUCCESS",
        idempotency_key=idempotency_key,
        recorded_by=actor.user_id,
    )
    try:
        async with session.begin_nested():
            session.add(payment)
            await session.flush()
    except IntegrityError:
        raise AppError(
            "IDEMPOTENCY_CONFLICT", "That Idempotency-Key is already in use.", 409
        ) from None
    await audit.log(
        session,
        action="PAYMENT_RECORDED",
        actor=actor,
        resource_type="payment",
        resource_id=payment.id,
        metadata={"amount": money_str(amount), "invoice_id": str(inv.id), "method": body.method},
    )
    return payment_dict(payment), False


async def reverse_payment(
    session: AsyncSession, actor: Actor, payment_id: uuid.UUID, reason: str
) -> dict[str, Any]:
    ensure(actor, Permission.PAYMENT_REVERSE)
    p = await repo.lock_payment(session, payment_id)
    if p is None:
        raise NotFoundError("Payment not found.")
    if p.status != "SUCCESS":
        raise AppError("NOT_REVERSIBLE", "Only SUCCESS payments can be reversed.", 409)
    p.status = "REVERSED"
    p.reversed_by = actor.user_id
    p.reversal_reason = reason
    await session.flush()
    await audit.log(
        session,
        action="PAYMENT_REVERSED",
        actor=actor,
        resource_type="payment",
        resource_id=p.id,
        metadata={"amount": money_str(p.amount), "reason": reason, "invoice_id": str(p.invoice_id)},
    )
    return payment_dict(p)


async def list_payments(
    session: AsyncSession,
    actor: Actor,
    *,
    student_id: uuid.UUID | None,
    invoice_id: uuid.UUID | None,
    date_from: date | None,
    date_to: date | None,
    limit: int,
    cursor: str | None,
) -> tuple[list[dict[str, Any]], str | None]:
    ensure(actor, Permission.PAYMENT_READ)
    limit = max(1, min(limit, MAX_PAGE_SIZE))
    after = None
    if cursor:
        v, i = decode_key(cursor, 2)
        after = (parse_date(v), parse_uuid(i))
    rows = await repo.list_payments(
        session,
        student_id=student_id,
        invoice_id=invoice_id,
        date_from=date_from,
        date_to=date_to,
        after=after,
        limit=limit + 1,
    )
    more = len(rows) > limit
    rows = rows[:limit]
    nxt = encode_key(rows[-1].payment_date, rows[-1].id) if more else None
    return [payment_dict(p) for p in rows], nxt
