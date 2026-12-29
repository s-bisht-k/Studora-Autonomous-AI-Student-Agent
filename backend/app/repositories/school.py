"""Reads/writes for students, classes, enrollment and school settings. SQL lives here only."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from sqlalchemy import Select, and_, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.identity import Staff
from app.models.school import (
    AcademicYear,
    Enrollment,
    Parent,
    SchoolClass,
    SchoolHoliday,
    SchoolSettings,
    Student,
    StudentParent,
)


async def current_year(session: AsyncSession) -> AcademicYear | None:
    return (
        await session.execute(select(AcademicYear).where(AcademicYear.is_current.is_(True)))
    ).scalar_one_or_none()


async def get_settings(session: AsyncSession) -> SchoolSettings:
    return (
        await session.execute(select(SchoolSettings).where(SchoolSettings.id == 1))
    ).scalar_one()


async def get_holiday(session: AsyncSession, day: date) -> SchoolHoliday | None:
    return (
        await session.execute(select(SchoolHoliday).where(SchoolHoliday.holiday_date == day))
    ).scalar_one_or_none()


def escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# ---------------------------------------------------------------- students
STUDENT_SORTS = {"admission_number": Student.admission_number, "full_name": Student.full_name}


def student_list_stmt(year_id: uuid.UUID) -> Select[Any]:
    return (
        select(
            Student.id,
            Student.admission_number,
            Student.full_name,
            Student.status,
            Student.admission_date,
            Enrollment.roll_number,
            SchoolClass.grade.label("class"),
            SchoolClass.section,
            SchoolClass.id.label("class_id"),
        )
        .join(
            Enrollment,
            and_(Enrollment.student_id == Student.id, Enrollment.academic_year_id == year_id),
            isouter=True,
        )
        .join(SchoolClass, SchoolClass.id == Enrollment.class_id, isouter=True)
    )


def apply_student_filters(
    stmt: Select[Any],
    *,
    q: str | None,
    admission_number: str | None,
    grade: str | None,
    section: str | None,
    status: str | None,
) -> Select[Any]:
    if q:
        stmt = stmt.where(Student.full_name.ilike(f"%{escape_like(q)}%", escape="\\"))
    if admission_number:
        stmt = stmt.where(Student.admission_number == admission_number.strip().upper())
    if grade:
        stmt = stmt.where(SchoolClass.grade == grade)
    if section:
        stmt = stmt.where(SchoolClass.section == section)
    if status:
        stmt = stmt.where(Student.status == status)
    return stmt


async def page_students(
    session: AsyncSession,
    stmt: Select[Any],
    *,
    sort: str,
    descending: bool,
    after: tuple[Any, uuid.UUID] | None,
    limit: int,
) -> list[Any]:
    col = STUDENT_SORTS[sort]
    if after is not None:
        key = tuple_(col, Student.id)
        stmt = stmt.where(key < after if descending else key > after)
    order = (col.desc(), Student.id.desc()) if descending else (col.asc(), Student.id.asc())
    return list((await session.execute(stmt.order_by(*order).limit(limit))).all())


async def get_student_row(
    session: AsyncSession,
    year_id: uuid.UUID,
    *,
    student_id: uuid.UUID | None = None,
    admission_number: str | None = None,
) -> Any | None:
    stmt = student_list_stmt(year_id).add_columns(
        Student.date_of_birth, Student.gender, Student.address, Student.internal_notes
    )
    if student_id is not None:
        stmt = stmt.where(Student.id == student_id)
    if admission_number is not None:
        stmt = stmt.where(Student.admission_number == admission_number.strip().upper())
    return (await session.execute(stmt)).first()


async def admission_exists(session: AsyncSession, admission_number: str) -> bool:
    return (
        await session.scalar(select(Student.id).where(Student.admission_number == admission_number))
    ) is not None


async def next_roll_number(session: AsyncSession, class_id: uuid.UUID) -> int:
    value = await session.scalar(
        select(func.coalesce(func.max(Enrollment.roll_number), 0)).where(
            Enrollment.class_id == class_id
        )
    )
    return int(value or 0) + 1


async def parents_of(session: AsyncSession, student_id: uuid.UUID) -> list[Any]:
    stmt = (
        select(
            Parent.id,
            Parent.full_name,
            Parent.phone,
            Parent.email,
            Parent.address,
            StudentParent.relationship,
            StudentParent.is_primary_contact,
        )
        .join(StudentParent, StudentParent.parent_id == Parent.id)
        .where(StudentParent.student_id == student_id)
        .order_by(StudentParent.is_primary_contact.desc(), Parent.full_name)
    )
    return list((await session.execute(stmt)).all())


# ---------------------------------------------------------------- classes
def class_stmt(year_id: uuid.UUID) -> Select[Any]:
    strength = (
        select(func.count(Enrollment.id))
        .where(Enrollment.class_id == SchoolClass.id, Enrollment.status == "ACTIVE")
        .correlate(SchoolClass)
        .scalar_subquery()
    )
    return (
        select(
            SchoolClass.id,
            SchoolClass.grade,
            SchoolClass.section,
            SchoolClass.is_active,
            Staff.full_name.label("class_teacher_name"),
            strength.label("strength"),
        )
        .join(Staff, Staff.id == SchoolClass.class_teacher_id, isouter=True)
        .where(SchoolClass.academic_year_id == year_id)
    )


def class_sort_key() -> tuple[Any, ...]:
    return (
        func.length(SchoolClass.grade),
        SchoolClass.grade,
        SchoolClass.section,
    )


async def list_classes(
    session: AsyncSession, stmt: Select[Any], *, grade: str | None = None
) -> list[Any]:
    if grade:
        stmt = stmt.where(SchoolClass.grade == grade)
    return list((await session.execute(stmt.order_by(*class_sort_key()))).all())


async def find_class(
    session: AsyncSession, year_id: uuid.UUID, grade: str, section: str
) -> uuid.UUID | None:
    return await session.scalar(
        select(SchoolClass.id).where(
            SchoolClass.academic_year_id == year_id,
            SchoolClass.grade == grade,
            SchoolClass.section == section,
        )
    )


async def get_class_row(
    session: AsyncSession, year_id: uuid.UUID, class_id: uuid.UUID
) -> Any | None:
    return (await session.execute(class_stmt(year_id).where(SchoolClass.id == class_id))).first()


async def roster(session: AsyncSession, class_id: uuid.UUID, year_id: uuid.UUID) -> list[Any]:
    """Active students currently on the class roll (the denominator for a register)."""
    stmt = (
        select(Student.id, Student.admission_number, Student.full_name, Enrollment.roll_number)
        .join(Enrollment, Enrollment.student_id == Student.id)
        .where(
            Enrollment.class_id == class_id,
            Enrollment.academic_year_id == year_id,
            Enrollment.status == "ACTIVE",
            Student.status == "ACTIVE",
        )
        .order_by(Enrollment.roll_number, Student.id)
    )
    return list((await session.execute(stmt)).all())


def or_all(*clauses: Any) -> Any:
    return or_(*clauses)
