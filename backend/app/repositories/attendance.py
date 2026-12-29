"""Attendance queries. SQL lives here only (services never build SQL)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import ARRAY, Boolean, Date, Numeric, Uuid, bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class AttendancePolicy:
    """Business rules from school_settings (D-13)."""

    late_weight: Decimal = Decimal("1.0")
    excused_counts_in_denominator: bool = False


@dataclass(frozen=True)
class StudentAttendance:
    """Attendance counts for one student in a date range.

    ``pct`` is on a 0-100 scale and ``None`` when there are no eligible days (E3: "no data",
    never 0 %). It is unrounded; round only for display.
    """

    student_id: uuid.UUID
    present: int
    late: int
    absent: int
    excused: int
    eligible_days: Decimal
    pct: Decimal | None


async def get_policy(session: AsyncSession) -> AttendancePolicy:
    """Read the attendance policy from the single school_settings row."""
    row = (
        await session.execute(
            text(
                "SELECT late_weight, excused_counts_in_denominator "
                "FROM school_settings WHERE id = 1"
            )
        )
    ).one()
    return AttendancePolicy(Decimal(row.late_weight), bool(row.excused_counts_in_denominator))


# Records are the source of truth for "who was expected that day": a record exists only for
# students enrolled in that class when the register was saved (D-14). So a student who moved
# section mid-year is judged on the days they belonged to each class, and a late joiner is not
# penalised for earlier days. Parameters are bound; nothing is formatted into the SQL.
_PERCENTAGES_SQL = text(
    """
    WITH in_range AS (
        SELECT r.student_id, r.status
        FROM attendance_records r
        JOIN attendance_sessions a ON a.id = r.session_id
        WHERE a.attendance_date BETWEEN :date_from AND :date_to
    ),
    agg AS (
        SELECT student_id,
               COUNT(*) FILTER (WHERE status = 'PRESENT') AS present,
               COUNT(*) FILTER (WHERE status = 'LATE')    AS late,
               COUNT(*) FILTER (WHERE status = 'ABSENT')  AS absent,
               COUNT(*) FILTER (WHERE status = 'EXCUSED') AS excused
        FROM in_range
        GROUP BY student_id
    )
    SELECT e.student_id,
           COALESCE(g.present, 0) AS present,
           COALESCE(g.late, 0)    AS late,
           COALESCE(g.absent, 0)  AS absent,
           COALESCE(g.excused, 0) AS excused,
           COALESCE(g.present, 0) + COALESCE(g.late, 0) + COALESCE(g.absent, 0)
             + CASE WHEN :excused_in_den THEN COALESCE(g.excused, 0) ELSE 0 END AS eligible_days,
           CASE
             WHEN COALESCE(g.present, 0) + COALESCE(g.late, 0) + COALESCE(g.absent, 0)
                  + CASE WHEN :excused_in_den THEN COALESCE(g.excused, 0) ELSE 0 END = 0
             THEN NULL
             ELSE 100 * (COALESCE(g.present, 0) + COALESCE(g.late, 0) * :late_weight)
                  / (COALESCE(g.present, 0) + COALESCE(g.late, 0) + COALESCE(g.absent, 0)
                     + CASE WHEN :excused_in_den THEN COALESCE(g.excused, 0) ELSE 0 END)
           END AS pct
    FROM enrollments e
    LEFT JOIN agg g ON g.student_id = e.student_id
    WHERE e.academic_year_id = :academic_year_id
      AND (CAST(:class_id AS uuid) IS NULL OR e.class_id = :class_id)
      AND (CAST(:student_id AS uuid) IS NULL OR e.student_id = :student_id)
    ORDER BY e.student_id
    """
).bindparams(
    bindparam("date_from", type_=Date()),
    bindparam("date_to", type_=Date()),
    bindparam("late_weight", type_=Numeric(4, 3)),
    bindparam("excused_in_den", type_=Boolean()),
    bindparam("academic_year_id", type_=Uuid()),
    bindparam("class_id", type_=Uuid()),
    bindparam("student_id", type_=Uuid()),
)


async def attendance_percentages(
    session: AsyncSession,
    *,
    academic_year_id: uuid.UUID,
    date_from: date,
    date_to: date,
    policy: AttendancePolicy,
    class_id: uuid.UUID | None = None,
    student_id: uuid.UUID | None = None,
) -> list[StudentAttendance]:
    """Attendance % per enrolled student for a range (formula in docs/REFERENCE E3)."""
    rows = await session.execute(
        _PERCENTAGES_SQL,
        {
            "date_from": date_from,
            "date_to": date_to,
            "late_weight": policy.late_weight,
            "excused_in_den": policy.excused_counts_in_denominator,
            "academic_year_id": academic_year_id,
            "class_id": class_id,
            "student_id": student_id,
        },
    )
    return [
        StudentAttendance(
            student_id=r.student_id,
            present=r.present,
            late=r.late,
            absent=r.absent,
            excused=r.excused,
            eligible_days=Decimal(r.eligible_days),
            pct=None if r.pct is None else Decimal(r.pct),
        )
        for r in rows
    ]


# ---------------------------------------------------------------- registers and summaries
async def get_session_row(
    session: AsyncSession, class_id: uuid.UUID, day: date
) -> tuple[uuid.UUID, uuid.UUID] | None:
    """(session_id, marked_by_user_id) for a class register, or None."""
    row = (
        await session.execute(
            text(
                "SELECT id, marked_by_user_id FROM attendance_sessions "
                "WHERE class_id = :c AND attendance_date = :d FOR UPDATE"
            ).bindparams(bindparam("c", type_=Uuid()), bindparam("d", type_=Date())),
            {"c": class_id, "d": day},
        )
    ).first()
    return (row.id, row.marked_by_user_id) if row else None


async def session_records(
    session: AsyncSession, session_id: uuid.UUID
) -> dict[uuid.UUID, tuple[uuid.UUID, str]]:
    """student_id -> (record_id, status) for one register."""
    rows = await session.execute(
        text(
            "SELECT id, student_id, status FROM attendance_records WHERE session_id = :s"
        ).bindparams(bindparam("s", type_=Uuid())),
        {"s": session_id},
    )
    return {r.student_id: (r.id, r.status) for r in rows}


_STUDENT_DAYS_SQL = text(
    """
    SELECT a.attendance_date AS day, r.status, r.remark
    FROM attendance_records r JOIN attendance_sessions a ON a.id = r.session_id
    WHERE r.student_id = :sid AND a.attendance_date BETWEEN :df AND :dt
    ORDER BY a.attendance_date DESC LIMIT :lim
    """
).bindparams(
    bindparam("sid", type_=Uuid()), bindparam("df", type_=Date()), bindparam("dt", type_=Date())
)


async def student_days(
    session: AsyncSession, student_id: uuid.UUID, date_from: date, date_to: date, limit: int
) -> list[tuple[date, str, str | None]]:
    rows = await session.execute(
        _STUDENT_DAYS_SQL, {"sid": student_id, "df": date_from, "dt": date_to, "lim": limit}
    )
    return [(r.day, r.status, r.remark) for r in rows]


_CLASS_DAILY_SQL = text(
    """
    SELECT a.attendance_date AS day,
           COUNT(*) FILTER (WHERE r.status = 'PRESENT') AS present,
           COUNT(*) FILTER (WHERE r.status = 'LATE')    AS late,
           COUNT(*) FILTER (WHERE r.status = 'ABSENT')  AS absent,
           COUNT(*) FILTER (WHERE r.status = 'EXCUSED') AS excused
    FROM attendance_sessions a JOIN attendance_records r ON r.session_id = a.id
    WHERE a.class_id = :cid AND a.attendance_date BETWEEN :df AND :dt
    GROUP BY a.attendance_date ORDER BY a.attendance_date DESC
    """
).bindparams(
    bindparam("cid", type_=Uuid()), bindparam("df", type_=Date()), bindparam("dt", type_=Date())
)


async def class_daily(
    session: AsyncSession, class_id: uuid.UUID, date_from: date, date_to: date
) -> list[dict[str, Any]]:
    rows = await session.execute(
        _CLASS_DAILY_SQL, {"cid": class_id, "df": date_from, "dt": date_to}
    )
    return [dict(r._mapping) for r in rows]


# Class-wise percentage: counts are summed over every record in the range, then the E3 formula is
# applied to the totals (so it equals the student-level formula applied to all rows of the class).
_CLASS_SUMMARY_SQL = text(
    """
    SELECT c.id AS class_id, c.grade, c.section,
           COUNT(DISTINCT a.id) AS days_marked,
           COUNT(*) FILTER (WHERE r.status = 'PRESENT') AS present,
           COUNT(*) FILTER (WHERE r.status = 'LATE')    AS late,
           COUNT(*) FILTER (WHERE r.status = 'ABSENT')  AS absent,
           COUNT(*) FILTER (WHERE r.status = 'EXCUSED') AS excused
    FROM classes c
    LEFT JOIN attendance_sessions a ON a.class_id = c.id AND a.attendance_date BETWEEN :df AND :dt
    LEFT JOIN attendance_records r ON r.session_id = a.id
    WHERE c.academic_year_id = :yid AND (CAST(:gr AS text) IS NULL OR c.grade = :gr)
    GROUP BY c.id, c.grade, c.section
    ORDER BY length(c.grade), c.grade, c.section
    """
).bindparams(
    bindparam("df", type_=Date()),
    bindparam("dt", type_=Date()),
    bindparam("yid", type_=Uuid()),
)


async def class_summary(
    session: AsyncSession,
    *,
    year_id: uuid.UUID,
    date_from: date,
    date_to: date,
    grade: str | None,
) -> list[dict[str, Any]]:
    rows = await session.execute(
        _CLASS_SUMMARY_SQL, {"df": date_from, "dt": date_to, "yid": year_id, "gr": grade}
    )
    return [dict(r._mapping) for r in rows]


async def sessions_marked_on(
    session: AsyncSession, day: date, class_ids: list[uuid.UUID] | None
) -> int:
    sql = "SELECT COUNT(*) FROM attendance_sessions WHERE attendance_date = :d"
    if class_ids is not None:
        sql += " AND class_id = ANY(:ids)"
        stmt = text(sql).bindparams(
            bindparam("d", type_=Date()), bindparam("ids", type_=ARRAY(Uuid()))
        )
        return int((await session.execute(stmt, {"d": day, "ids": class_ids})).scalar_one())
    stmt = text(sql).bindparams(bindparam("d", type_=Date()))
    return int((await session.execute(stmt, {"d": day})).scalar_one())
