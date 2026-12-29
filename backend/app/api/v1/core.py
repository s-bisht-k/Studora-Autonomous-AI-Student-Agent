"""Phase 4 routes: students, classes, attendance, fees, invoices, payments, dashboard,
find_students, result sets, pending actions. Handlers stay thin: validate -> service -> commit."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Path, Query, Request, Response

from app.api.deps import SessionDep, get_settings_dep, per_user_limit, require
from app.core.config import Settings
from app.core.permissions import Actor, Permission
from app.schemas.api import (
    FindSpec,
    InvoiceCreate,
    MarkAttendance,
    Page,
    PaymentCreate,
    PaymentReverse,
    PendingActionCreate,
    PendingActionOut,
    ResultSetCreate,
    StudentCreate,
)
from app.services import attendance as att_service
from app.services import dashboard as dash_service
from app.services import fees as fee_service
from app.services import find_students as find_service
from app.services import pending_actions as pa_service
from app.services import students as student_service

P = Permission
router = APIRouter(prefix="/api/v1", tags=["core"])
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=300)]
DateQ = Annotated[date | None, Query()]


def _invalidate_dashboard(request: Request) -> None:
    request.app.state.dashboard_cache.clear()


# ------------------------------------------------------------------ students
@router.get("/students", response_model=Page)
async def list_students(
    session: SessionDep,
    q: Annotated[str | None, Query(max_length=100)] = None,
    admission_number: Annotated[str | None, Query(max_length=30)] = None,
    class_name: Annotated[str | None, Query(alias="class", max_length=20)] = None,
    status: Literal["ACTIVE", "TRANSFERRED", "ALUMNI", "INACTIVE"] | None = None,
    sort: Literal["admission_number", "full_name"] = "admission_number",
    order: Literal["asc", "desc"] = "asc",
    limit: Limit = 50,
    cursor: Cursor = None,
    actor: Actor = Depends(require(P.STUDENT_READ, P.STUDENT_READ_BILLING, any_of=True)),
) -> Page:
    items, nxt = await student_service.list_students(
        session,
        actor,
        q=q,
        admission_number=admission_number,
        class_name=class_name,
        status=status,
        sort=sort,
        order=order,
        limit=limit,
        cursor=cursor,
    )
    return Page(items=items, page={"next_cursor": nxt, "limit": limit})


@router.post("/students", status_code=201)
async def create_student(
    body: StudentCreate,
    session: SessionDep,
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.STUDENT_WRITE)),
) -> dict[str, Any]:
    out = await student_service.create_student(session, actor, settings, body)
    await session.commit()
    return out


# NOTE: literal paths are declared before "/students/{student_id}" so they are not shadowed.
@router.get("/students/search/advanced")
async def advanced_search(
    session: SessionDep,
    request: Request,
    class_name: Annotated[str | None, Query(alias="class", max_length=20)] = None,
    status: Literal["ACTIVE", "TRANSFERRED", "ALUMNI", "INACTIVE"] | None = "ACTIVE",
    date_from: DateQ = None,
    date_to: DateQ = None,
    attendance_below: Annotated[str | None, Query(max_length=10)] = None,
    attendance_min: Annotated[str | None, Query(max_length=10)] = None,
    attendance_max: Annotated[str | None, Query(max_length=10)] = None,
    fee_status: Literal["any", "pending", "overdue"] = "any",
    outstanding_min: Annotated[str | None, Query(max_length=20)] = None,
    outstanding_max: Annotated[str | None, Query(max_length=20)] = None,
    limit: Limit = 50,
    cursor: Cursor = None,
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.FIND_STUDENTS_ATTENDANCE, P.FIND_STUDENTS_FEES, any_of=True)),
) -> dict[str, Any]:
    spec = FindSpec.model_validate(
        {
            "class": class_name,
            "status": status,
            "date_from": date_from,
            "date_to": date_to,
            "attendance_below": attendance_below,
            "attendance_min": attendance_min,
            "attendance_max": attendance_max,
            "fee_status": fee_status,
            "outstanding_min": outstanding_min,
            "outstanding_max": outstanding_max,
        }
    )
    if cursor:
        return await find_service.find_students(
            session, actor, settings, spec, limit=limit, after_admission=cursor
        )
    full = await find_service.find_students(
        session, actor, settings, spec, limit=limit, after_admission=None
    )
    out = await find_service.register_result_set(session, actor, spec, full)  # no second query
    full["result_set_id"] = out["result_set_id"]
    await session.commit()
    return full


@router.get("/students/by-admission/{admission_number}")
async def student_by_admission(
    admission_number: Annotated[str, Path(max_length=30)],
    session: SessionDep,
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.STUDENT_READ, P.STUDENT_READ_BILLING, any_of=True)),
) -> dict[str, Any]:
    out = await student_service.get_student(
        session, actor, settings, admission_number=admission_number
    )
    await session.commit()
    return out


@router.get("/students/{student_id}")
async def get_student(
    student_id: uuid.UUID,
    session: SessionDep,
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.STUDENT_READ, P.STUDENT_READ_BILLING, any_of=True)),
) -> dict[str, Any]:
    out = await student_service.get_student(session, actor, settings, student_id=student_id)
    await session.commit()  # persists the sensitive-read audit row
    return out


@router.get("/students/{student_id}/attendance")
async def student_attendance(
    student_id: uuid.UUID,
    session: SessionDep,
    date_from: DateQ = None,
    date_to: DateQ = None,
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.ATTENDANCE_READ)),
) -> dict[str, Any]:
    return await att_service.student_attendance(
        session, actor, settings, student_id, date_from, date_to
    )


@router.get("/students/{student_id}/fees")
async def student_fees(
    student_id: uuid.UUID,
    session: SessionDep,
    actor: Actor = Depends(require(P.INVOICE_READ)),
) -> dict[str, Any]:
    return await fee_service.student_fees(session, actor, student_id)


@router.get("/students/{student_id}/parents")
async def student_parents(
    student_id: uuid.UUID,
    session: SessionDep,
    actor: Actor = Depends(require(P.PARENT_READ)),
) -> list[dict[str, Any]]:
    out = await student_service.student_parents(session, actor, student_id)
    await session.commit()
    return out


# ------------------------------------------------------------------ classes + attendance
@router.get("/classes")
async def list_classes(
    session: SessionDep,
    grade: Annotated[str | None, Query(max_length=10)] = None,
    actor: Actor = Depends(require(P.CLASS_READ, P.CLASS_READ_BASIC, any_of=True)),
) -> list[dict[str, Any]]:
    return await student_service.list_classes(session, actor, grade=grade)


@router.get("/classes/{class_id}")
async def get_class(
    class_id: uuid.UUID,
    session: SessionDep,
    actor: Actor = Depends(require(P.CLASS_READ, P.CLASS_READ_BASIC, any_of=True)),
) -> dict[str, Any]:
    return await student_service.get_class(session, actor, class_id)


@router.get("/classes/{class_id}/attendance")
async def class_attendance(
    class_id: uuid.UUID,
    session: SessionDep,
    date_from: DateQ = None,
    date_to: DateQ = None,
    view: Literal["summary", "daily"] = "summary",
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.ATTENDANCE_READ)),
) -> dict[str, Any]:
    return await att_service.class_attendance(
        session, actor, settings, class_id, date_from, date_to, view
    )


@router.get("/attendance/summary")
async def attendance_summary(
    session: SessionDep,
    date_from: DateQ = None,
    date_to: DateQ = None,
    grade: Annotated[str | None, Query(max_length=10)] = None,
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.ATTENDANCE_READ)),
) -> dict[str, Any]:
    return await att_service.attendance_summary(session, actor, settings, date_from, date_to, grade)


@router.post("/attendance/sessions", status_code=201)
async def mark_attendance(
    body: MarkAttendance,
    session: SessionDep,
    request: Request,
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.ATTENDANCE_WRITE)),
) -> dict[str, Any]:
    out = await att_service.mark_attendance(session, actor, settings, body)
    await session.commit()
    _invalidate_dashboard(request)
    return out


# ------------------------------------------------------------------ fees
@router.get("/fees/pending")
async def pending_fees(
    session: SessionDep,
    class_name: Annotated[str | None, Query(alias="class", max_length=20)] = None,
    min_outstanding: Annotated[str | None, Query(max_length=20)] = None,
    max_outstanding: Annotated[str | None, Query(max_length=20)] = None,
    overdue_only: bool = False,
    due_from: DateQ = None,
    due_to: DateQ = None,
    sort: Literal["due_date", "outstanding", "invoice_number"] = "due_date",
    order: Literal["asc", "desc"] = "asc",
    limit: Limit = 50,
    cursor: Cursor = None,
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.INVOICE_READ)),
) -> dict[str, Any]:
    return await fee_service.pending_fees(
        session,
        actor,
        settings,
        class_name=class_name,
        min_outstanding=min_outstanding,
        max_outstanding=max_outstanding,
        overdue_only=overdue_only,
        due_from=due_from,
        due_to=due_to,
        sort=sort,
        order=order,
        limit=limit,
        cursor=cursor,
    )


@router.get("/fees/collection-summary")
async def collection_summary(
    session: SessionDep,
    date_from: DateQ = None,
    date_to: DateQ = None,
    group_by: Literal["none", "month", "class", "method"] = "none",
    class_name: Annotated[str | None, Query(alias="class", max_length=20)] = None,
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.PAYMENT_READ)),
) -> dict[str, Any]:
    return await fee_service.collection_summary(
        session,
        actor,
        settings,
        date_from=date_from,
        date_to=date_to,
        group_by=group_by,
        class_name=class_name,
    )


@router.post("/invoices", status_code=201)
async def create_invoice(
    body: InvoiceCreate,
    session: SessionDep,
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.INVOICE_WRITE)),
) -> dict[str, Any]:
    out = await fee_service.create_invoice(session, actor, settings, body)
    await session.commit()
    return out


@router.get("/invoices")
async def list_invoices(
    session: SessionDep,
    student_id: uuid.UUID | None = None,
    invoice_number: Annotated[str | None, Query(max_length=40)] = None,
    limit: Limit = 50,
    actor: Actor = Depends(require(P.INVOICE_READ)),
) -> list[dict[str, Any]]:
    return await fee_service.list_invoices(
        session, actor, student_id=student_id, limit=limit, invoice_number=invoice_number
    )


@router.get("/invoices/{invoice_id}")
async def get_invoice(
    invoice_id: uuid.UUID,
    session: SessionDep,
    actor: Actor = Depends(require(P.INVOICE_READ)),
) -> dict[str, Any]:
    return await fee_service.get_invoice(session, actor, invoice_id)


@router.post("/invoices/{invoice_id}/cancel")
async def cancel_invoice(
    invoice_id: uuid.UUID,
    session: SessionDep,
    request: Request,
    actor: Actor = Depends(require(P.INVOICE_WRITE)),
) -> dict[str, Any]:
    out = await fee_service.cancel_invoice(session, actor, invoice_id)
    await session.commit()
    _invalidate_dashboard(request)
    return out


@router.post("/payments", status_code=201)
async def record_payment(
    body: PaymentCreate,
    session: SessionDep,
    request: Request,
    response: Response,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", max_length=100)],
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.PAYMENT_RECORD)),
) -> dict[str, Any]:
    out, replayed = await fee_service.record_payment(
        session, actor, settings, body, idempotency_key
    )
    await session.commit()
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    else:
        _invalidate_dashboard(request)
    return out


@router.get("/payments")
async def list_payments(
    session: SessionDep,
    student_id: uuid.UUID | None = None,
    invoice_id: uuid.UUID | None = None,
    date_from: DateQ = None,
    date_to: DateQ = None,
    limit: Limit = 50,
    cursor: Cursor = None,
    actor: Actor = Depends(require(P.PAYMENT_READ)),
) -> Page:
    items, nxt = await fee_service.list_payments(
        session,
        actor,
        student_id=student_id,
        invoice_id=invoice_id,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        cursor=cursor,
    )
    return Page(items=items, page={"next_cursor": nxt, "limit": limit})


@router.post("/payments/{payment_id}/reverse")
async def reverse_payment(
    payment_id: uuid.UUID,
    body: PaymentReverse,
    session: SessionDep,
    request: Request,
    actor: Actor = Depends(require(P.PAYMENT_REVERSE)),
) -> dict[str, Any]:
    out = await fee_service.reverse_payment(session, actor, payment_id, body.reason)
    await session.commit()
    _invalidate_dashboard(request)
    return out


# ------------------------------------------------------------------ dashboard
@router.get("/dashboard/summary")
async def dashboard_summary(
    session: SessionDep,
    request: Request,
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.DASHBOARD_READ)),
) -> dict[str, Any]:
    return await dash_service.summary(session, actor, settings, request.app.state.dashboard_cache)


# ------------------------------------------------------------------ result sets
@router.post("/result-sets", status_code=201)
async def create_result_set(
    body: ResultSetCreate,
    session: SessionDep,
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.FIND_STUDENTS_ATTENDANCE, P.FIND_STUDENTS_FEES, any_of=True)),
) -> dict[str, Any]:
    out = await find_service.create_result_set(session, actor, settings, body.spec)
    await session.commit()
    return out


@router.get("/result-sets/{result_set_id}/page")
async def result_set_page(
    result_set_id: uuid.UUID,
    session: SessionDep,
    limit: Limit = 50,
    cursor: Cursor = None,
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.FIND_STUDENTS_ATTENDANCE, P.FIND_STUDENTS_FEES, any_of=True)),
) -> dict[str, Any]:
    return await find_service.result_set_page(
        session, actor, settings, result_set_id, limit=limit, cursor=cursor
    )


# ------------------------------------------------------------------ pending actions
@router.post(
    "/pending-actions",
    status_code=201,
    response_model=PendingActionOut,
    dependencies=[Depends(per_user_limit())],
)
async def create_pending_action(
    body: PendingActionCreate,
    session: SessionDep,
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.CHAT_USE)),
) -> dict[str, Any]:
    out = await pa_service.create(
        session,
        actor,
        settings,
        type_=body.type,
        payload=body.payload,
        chat_session_id=body.session_id,
    )
    await session.commit()
    return out


@router.post("/pending-actions/{action_id}/confirm", response_model=PendingActionOut)
async def confirm_pending_action(
    action_id: uuid.UUID,
    session: SessionDep,
    request: Request,
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.OWN_RESOURCES_USE)),
) -> dict[str, Any]:
    out = await pa_service.confirm(session, actor, settings, action_id)
    _invalidate_dashboard(request)
    return out


@router.post("/pending-actions/{action_id}/cancel", response_model=PendingActionOut)
async def cancel_pending_action(
    action_id: uuid.UUID,
    session: SessionDep,
    actor: Actor = Depends(require(P.OWN_RESOURCES_USE)),
) -> dict[str, Any]:
    return await pa_service.cancel(session, actor, action_id)
