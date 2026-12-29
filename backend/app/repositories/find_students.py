"""Composite student search: attendance AND fees in ONE statement with CTEs (D-12, PERF-03)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import ARRAY, Boolean, Date, Integer, Numeric, String, Uuid, bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class FindParams:
    year_id: uuid.UUID
    grade: str | None
    section: str | None
    status: str | None
    scope_class_ids: list[uuid.UUID] | None  # None = unrestricted; [] = sees nothing
    date_from: date
    date_to: date
    late_weight: Decimal
    excused_in_den: bool
    attendance_below: Decimal | None
    attendance_min: Decimal | None
    attendance_max: Decimal | None
    fee_status: str  # any | pending | overdue
    outstanding_min: Decimal | None
    outstanding_max: Decimal | None
    after_admission: str | None
    limit: int


@dataclass(frozen=True)
class FindResult:
    rows: list[dict[str, Any]]
    matched: int
    no_attendance_data: int
    considered: int


def _sql(p: FindParams) -> str:
    att_filter = (
        p.attendance_below is not None
        or p.attendance_min is not None
        or p.attendance_max is not None
    )
    fee_where = []
    if p.fee_status == "pending":
        fee_where.append("COALESCE(f.outstanding, 0) > 0")
    elif p.fee_status == "overdue":
        fee_where.append("COALESCE(f.overdue, 0) > 0")
    if p.outstanding_min is not None:
        fee_where.append("COALESCE(f.outstanding, 0) >= :omin")
    if p.outstanding_max is not None:
        fee_where.append("COALESCE(f.outstanding, 0) <= :omax")
    att_where = []
    if att_filter:
        att_where.append("j.pct IS NOT NULL")  # no-data students are reported, never matched
    if p.attendance_below is not None:
        att_where.append("j.pct < :below")
    if p.attendance_min is not None:
        att_where.append("j.pct >= :amin")
    if p.attendance_max is not None:
        att_where.append("j.pct <= :amax")
    return f"""
    WITH base AS (
        SELECT s.id, s.admission_number, s.full_name, s.status, c.grade, c.section, e.roll_number
        FROM students s
        JOIN enrollments e ON e.student_id = s.id AND e.academic_year_id = :yid
        JOIN classes c ON c.id = e.class_id
        WHERE (CAST(:gr AS text) IS NULL OR c.grade = :gr)
          AND (CAST(:sec AS text) IS NULL OR c.section = :sec)
          AND (CAST(:status AS text) IS NULL OR s.status = :status)
          AND (CAST(:scope AS uuid[]) IS NULL OR e.class_id = ANY(CAST(:scope AS uuid[])))
    ), att AS (
        SELECT r.student_id,
               COUNT(*) FILTER (WHERE r.status = 'PRESENT') AS present,
               COUNT(*) FILTER (WHERE r.status = 'LATE')    AS late,
               COUNT(*) FILTER (WHERE r.status = 'ABSENT')  AS absent,
               COUNT(*) FILTER (WHERE r.status = 'EXCUSED') AS excused
        FROM attendance_records r
        JOIN attendance_sessions a ON a.id = r.session_id
        WHERE a.attendance_date BETWEEN :df AND :dt
          AND r.student_id IN (SELECT id FROM base)
        GROUP BY r.student_id
    ), fee AS (
        SELECT b.student_id,
               SUM(b.outstanding) AS outstanding,
               SUM(b.outstanding) FILTER (WHERE b.is_overdue) AS overdue,
               COUNT(*) FILTER (WHERE b.outstanding > 0) AS pending_invoices
        FROM v_invoice_balance b
        WHERE b.status = 'ISSUED' AND b.student_id IN (SELECT id FROM base)
        GROUP BY b.student_id
    ), joined AS (
        SELECT b.*,
               COALESCE(a.present, 0) AS present, COALESCE(a.late, 0) AS late,
               COALESCE(a.absent, 0) AS absent, COALESCE(a.excused, 0) AS excused,
               COALESCE(a.present, 0) + COALESCE(a.late, 0) + COALESCE(a.absent, 0)
                 + CASE WHEN :exc THEN COALESCE(a.excused, 0) ELSE 0 END AS eligible_days,
               CASE WHEN COALESCE(a.present, 0) + COALESCE(a.late, 0) + COALESCE(a.absent, 0)
                         + CASE WHEN :exc THEN COALESCE(a.excused, 0) ELSE 0 END = 0 THEN NULL
                    ELSE 100 * (COALESCE(a.present, 0) + COALESCE(a.late, 0) * :lw)
                         / (COALESCE(a.present, 0) + COALESCE(a.late, 0) + COALESCE(a.absent, 0)
                            + CASE WHEN :exc THEN COALESCE(a.excused, 0) ELSE 0 END)
               END AS pct,
               COALESCE(f.outstanding, 0) AS outstanding,
               COALESCE(f.overdue, 0) AS overdue_outstanding,
               COALESCE(f.pending_invoices, 0) AS pending_invoices
        FROM base b
        LEFT JOIN att a ON a.student_id = b.id
        LEFT JOIN fee f ON f.student_id = b.id
        {"WHERE " + " AND ".join(fee_where) if fee_where else ""}
    ), matched AS (
        SELECT * FROM joined j {"WHERE " + " AND ".join(att_where) if att_where else ""}
    ), totals AS (
        SELECT (SELECT COUNT(*) FROM matched) AS matched,
               (SELECT COUNT(*) FROM joined WHERE pct IS NULL) AS no_data,
               (SELECT COUNT(*) FROM joined) AS considered
    ), page AS (
        SELECT * FROM matched
        WHERE (CAST(:after AS text) IS NULL OR admission_number > :after)
        ORDER BY admission_number LIMIT :lim
    )
    SELECT t.matched, t.no_data, t.considered, p.*
    FROM totals t LEFT JOIN page p ON TRUE
    ORDER BY p.admission_number
    """  # noqa: S608  # nosec B608 - only fixed fragments are interpolated; every value is a bound parameter


async def find_students(session: AsyncSession, p: FindParams) -> FindResult:
    stmt = text(_sql(p)).bindparams(
        bindparam("yid", type_=Uuid()),
        bindparam("gr", type_=String()),
        bindparam("sec", type_=String()),
        bindparam("status", type_=String()),
        bindparam("scope", type_=ARRAY(Uuid())),
        bindparam("df", type_=Date()),
        bindparam("dt", type_=Date()),
        bindparam("exc", type_=Boolean()),
        bindparam("lw", type_=Numeric(4, 3)),
        bindparam("after", type_=String()),
        bindparam("lim", type_=Integer()),
    )
    params: dict[str, Any] = {
        "yid": p.year_id,
        "gr": p.grade,
        "sec": p.section,
        "status": p.status,
        "scope": p.scope_class_ids,
        "df": p.date_from,
        "dt": p.date_to,
        "exc": p.excused_in_den,
        "lw": p.late_weight,
        "after": p.after_admission,
        "lim": p.limit,
    }
    for name, value in (
        ("below", p.attendance_below),
        ("amin", p.attendance_min),
        ("amax", p.attendance_max),
        ("omin", p.outstanding_min),
        ("omax", p.outstanding_max),
    ):
        if value is not None:
            params[name] = value
            stmt = stmt.bindparams(bindparam(name, type_=Numeric(14, 4)))
    rows = [dict(r._mapping) for r in (await session.execute(stmt, params))]
    head = rows[0]
    return FindResult(
        rows=[r for r in rows if r.get("id") is not None],
        matched=int(head["matched"]),
        no_attendance_data=int(head["no_data"]),
        considered=int(head["considered"]),
    )
