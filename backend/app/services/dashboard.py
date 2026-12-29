"""Role-specific dashboard with a short in-process cache keyed by (role, scope)."""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.money import money_str
from app.core.permissions import Actor, Permission
from app.core.timeutil import month_range, school_now
from app.models.school import SchoolClass, Student
from app.repositories import attendance as att_repo
from app.repositories import fees as fee_repo
from app.services.common import actor_scope, require_year, today

TTL_SECONDS = 30


class DashboardCache:
    """Never shares entries across scopes: the key contains role and the class scope."""

    def __init__(self, ttl: int = TTL_SECONDS) -> None:
        self.ttl = ttl
        self._items: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}

    def get(self, key: tuple[str, str]) -> dict[str, Any] | None:
        hit = self._items.get(key)
        if hit is None or hit[0] < time.monotonic():
            self._items.pop(key, None)
            return None
        return hit[1]

    def put(self, key: tuple[str, str], value: dict[str, Any]) -> None:
        self._items[key] = (time.monotonic() + self.ttl, value)

    def clear(self) -> None:
        self._items.clear()


async def summary(
    session: AsyncSession, actor: Actor, settings: Settings, cache: DashboardCache
) -> dict[str, Any]:
    scope = actor_scope(actor)
    key = (actor.role.value, ",".join(map(str, scope)) if scope is not None else "all")
    if (hit := cache.get(key)) is not None:
        return {**hit, "cached": True}
    day = today(settings)
    year = await require_year(session)
    out: dict[str, Any] = {"role": actor.role.value, "date": day.isoformat()}
    if actor.has(Permission.ATTENDANCE_READ):
        classes = (
            await session.scalar(
                select(func.count())
                .select_from(SchoolClass)
                .where(
                    SchoolClass.academic_year_id == year.id,
                    *([SchoolClass.id.in_(scope)] if scope is not None else []),
                )
            )
        ) or 0
        marked = await att_repo.sessions_marked_on(session, day, scope)
        out["attendance_today"] = {
            "classes": classes,
            "registers_marked": marked,
            "registers_missing": max(classes - marked, 0),
        }
    if scope is None and actor.has(Permission.STUDENT_READ):
        out["active_students"] = (
            await session.scalar(
                select(func.count()).select_from(Student).where(Student.status == "ACTIVE")
            )
        ) or 0
    if actor.has(Permission.PAYMENT_READ):
        start, end = month_range(day)
        rows = await fee_repo.collection(
            session,
            date_from=start,
            date_to=end,
            group_by="none",
            tz=settings.SCHOOL_TZ,
            grade=None,
            year_id=year.id,
        )
        net = rows[0]["net"] if rows else 0
        stmt = fee_repo.pending_stmt(
            year.id,
            grade=None,
            section=None,
            min_outstanding=None,
            max_outstanding=None,
            overdue_only=True,
            due_from=None,
            due_to=None,
        )
        count, total = await fee_repo.pending_totals(session, stmt)
        pend_count, pend_total = await fee_repo.pending_totals(
            session,
            fee_repo.pending_stmt(
                year.id,
                grade=None,
                section=None,
                min_outstanding=None,
                max_outstanding=None,
                overdue_only=False,
                due_from=None,
                due_to=None,
            ),
        )
        out["fees"] = {
            "collected_this_month": money_str(net),
            "month": f"{start.isoformat()} to {end.isoformat()}",
            "overdue_invoices": count,
            "overdue_outstanding": money_str(total),
            "pending_invoices": pend_count,
            "pending_outstanding": money_str(pend_total),
        }
    out["as_of"] = school_now(settings.SCHOOL_TZ).isoformat(timespec="seconds")
    cache.put(key, out)
    return {**out, "cached": False}
