"""find_students (composite attendance + fees) and result sets (D-07)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.core.money import money_str
from app.core.pagination import MAX_PAGE_SIZE
from app.core.permissions import Actor, ForbiddenError, NotFoundError, Permission, project_fields
from app.models.platform import ResultSet
from app.repositories import attendance as att_repo
from app.repositories import find_students as repo
from app.repositories import school as school_repo
from app.schemas.api import FindSpec
from app.services import audit
from app.services.attendance import default_range, formula, pct_str
from app.services.common import actor_scope, check_range, require_year, today
from app.services.students import resolve_class_filter

RESULT_SET_TTL = timedelta(hours=2)


def _pct(value: str | None, name: str) -> Decimal | None:
    if value is None:
        return None
    try:
        d = Decimal(value)
    except ArithmeticError:
        raise AppError("INVALID_PERCENTAGE", f"{name} is not a number.", 422) from None
    if not Decimal(0) <= d <= Decimal(100):
        raise AppError("INVALID_PERCENTAGE", f"{name} must be between 0 and 100.", 422)
    return d


def _amount(value: str | None, name: str) -> Decimal | None:
    from app.core.money import parse_money

    return None if value is None else parse_money(value, name)


async def find_students(
    session: AsyncSession,
    actor: Actor,
    settings: Settings,
    spec: FindSpec,
    *,
    limit: int,
    after_admission: str | None,
) -> dict[str, Any]:
    att_used = any(
        v is not None for v in (spec.attendance_below, spec.attendance_min, spec.attendance_max)
    )
    fee_used = (
        spec.fee_status != "any"
        or spec.outstanding_min is not None
        or spec.outstanding_max is not None
    )
    if not (
        actor.has(Permission.FIND_STUDENTS_ATTENDANCE) or actor.has(Permission.FIND_STUDENTS_FEES)
    ):
        raise ForbiddenError
    if att_used and not actor.has(Permission.FIND_STUDENTS_ATTENDANCE):
        raise ForbiddenError
    if fee_used and not actor.has(Permission.FIND_STUDENTS_FEES):
        raise ForbiddenError
    if att_used and fee_used and not actor.has(Permission.FIND_STUDENTS_COMBINED):
        raise ForbiddenError
    limit = max(1, min(limit, MAX_PAGE_SIZE))
    year = await require_year(session)
    grade, section = resolve_class_filter(spec.class_name)
    start, end, defaulted = default_range(
        year.start_date, today(settings), spec.date_from, spec.date_to
    )
    school = await school_repo.get_settings(session)
    check_range(start, end, school.report_max_date_range_days)
    policy = await att_repo.get_policy(session)
    below, amin, amax = (
        _pct(spec.attendance_below, "attendance_below"),
        _pct(spec.attendance_min, "attendance_min"),
        _pct(spec.attendance_max, "attendance_max"),
    )
    omin, omax = (
        _amount(spec.outstanding_min, "outstanding_min"),
        _amount(spec.outstanding_max, "outstanding_max"),
    )
    result = await repo.find_students(
        session,
        repo.FindParams(
            year_id=year.id,
            grade=grade,
            section=section,
            status=spec.status,
            scope_class_ids=actor_scope(actor),
            date_from=start,
            date_to=end,
            late_weight=policy.late_weight,
            excused_in_den=policy.excused_counts_in_denominator,
            attendance_below=below,
            attendance_min=amin,
            attendance_max=amax,
            fee_status=spec.fee_status,
            outstanding_min=omin,
            outstanding_max=omax,
            after_admission=after_admission,
            limit=limit + 1,
        ),
    )
    rows = result.rows
    more = len(rows) > limit
    rows = rows[:limit]
    items = []
    for r in rows:
        data = {
            "id": str(r["id"]),
            "admission_number": r["admission_number"],
            "full_name": r["full_name"],
            "class": r["grade"],
            "section": r["section"],
            "status": r["status"],
            "roll_number": r["roll_number"],
            "attendance_pct": None if r["pct"] is None else pct_str(Decimal(r["pct"])),
            "eligible_days": int(r["eligible_days"]),
            "present_days": r["present"],
            "absent_days": r["absent"],
            "late_days": r["late"],
            "excused_days": r["excused"],
            "outstanding": money_str(r["outstanding"]),
            "overdue_outstanding": money_str(r["overdue_outstanding"]),
            "pending_invoices": int(r["pending_invoices"]),
        }
        items.append(project_fields(actor, "student", data).data)
    return {
        "items": items,
        "page": {"next_cursor": rows[-1]["admission_number"] if more else None, "limit": limit},
        "totals": {
            "matched": result.matched,
            "no_attendance_data": result.no_attendance_data if att_used else None,
            "considered": result.considered,
        },
        "range": {"from": start.isoformat(), "to": end.isoformat(), "defaulted": defaulted},
        "definition": formula(policy.late_weight, policy.excused_counts_in_denominator)
        if att_used
        else "No attendance filter applied.",
        "filters": spec.model_dump(by_alias=True, mode="json", exclude_none=True),
    }


async def create_result_set(
    session: AsyncSession, actor: Actor, settings: Settings, spec: FindSpec
) -> dict[str, Any]:
    first = await find_students(session, actor, settings, spec, limit=5, after_admission=None)
    return await register_result_set(session, actor, spec, first)


async def register_result_set(
    session: AsyncSession, actor: Actor, spec: FindSpec, first: dict[str, Any]
) -> dict[str, Any]:
    """Store the validated spec (never data) given an already-executed first page (D-07)."""
    row = ResultSet(
        owner_user_id=actor.user_id,
        query_spec=spec.model_dump(by_alias=True, mode="json"),
        row_count_at_creation=first["totals"]["matched"],
        expires_at=datetime.now(UTC) + RESULT_SET_TTL,
    )
    session.add(row)
    await session.flush()
    await audit.log(
        session,
        action="RESULT_SET_CREATED",
        actor=actor,
        resource_type="result_set",
        resource_id=row.id,
        metadata={"count": row.row_count_at_creation},
    )
    return {
        "result_set_id": str(row.id),
        "row_count": row.row_count_at_creation,
        "expires_at": row.expires_at.isoformat(),
        "preview": first["items"][:5],
        "totals": first["totals"],
        "range": first["range"],
        "definition": first["definition"],
    }


async def result_set_page(
    session: AsyncSession,
    actor: Actor,
    settings: Settings,
    result_set_id: uuid.UUID,
    *,
    limit: int,
    cursor: str | None,
) -> dict[str, Any]:
    row = await session.get(ResultSet, result_set_id)
    if row is None or row.owner_user_id != actor.user_id:  # other users' handles look absent
        raise NotFoundError("Result set not found.")
    if row.expires_at <= datetime.now(UTC):
        raise AppError(
            "RESULT_SET_EXPIRED", "This result set has expired. Run the search again.", 410
        )
    spec = FindSpec.model_validate(row.query_spec)  # re-validated, then re-authorised on use
    out = await find_students(session, actor, settings, spec, limit=limit, after_admission=cursor)
    out["result_set_id"] = str(row.id)
    return out
