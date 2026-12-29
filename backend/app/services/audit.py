"""Audit trail writer. Metadata is allow-listed so secrets/PII cannot leak in (INV-9)."""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, current_request_id
from app.core.pagination import decode_cursor, encode_cursor
from app.core.permissions import Actor
from app.models.platform import AuditLog

# Only these keys may appear in audit metadata. Add a key here deliberately, never ad hoc.
ALLOWED_METADATA_KEYS = frozenset(
    {
        "reason",
        "fields",
        "count",
        "old_role",
        "new_role",
        "target_user_id",
        "class_ids",
        "family_id",
        "outcome",
        "permission",
        "report_type",
        "filters_hash",
        "old_value",
        "new_value",
        "mfa",
        "student_id",
        "invoice_id",
        "payment_id",
        "amount",
        "attendance_date",
        "class_id",
        "method",
        "result_set_id",
        "action_id",
        "action_type",
    }
)
MAX_VALUE_LENGTH = 200
MAX_LIST_ITEMS = 50
_JWT_LIKE = re.compile(r"^[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}$")
_SCALAR = (str, int, bool, type(None))


class AuditMetadataError(ValueError):
    """Metadata broke the allow-list rules. A programming error, never a user error."""


def _check_scalar(key: str, value: Any) -> Any:
    if not isinstance(value, _SCALAR):
        raise AuditMetadataError(f"audit metadata {key!r} must be a scalar or list of scalars")
    if isinstance(value, str):
        if len(value) > MAX_VALUE_LENGTH:
            raise AuditMetadataError(f"audit metadata {key!r} is too long")
        if "@" in value or _JWT_LIKE.match(value):
            raise AuditMetadataError(f"audit metadata {key!r} looks like an email or token")
    return value


def sanitize_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate and return a safe copy; raises AuditMetadataError on any violation."""
    clean: dict[str, Any] = {}
    for key, value in (metadata or {}).items():
        if key not in ALLOWED_METADATA_KEYS:
            raise AuditMetadataError(f"audit metadata key {key!r} is not allowed")
        if isinstance(value, list | tuple):
            if len(value) > MAX_LIST_ITEMS:
                raise AuditMetadataError(f"audit metadata {key!r} has too many items")
            clean[key] = [_check_scalar(key, v) for v in value]
        else:
            clean[key] = _check_scalar(key, value)
    return clean


async def log(
    session: AsyncSession,
    *,
    action: str,
    actor: Actor | None = None,
    actor_user_id: uuid.UUID | None = None,
    actor_role: str | None = None,
    resource_type: str | None = None,
    resource_id: str | uuid.UUID | None = None,
    metadata: Mapping[str, Any] | None = None,
    ip_hash: str | None = None,
) -> None:
    """Add an audit row to the caller's transaction (committed or rolled back together)."""
    session.add(
        AuditLog(
            actor_user_id=actor.user_id if actor else actor_user_id,
            actor_role=actor.role.value if actor else actor_role,
            action=action,
            resource_type=resource_type,
            resource_id=str(resource_id) if resource_id is not None else None,
            request_id=current_request_id() or None,
            ip_hash=ip_hash,
            metadata_=sanitize_metadata(metadata),
        )
    )


async def log_sensitive_read(
    session: AsyncSession,
    actor: Actor,
    *,
    resource_type: str,
    resource_id: str | uuid.UUID,
    fields: tuple[str, ...],
) -> None:
    """Record that sensitive fields (names only, never values) were returned."""
    if fields:
        await log(
            session,
            action=f"{resource_type.upper()}_SENSITIVE_READ",
            actor=actor,
            resource_type=resource_type,
            resource_id=resource_id,
            metadata={"fields": list(fields)},
        )


async def list_logs(
    session: AsyncSession,
    *,
    limit: int,
    cursor: str | None,
    action: str | None,
    actor_user_id: uuid.UUID | None,
) -> tuple[list[AuditLog], str | None]:
    """One keyset page of the audit log (newest first) and the next-page cursor, or None."""
    stmt = (
        select(AuditLog).order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit + 1)
    )
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if actor_user_id:
        stmt = stmt.where(AuditLog.actor_user_id == actor_user_id)
    if cursor:
        data = decode_cursor(cursor)
        try:
            key = (datetime.fromisoformat(str(data["c"])), uuid.UUID(str(data["i"])))
        except (KeyError, ValueError):
            raise AppError("INVALID_CURSOR", "The page cursor is not valid.", 400) from None
        stmt = stmt.where(tuple_(AuditLog.created_at, AuditLog.id) < key)
    rows = list((await session.execute(stmt)).scalars())
    more = len(rows) > limit
    rows = rows[:limit]
    nxt = (
        encode_cursor({"c": rows[-1].created_at.isoformat(), "i": str(rows[-1].id)})
        if more
        else None
    )
    return rows, nxt
