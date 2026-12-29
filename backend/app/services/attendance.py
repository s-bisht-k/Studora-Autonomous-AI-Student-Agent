"""Attendance: bulk register marking (E3), retrieval and percentages."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.core.permissions import (
    Actor,
    ForbiddenError,
    NotFoundError,
    Permission,
    assert_can_access_class,
    assert_can_access_student,
    ensure,
)
from app.models.attendance import AttendanceEdit, AttendanceRecord, AttendanceSession
from app.models.school import Student
from app.repositories import attendance as repo
from app.repositories import school as school_repo
from app.services import audit
from app.services.common import check_range, require_year, today


def pct_str(value: Decimal | None) -> str | None:
    """2-decimal display string; comparisons always use the unrounded database value."""
    return None if value is None else str(value.quantize(Decimal("0.01")))


def formula(late_weight: Decimal, excused_in_den: bool) -> str:
    extra = " + EXCUSED" if excused_in_den else ""
    base = f"(PRESENT + LATE x {late_weight}) / (PRESENT + LATE + ABSENT{extra})"
    return base + "; days with no eligible records give 'no data', not 0%"


def default_range(
    year_start: date, day: date, d_from: date | None, d_to: date | None
) -> tuple[date, date, bool]:
    """Academic-year-to-date unless the caller gave a range. Third item: True when defaulted."""
    if d_from is None and d_to is None:
        return year_start, day, True
    return d_from or year_start, d_to or day, False


async def mark_attendance(
    session: AsyncSession, actor: Actor, settings: Settings, body: Any, *, dry_run: bool = False
) -> dict[str, Any]:
    """Save a whole class register (one session per class and date). Runs in the caller's
    transaction; ``dry_run`` validates everything and returns the summary without writing."""
    ensure(actor, Permission.ATTENDANCE_WRITE)
    assert_can_access_class(actor, body.class_id)
    year = await require_year(session)
    cls = await school_repo.get_class_row(session, year.id, body.class_id)
    if cls is None:
        raise NotFoundError("Class not found.")
    now_day = today(settings)
    day: date = body.attendance_date
    if day > now_day:
        raise AppError("FUTURE_DATE", "Attendance cannot be marked for a future date.", 422)

    holiday = await school_repo.get_holiday(session, day)
    non_working = (day.weekday() == 6 and not (holiday and holiday.is_working_override)) or (
        holiday is not None and not holiday.is_working_override
    )
    override_used = False
    if non_working:
        if not body.override_non_working_day:
            raise AppError("NON_WORKING_DAY", "That date is a Sunday or a school holiday.", 422)
        if not actor.has(Permission.ATTENDANCE_EDIT_BEYOND_WINDOW):
            raise ForbiddenError
        if not body.reason:
            raise AppError("REASON_REQUIRED", "A reason is required for this override.", 422)
        override_used = True

    school = await school_repo.get_settings(session)
    outside_window = (now_day - day).days > school.teacher_attendance_edit_days
    if outside_window:
        if not actor.has(Permission.ATTENDANCE_EDIT_BEYOND_WINDOW):
            raise AppError(
                "ATTENDANCE_WINDOW_CLOSED",
                f"Only an administrator can change attendance older than "
                f"{school.teacher_attendance_edit_days} days.",
                403,
            )
        if not body.reason:
            raise AppError("REASON_REQUIRED", "A reason is required for this change.", 422)

    roster = await school_repo.roster(session, body.class_id, year.id)
    if not roster:
        raise AppError("EMPTY_CLASS", "This class has no active students.", 422)
    roster_ids = {r.id for r in roster}
    wanted: dict[uuid.UUID, tuple[str, str | None]] = {}
    for ex in body.exceptions:
        if ex.student_id in wanted:
            raise AppError("DUPLICATE_STUDENT", "A student is listed more than once.", 422)
        wanted[ex.student_id] = (ex.status, ex.remark)
    outside = [s for s in wanted if s not in roster_ids]
    if outside:
        raise AppError(
            "NOT_IN_CLASS",
            "Some students are not on this class's roll.",
            422,
            [{"issue": "not_in_class", "count": len(outside)}],
        )

    desired = {sid: wanted.get(sid, (body.default_status, None)) for sid in roster_ids}
    counts = {"PRESENT": 0, "ABSENT": 0, "LATE": 0, "EXCUSED": 0}
    for status, _ in desired.values():
        counts[status] += 1
    summary: dict[str, Any] = {
        "class_id": str(body.class_id),
        "attendance_date": day.isoformat(),
        "roster_size": len(roster),
        "counts": counts,
    }

    existing = await repo.get_session_row(session, body.class_id, day)
    old_records = await repo.session_records(session, existing[0]) if existing else {}
    changes = [
        (sid, old_records[sid][0], old_records[sid][1], st)
        for sid, (st, _) in desired.items()
        if sid in old_records and old_records[sid][1] != st
    ]
    summary.update(created=existing is None, changed=len(changes))
    if dry_run:
        return summary

    try:
        async with session.begin_nested():
            if existing is None:
                sess = AttendanceSession(
                    class_id=body.class_id, attendance_date=day, marked_by_user_id=actor.user_id
                )
                session.add(sess)
                await session.flush()
                session_id = sess.id
            else:
                session_id = existing[0]
            for sid, (st, remark) in desired.items():
                if sid not in old_records:
                    session.add(
                        AttendanceRecord(
                            session_id=session_id, student_id=sid, status=st, remark=remark
                        )
                    )
            for sid, record_id, old, new in changes:
                rec = await session.get(AttendanceRecord, record_id)
                if rec is None:  # pragma: no cover - locked in this transaction
                    continue
                rec.status = new
                rec.remark = desired[sid][1]
                session.add(
                    AttendanceEdit(
                        record_id=record_id,
                        old_status=old,
                        new_status=new,
                        edited_by=actor.user_id,
                        reason=body.reason,
                    )
                )
                await audit.log(
                    session,
                    action="ATTENDANCE_EDITED",
                    actor=actor,
                    resource_type="attendance",
                    resource_id=record_id,
                    metadata={
                        "old_value": old,
                        "new_value": new,
                        "student_id": str(sid),
                        "class_id": str(body.class_id),
                        "reason": body.reason,
                    },
                )
            await session.flush()
    except IntegrityError:
        raise AppError(
            "ATTENDANCE_CONFLICT", "That register was saved by someone else just now.", 409
        ) from None

    await audit.log(
        session,
        action="ATTENDANCE_MARKED" if existing is None else "ATTENDANCE_RESAVED",
        actor=actor,
        resource_type="attendance_session",
        resource_id=session_id,
        metadata={
            "class_id": str(body.class_id),
            "attendance_date": day.isoformat(),
            "count": len(desired),
        },
    )
    if override_used:
        await audit.log(
            session,
            action="ATTENDANCE_NON_WORKING_OVERRIDE",
            actor=actor,
            resource_type="attendance_session",
            resource_id=session_id,
            metadata={"reason": body.reason, "attendance_date": day.isoformat()},
        )
    summary["session_id"] = str(session_id)
    return summary


# ------------------------------------------------------------------ reads
async def student_attendance(
    session: AsyncSession,
    actor: Actor,
    settings: Settings,
    student_id: uuid.UUID,
    d_from: date | None,
    d_to: date | None,
) -> dict[str, Any]:
    ensure(actor, Permission.ATTENDANCE_READ)
    await assert_can_access_student(actor, session, student_id)
    if await session.get(Student, student_id) is None:
        raise NotFoundError("Student not found.")
    year = await require_year(session)
    start, end, defaulted = default_range(year.start_date, today(settings), d_from, d_to)
    school = await school_repo.get_settings(session)
    check_range(start, end, school.report_max_date_range_days)
    policy = await repo.get_policy(session)
    rows = await repo.attendance_percentages(
        session,
        academic_year_id=year.id,
        date_from=start,
        date_to=end,
        policy=policy,
        student_id=student_id,
    )
    a = rows[0] if rows else None
    days = await repo.student_days(session, student_id, start, end, 400)
    return {
        "student_id": str(student_id),
        "range": {"from": start.isoformat(), "to": end.isoformat(), "defaulted": defaulted},
        "definition": formula(policy.late_weight, policy.excused_counts_in_denominator),
        "attendance_pct": None if a is None else pct_str(a.pct),
        "no_data": a is None or a.pct is None,
        "counts": None
        if a is None
        else {
            "present": a.present,
            "late": a.late,
            "absent": a.absent,
            "excused": a.excused,
            "eligible_days": int(a.eligible_days),
        },
        "days": [{"date": d.isoformat(), "status": s, "remark": r} for d, s, r in days],
    }


async def class_attendance(
    session: AsyncSession,
    actor: Actor,
    settings: Settings,
    class_id: uuid.UUID,
    d_from: date | None,
    d_to: date | None,
    view: str,
) -> dict[str, Any]:
    ensure(actor, Permission.ATTENDANCE_READ)
    assert_can_access_class(actor, class_id)
    year = await require_year(session)
    if await school_repo.get_class_row(session, year.id, class_id) is None:
        raise NotFoundError("Class not found.")
    start, end, defaulted = default_range(year.start_date, today(settings), d_from, d_to)
    school = await school_repo.get_settings(session)
    check_range(start, end, school.report_max_date_range_days)
    policy = await repo.get_policy(session)
    out: dict[str, Any] = {
        "class_id": str(class_id),
        "range": {"from": start.isoformat(), "to": end.isoformat(), "defaulted": defaulted},
        "definition": formula(policy.late_weight, policy.excused_counts_in_denominator),
    }
    if view == "daily":
        out["days"] = [
            {**{k: v for k, v in r.items() if k != "day"}, "date": r["day"].isoformat()}
            for r in await repo.class_daily(session, class_id, start, end)
        ]
    else:
        rows = await repo.attendance_percentages(
            session,
            academic_year_id=year.id,
            date_from=start,
            date_to=end,
            policy=policy,
            class_id=class_id,
        )
        out["students"] = [
            {
                "student_id": str(r.student_id),
                "attendance_pct": pct_str(r.pct),
                "present": r.present,
                "late": r.late,
                "absent": r.absent,
                "excused": r.excused,
                "eligible_days": int(r.eligible_days),
            }
            for r in rows
        ]
        out["no_data_students"] = sum(1 for r in rows if r.pct is None)
    return out


async def attendance_summary(
    session: AsyncSession,
    actor: Actor,
    settings: Settings,
    d_from: date | None,
    d_to: date | None,
    grade: str | None,
) -> dict[str, Any]:
    ensure(actor, Permission.ATTENDANCE_READ)
    year = await require_year(session)
    start, end, defaulted = default_range(year.start_date, today(settings), d_from, d_to)
    school = await school_repo.get_settings(session)
    check_range(start, end, school.report_max_date_range_days)
    policy = await repo.get_policy(session)
    rows = await repo.class_summary(
        session, year_id=year.id, date_from=start, date_to=end, grade=grade
    )
    items = []
    for r in rows:
        if actor.is_scoped and r["class_id"] not in actor.assigned_class_ids:
            continue
        present, late, absent, excused = (
            int(r[k]) for k in ("present", "late", "absent", "excused")
        )
        eligible = (
            present + late + absent + (excused if policy.excused_counts_in_denominator else 0)
        )
        pct = (
            None
            if eligible == 0
            else Decimal(100)
            * (Decimal(present) + Decimal(late) * policy.late_weight)
            / Decimal(eligible)
        )
        items.append(
            {
                "class_id": str(r["class_id"]),
                "class": f"{r['grade']}{r['section']}",
                "days_marked": int(r["days_marked"]),
                "present": present,
                "late": late,
                "absent": absent,
                "excused": excused,
                "attendance_pct": pct_str(pct),
            }
        )
    return {
        "range": {"from": start.isoformat(), "to": end.isoformat(), "defaulted": defaulted},
        "definition": formula(policy.late_weight, policy.excused_counts_in_denominator),
        "items": items,
    }
