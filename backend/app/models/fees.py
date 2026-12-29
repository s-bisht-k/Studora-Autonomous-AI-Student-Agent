"""Fees: structures, invoices, payments, refunds. Money is NUMERIC(12,2)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models._common import (
    INVOICE_STATUSES,
    MONEY,
    PAYMENT_METHODS,
    PAYMENT_STATUSES,
    REFUND_STATUSES,
    created_at_column,
    one_of,
    pk_column,
    updated_at_column,
)


class FeeType(Base):
    __tablename__ = "fee_types"

    id: Mapped[uuid.UUID] = pk_column()
    name: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)


class FeeStructure(Base):
    __tablename__ = "fee_structures"
    __table_args__ = (
        CheckConstraint("amount >= 0", name="amount_nonneg"),
        CheckConstraint("due_day BETWEEN 1 AND 28", name="due_day_range"),
        one_of("frequency", ("MONTHLY", "TERM", "ANNUAL", "ONE_TIME"), "frequency_valid"),
    )

    id: Mapped[uuid.UUID] = pk_column()
    academic_year_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("academic_years.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    class_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("classes.id", ondelete="RESTRICT")
    )
    fee_type_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("fee_types.id", ondelete="RESTRICT"), nullable=False
    )
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    frequency: Mapped[str] = mapped_column(String(10), nullable=False)
    due_day: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default=text("10"))


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (
        CheckConstraint("discount_amount >= 0", name="discount_nonneg"),
        one_of("status", INVOICE_STATUSES, "status_valid"),
        Index("ix_invoices_student_id", "student_id"),
        Index(
            "ix_invoices_due_date_issued", "due_date", postgresql_where=text("status = 'ISSUED'")
        ),
    )

    id: Mapped[uuid.UUID] = pk_column()
    invoice_number: Mapped[str] = mapped_column(String(30), nullable=False, unique=True)
    student_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("students.id", ondelete="RESTRICT"), nullable=False
    )
    academic_year_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("academic_years.id", ondelete="RESTRICT"), nullable=False
    )
    fee_period: Mapped[str] = mapped_column(String(40), nullable=False)
    discount_amount: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, server_default=text("0")
    )
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="DRAFT")
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class InvoiceLine(Base):
    __tablename__ = "invoice_lines"
    __table_args__ = (CheckConstraint("amount >= 0", name="amount_nonneg"),)

    id: Mapped[uuid.UUID] = pk_column()
    invoice_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("invoices.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    fee_type_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("fee_types.id", ondelete="RESTRICT"), nullable=False
    )
    description: Mapped[str] = mapped_column(String(200), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        one_of("status", PAYMENT_STATUSES, "status_valid"),
        one_of("method", PAYMENT_METHODS, "method_valid"),
        CheckConstraint(
            "status <> 'REVERSED' OR (reversal_reason IS NOT NULL AND reversed_by IS NOT NULL)",
            name="reversal_documented",
        ),
        UniqueConstraint("idempotency_key", name="uq_payments_idempotency_key"),
        Index("ix_payments_invoice_id_status", "invoice_id", "status"),
        Index("ix_payments_payment_date", "payment_date"),
        Index("ix_payments_student_id", "student_id"),
    )

    id: Mapped[uuid.UUID] = pk_column()
    invoice_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("invoices.id", ondelete="RESTRICT"), nullable=False
    )
    student_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("students.id", ondelete="RESTRICT"), nullable=False
    )
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    payment_date: Mapped[date] = mapped_column(Date, nullable=False)
    method: Mapped[str] = mapped_column(String(10), nullable=False)
    reference_number: Mapped[str | None] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(100), nullable=False)
    recorded_by: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    reversed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    reversal_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class Refund(Base):
    __tablename__ = "refunds"
    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        one_of("status", REFUND_STATUSES, "status_valid"),
    )

    id: Mapped[uuid.UUID] = pk_column()
    payment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("payments.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = created_at_column()
