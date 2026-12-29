"""Student, class and parent reads/writes with record- and field-level authorization."""

from __future__ import annotations

import re
import uuid
from datetime import date
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.classname import display_name, parse_class_name
from app.core.config import Settings
from app.core.errors import AppError
from app.core.money import money_str
from app.core.pagination import MAX_PAGE_SIZE
from app.core.permissions import (
    Actor,
    ForbiddenError,
    NotFoundError,
    Permission,
    assert_can_access_class,
    assert_can_access_student,
    project_fields,
    scope_classes,
    scope_students,
)
from app.models.school import Enrollment, SchoolClass, Student
from app.repositories import attendance as att_repo
from app.repositories import fees as fee_repo
from app.repositories import school as repo
from app.services import audit
from app.services.common import decode_key, encode_key, parse_uuid, require_year, today

ADMISSION_RE = re.compile(r"^[A-Z0-9][A-Z0-9/-]{1,29}$")


def _need_any(actor: Actor, *perms: Permission) -> None:
    if not any(actor.has(p) for p in perms):
        raise ForbiddenError


def resolve_class_filter(class_name: str | None) -> tuple[str | None, str | None]:
    if not class_name:
        return None, None
    try:
        return parse_class_name(class_name)
    except ValueError:
        raise AppError("INVALID_CLASS", "That is not a recognisable class name.", 422) from None


def _student_dict(row: Any) -> dict[str, Any]:
    d = dict(row._mapping)
    d["id"] = str(d["id"])
    if d.get("class_id") is not None:
        d["class_id"] = str(d["class_id"])
    for k in ("admission_date", "date_of_birth"):
        if isinstance(d.get(k), date):
            d[k] = d[k].isoformat()
    return d


async def list_students(
    session: AsyncSession,
    actor: Actor,
    *,
    q: str | None,
    admission_number: str | None,
    class_name: str | None,
    status: str | None,
    sort: str,
    order: str,
    limit: int,
    cursor: str | None,
) -> tuple[list[dict[str, Any]], str | None]:
    _need_any(actor, Permission.STUDENT_READ, Permission.STUDENT_READ_BILLING)
    limit = max(1, min(limit, MAX_PAGE_SIZE))
    year = await require_year(session)
    grade, section = resolve_class_filter(class_name)
    stmt = repo.student_list_stmt(year.id)
    stmt = scope_students(actor, stmt, Student.id)
    stmt = repo.apply_student_filters(
        stmt, q=q, admission_number=admission_number, grade=grade, section=section, status=status
    )
    after = None
    if cursor:
        v, i = decode_key(cursor, 2)
        after = (v, parse_uuid(i))
    rows = await repo.page_students(
        session, stmt, sort=sort, descending=order == "desc", after=after, limit=limit + 1
    )
    more = len(rows) > limit
    rows = rows[:limit]
    items = [project_fields(actor, "student", _student_dict(r)).data for r in rows]
    nxt = None
    if more:
        last = rows[-1]
        nxt = encode_key(getattr(last, sort), last.id)
    return items, nxt


async def get_student(
    session: AsyncSession,
    actor: Actor,
    settings: Settings,
    *,
    student_id: uuid.UUID | None = None,
    admission_number: str | None = None,
) -> dict[str, Any]:
    _need_any(actor, Permission.STUDENT_READ, Permission.STUDENT_READ_BILLING)
    year = await require_year(session)
    row = await repo.get_student_row(
        session, year.id, student_id=student_id, admission_number=admission_number
    )
    if row is None:
        raise NotFoundError("Student not found.")
    await assert_can_access_student(actor, session, row.id)
    data = _student_dict(row)
    if actor.has(Permission.ATTENDANCE_READ):
        pct = await att_repo.attendance_percentages(
            session,
            academic_year_id=year.id,
            date_from=year.start_date,
            date_to=today(settings),
            policy=await att_repo.get_policy(session),
            student_id=row.id,
        )
        if pct:
            a = pct[0]
            data.update(
                attendance_pct=None if a.pct is None else str(a.pct),
                eligible_days=int(a.eligible_days),
                present_days=a.present,
                absent_days=a.absent,
                late_days=a.late,
                excused_days=a.excused,
            )
    if actor.has(Permission.INVOICE_READ):
        s = await fee_repo.student_summary(session, row.id)
        if s is not None:
            data.update(
                total_invoiced=money_str(s.total_net),
                total_paid=money_str(s.total_paid),
                total_refunded=money_str(s.total_refunded),
                outstanding=money_str(s.total_outstanding),
                overdue_outstanding=money_str(s.overdue_outstanding),
                pending_invoices=int(s.pending_invoices),
            )
    projected = project_fields(actor, "student", data)
    await audit.log_sensitive_read(
        session, actor, resource_type="student", resource_id=row.id, fields=projected.audited_fields
    )
    return projected.data


async def create_student(
    session: AsyncSession, actor: Actor, settings: Settings, body: Any
) -> dict[str, Any]:
    if not actor.has(Permission.STUDENT_WRITE):
        raise ForbiddenError
    adm = body.admission_number.strip().upper()
    if not ADMISSION_RE.match(adm):
        raise AppError("INVALID_ADMISSION_NUMBER", "Admission number format is invalid.", 422)
    if body.date_of_birth and body.date_of_birth >= today(settings):
        raise AppError("INVALID_DATE_OF_BIRTH", "Date of birth must be in the past.", 422)
    year = await require_year(session)
    if body.class_id is not None:
        found = await repo.get_class_row(session, year.id, body.class_id)
        if found is None:
            raise AppError("UNKNOWN_CLASS", "The class does not exist.", 422)
    if await repo.admission_exists(session, adm):
        raise AppError("ADMISSION_NUMBER_TAKEN", "That admission number already exists.", 409)
    student = Student(
        admission_number=adm,
        full_name=body.full_name.strip(),
        date_of_birth=body.date_of_birth,
        gender=body.gender,
        address=body.address,
        admission_date=body.admission_date,
        internal_notes=body.internal_notes,
        status="ACTIVE",
    )
    try:
        async with session.begin_nested():
            session.add(student)
            await session.flush()
            if body.class_id is not None:
                session.add(
                    Enrollment(
                        student_id=student.id,
                        class_id=body.class_id,
                        academic_year_id=year.id,
                        roll_number=await repo.next_roll_number(session, body.class_id),
                        status="ACTIVE",
                    )
                )
                await session.flush()
    except IntegrityError:
        raise AppError(
            "ADMISSION_NUMBER_TAKEN", "That admission number already exists.", 409
        ) from None
    await audit.log(
        session,
        action="STUDENT_CREATED",
        actor=actor,
        resource_type="student",
        resource_id=student.id,
    )
    return await get_student(session, actor, settings, student_id=student.id)


async def student_parents(
    session: AsyncSession, actor: Actor, student_id: uuid.UUID
) -> list[dict[str, Any]]:
    if not actor.has(Permission.PARENT_READ):
        raise ForbiddenError
    await assert_can_access_student(actor, session, student_id)
    if await session.get(Student, student_id) is None:
        raise NotFoundError("Student not found.")
    out: list[dict[str, Any]] = []
    audited: set[str] = set()
    for r in await repo.parents_of(session, student_id):
        proj = project_fields(actor, "parent", {**dict(r._mapping), "id": None})
        out.append({"id": str(r.id), **proj.data})
        audited.update(proj.audited_fields)
    await audit.log_sensitive_read(
        session,
        actor,
        resource_type="parent",
        resource_id=student_id,
        fields=tuple(sorted(audited)),
    )
    return out


# ---------------------------------------------------------------- classes
def _class_dict(row: Any) -> dict[str, Any]:
    d = dict(row._mapping)
    d["id"] = str(d["id"])
    d["display_name"] = display_name(d["grade"], d["section"])
    return d


async def list_classes(
    session: AsyncSession, actor: Actor, *, grade: str | None
) -> list[dict[str, Any]]:
    _need_any(actor, Permission.CLASS_READ, Permission.CLASS_READ_BASIC)
    year = await require_year(session)
    stmt = scope_classes(actor, repo.class_stmt(year.id), SchoolClass.id)
    rows = await repo.list_classes(session, stmt, grade=grade)
    return [project_fields(actor, "class", _class_dict(r)).data for r in rows]


async def get_class(session: AsyncSession, actor: Actor, class_id: uuid.UUID) -> dict[str, Any]:
    _need_any(actor, Permission.CLASS_READ, Permission.CLASS_READ_BASIC)
    assert_can_access_class(actor, class_id)
    year = await require_year(session)
    row = await repo.get_class_row(session, year.id, class_id)
    if row is None:
        raise NotFoundError("Class not found.")
    return project_fields(actor, "class", _class_dict(row)).data
