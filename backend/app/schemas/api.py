"""Phase 4 request/response schemas. Requests forbid unknown fields; money is always a string."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.auth import StrictModel

AttendanceStatus = Literal["PRESENT", "ABSENT", "LATE", "EXCUSED"]
PaymentMethod = Literal["CASH", "UPI", "CARD", "BANK", "CHEQUE"]


class Page(BaseModel):
    """Generic list envelope: ``{items, page: {next_cursor, limit}, totals?}``."""

    model_config = ConfigDict(extra="allow")
    items: list[dict[str, Any]]
    page: dict[str, Any]
    totals: dict[str, Any] | None = None


# ---------------------------------------------------------------- students / classes
class StudentCreate(StrictModel):
    admission_number: str = Field(min_length=2, max_length=30)
    full_name: str = Field(min_length=1, max_length=200)
    date_of_birth: date | None = None
    gender: str | None = Field(default=None, max_length=20)
    address: str | None = Field(default=None, max_length=500)
    admission_date: date
    class_id: uuid.UUID | None = None
    internal_notes: str | None = Field(default=None, max_length=1000)


# ---------------------------------------------------------------- attendance
class AttendanceException(StrictModel):
    student_id: uuid.UUID
    status: AttendanceStatus
    remark: str | None = Field(default=None, max_length=200)


class MarkAttendance(StrictModel):
    class_id: uuid.UUID
    attendance_date: date
    default_status: AttendanceStatus = "PRESENT"
    exceptions: list[AttendanceException] = Field(default_factory=list, max_length=200)
    override_non_working_day: bool = False
    reason: str | None = Field(default=None, max_length=300)


# ---------------------------------------------------------------- fees
class InvoiceLineIn(StrictModel):
    fee_type_id: uuid.UUID
    description: str = Field(min_length=1, max_length=200)
    amount: str


class InvoiceCreate(StrictModel):
    student_id: uuid.UUID
    fee_period: str = Field(min_length=1, max_length=40)
    due_date: date
    discount_amount: str = "0.00"
    status: Literal["DRAFT", "ISSUED"] = "ISSUED"
    lines: list[InvoiceLineIn] = Field(min_length=1, max_length=20)


class PaymentCreate(StrictModel):
    invoice_id: uuid.UUID
    amount: str
    method: PaymentMethod
    payment_date: date | None = None
    reference_number: str | None = Field(default=None, max_length=60)


class PaymentReverse(StrictModel):
    reason: str = Field(min_length=3, max_length=300)


# ---------------------------------------------------------------- find_students / result sets
class FindSpec(StrictModel):
    """Validated query spec for the composite student search (also the result-set spec)."""

    kind: Literal["find_students"] = "find_students"
    class_name: str | None = Field(default=None, max_length=20, alias="class")
    status: Literal["ACTIVE", "TRANSFERRED", "ALUMNI", "INACTIVE"] | None = "ACTIVE"
    date_from: date | None = None
    date_to: date | None = None
    attendance_below: str | None = None
    attendance_min: str | None = None
    attendance_max: str | None = None
    fee_status: Literal["any", "pending", "overdue"] = "any"
    outstanding_min: str | None = None
    outstanding_max: str | None = None

    model_config = ConfigDict(extra="forbid", populate_by_name=True, str_strip_whitespace=True)


class ResultSetCreate(StrictModel):
    spec: FindSpec


# ---------------------------------------------------------------- pending actions
class PendingActionCreate(StrictModel):
    type: Literal["MARK_ATTENDANCE", "RECORD_PAYMENT"]
    payload: dict[str, Any]
    session_id: uuid.UUID | None = None


class PendingActionOut(BaseModel):
    id: uuid.UUID
    type: str
    status: str
    preview: str
    expires_at: datetime
    result_ref: str | None = None
