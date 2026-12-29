"""Shared helpers for Phase 4 services. Services never commit; the route (or the pending-action
confirm flow) owns the transaction so multi-step writes are all-or-nothing."""

from __future__ import annotations

import base64
import json
import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.core.permissions import Actor
from app.core.timeutil import school_today
from app.models.school import AcademicYear
from app.repositories import school as school_repo


def today(settings: Settings) -> date:
    return school_today(settings.SCHOOL_TZ)


async def require_year(session: AsyncSession) -> AcademicYear:
    year = await school_repo.current_year(session)
    if year is None:
        raise AppError("NO_ACADEMIC_YEAR", "No current academic year is configured.", 409)
    return year


def encode_key(*values: Any) -> str:
    raw = json.dumps([str(v) for v in values], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_key(cursor: str, size: int) -> list[str]:
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        if not isinstance(data, list) or len(data) != size:
            raise ValueError
        return [str(x) for x in data]
    except ValueError:
        raise AppError("INVALID_CURSOR", "The page cursor is not valid.", 400) from None


def parse_uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise AppError("INVALID_CURSOR", "The page cursor is not valid.", 400) from None


def parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise AppError("INVALID_CURSOR", "The page cursor is not valid.", 400) from None


def parse_decimal(value: str) -> Decimal:
    try:
        return Decimal(value)
    except ArithmeticError:
        raise AppError("INVALID_CURSOR", "The page cursor is not valid.", 400) from None


def check_range(date_from: date, date_to: date, settings_max_days: int) -> None:
    if date_from > date_to:
        raise AppError("INVALID_RANGE", "date_from must not be after date_to.", 422)
    if (date_to - date_from).days > settings_max_days:
        raise AppError(
            "RANGE_TOO_LARGE", f"The date range may not exceed {settings_max_days} days.", 422
        )


def actor_scope(actor: Actor) -> list[uuid.UUID] | None:
    """None = unrestricted, otherwise the class ids the actor may see."""
    return sorted(actor.assigned_class_ids) if actor.is_scoped else None
