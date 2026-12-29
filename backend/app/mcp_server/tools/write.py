"""Prepare-only write tools (INV-5, D-06). They create a pending action; only a human confirm executes it.

There is deliberately no confirm/execute tool in this package.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from app.mcp_server import envelope
from app.mcp_server.tools.base import ADMISSION, CLASS_NAME, MONEY, ToolContext, ToolInput

Status = Literal["PRESENT", "ABSENT", "LATE", "EXCUSED"]


class StudentException(ToolInput):
    student_ref: Annotated[
        str,
        Field(
            min_length=2,
            max_length=40,
            description="Admission number (e.g. 2024-0153) or student id. Never a name.",
        ),
    ]
    status: Status


class PrepareMarkAttendanceIn(ToolInput):
    class_id: uuid.UUID | None = None
    class_name: Annotated[str, Field(pattern=CLASS_NAME)] | None = Field(
        default=None, alias="class"
    )
    date: date
    default_status: Status = "PRESENT"
    exceptions: Annotated[list[StudentException], Field(max_length=60)] = Field(
        default_factory=list
    )
    reason: Annotated[str, Field(max_length=300)] | None = None

    model_config = ToolInput.model_config | {"populate_by_name": True}

    @model_validator(mode="after")
    def _one_class(self) -> Self:
        if (self.class_id is None) == (self.class_name is None):
            raise ValueError("give exactly one of class_id or class")
        return self


async def prepare_mark_attendance(ctx: ToolContext, a: PrepareMarkAttendanceIn) -> dict[str, Any]:
    row = await ctx.class_row(a.class_id, a.class_name)
    exceptions = []
    for ex in a.exceptions:
        exceptions.append(
            {"student_id": await ctx.student_ref(ex.student_ref), "status": ex.status}
        )
    payload: dict[str, Any] = {
        "class_id": row["id"],
        "attendance_date": a.date.isoformat(),
        "default_status": a.default_status,
        "exceptions": exceptions,
    }
    if a.reason:
        payload["reason"] = a.reason
    out = await ctx.post("/pending-actions", {"type": "MARK_ATTENDANCE", "payload": payload})
    return _prepared(ctx, out)


class PrepareRecordPaymentIn(ToolInput):
    invoice_id: uuid.UUID | None = None
    invoice_number: Annotated[str, Field(pattern=r"^[A-Za-z0-9/_-]{3,40}$")] | None = None
    amount: Annotated[str, Field(pattern=MONEY, description='Rupees as a string, e.g. "5000".')]
    method: Literal["CASH", "UPI", "CARD", "BANK_TRANSFER", "CHEQUE"]
    reference: Annotated[str, Field(max_length=60)] | None = None
    payment_date: date | None = None

    @model_validator(mode="after")
    def _one_invoice(self) -> Self:
        if (self.invoice_id is None) == (self.invoice_number is None):
            raise ValueError("give exactly one of invoice_id or invoice_number")
        return self


async def prepare_record_payment(ctx: ToolContext, a: PrepareRecordPaymentIn) -> dict[str, Any]:
    invoice_id = a.invoice_id
    if invoice_id is None:
        found = await ctx.get("/invoices", invoice_number=(a.invoice_number or "").upper())
        if not found:
            from app.mcp_server.errors import ToolFailure

            raise ToolFailure("NOT_FOUND", "Invoice not found.")
        invoice_id = uuid.UUID(found[0]["id"])
    payload: dict[str, Any] = {
        "invoice_id": str(invoice_id),
        "amount": a.amount,
        "method": a.method,
    }
    if a.reference:
        payload["reference_number"] = a.reference
    if a.payment_date:
        payload["payment_date"] = a.payment_date.isoformat()
    out = await ctx.post("/pending-actions", {"type": "RECORD_PAYMENT", "payload": payload})
    return _prepared(ctx, out)


def _prepared(ctx: ToolContext, out: dict[str, Any]) -> dict[str, Any]:
    return envelope.build(
        "Prepared, NOT executed. Ask the user to review and press Confirm.",
        cap=ctx.cap,
        counts={},
        preview=[],
        extra={
            "action_id": out["id"],
            "action_preview": out["preview"],
            "expires_at": out["expires_at"],
            "requires_user_confirmation": True,
        },
        next_step_hint="Show action_preview to the user. Nothing has changed yet; you cannot confirm it.",
    )


_ = ADMISSION  # re-exported pattern kept for schema tests
