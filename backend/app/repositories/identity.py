"""SQL for users, staff and refresh tokens. No business rules here."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.identity import RefreshToken, Staff, User
from app.models.school import SchoolClass, TeacherClassAssignment


async def get_user_by_email(
    session: AsyncSession, email: str, *, lock: bool = False
) -> User | None:
    stmt = select(User).where(User.email == email.strip().lower())
    if lock:
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_user(session: AsyncSession, user_id: uuid.UUID, *, lock: bool = False) -> User | None:
    stmt = select(User).where(User.id == user_id)
    if lock:
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_staff_by_user(session: AsyncSession, user_id: uuid.UUID) -> Staff | None:
    return (
        await session.execute(select(Staff).where(Staff.user_id == user_id))
    ).scalar_one_or_none()


async def assigned_class_ids(session: AsyncSession, user_id: uuid.UUID) -> frozenset[uuid.UUID]:
    """Classes a teacher may see: explicit assignments plus classes they are class teacher of."""
    via_assignment = (
        select(TeacherClassAssignment.class_id)
        .join(Staff, Staff.id == TeacherClassAssignment.teacher_staff_id)
        .where(Staff.user_id == user_id)
    )
    via_class_teacher = (
        select(SchoolClass.id)
        .join(Staff, Staff.id == SchoolClass.class_teacher_id)
        .where(Staff.user_id == user_id)
    )
    rows = await session.execute(via_assignment.union(via_class_teacher))
    return frozenset(r[0] for r in rows)


async def add_user(session: AsyncSession, **values: Any) -> User:
    user = User(**values)
    session.add(user)
    await session.flush()
    return user


async def list_users(
    session: AsyncSession, *, limit: int, after: tuple[datetime, uuid.UUID] | None
) -> list[User]:
    """Keyset page ordered by (created_at, id)."""
    stmt = select(User).order_by(User.created_at, User.id).limit(limit)
    if after is not None:
        stmt = stmt.where(tuple_(User.created_at, User.id) > after)
    return list((await session.execute(stmt)).scalars())


async def add_refresh_token(session: AsyncSession, **values: Any) -> RefreshToken:
    token = RefreshToken(**values)
    session.add(token)
    await session.flush()
    return token


async def get_refresh_by_hash(session: AsyncSession, token_hash: str) -> RefreshToken | None:
    stmt = select(RefreshToken).where(RefreshToken.token_hash == token_hash).with_for_update()
    return (await session.execute(stmt)).scalar_one_or_none()


async def revoke_family(session: AsyncSession, family_id: uuid.UUID, now: datetime) -> int:
    result = await session.execute(
        update(RefreshToken)
        .where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    return int(getattr(result, "rowcount", 0) or 0)


async def revoke_user_tokens(session: AsyncSession, user_id: uuid.UUID, now: datetime) -> int:
    result = await session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    return int(getattr(result, "rowcount", 0) or 0)


async def replace_assignments(
    session: AsyncSession, staff_id: uuid.UUID, class_ids: list[uuid.UUID]
) -> None:
    existing = (
        await session.execute(
            select(TeacherClassAssignment).where(
                TeacherClassAssignment.teacher_staff_id == staff_id
            )
        )
    ).scalars()
    have = {a.class_id: a for a in existing}
    for cid, row in have.items():
        if cid not in class_ids:
            await session.delete(row)
    for cid in class_ids:
        if cid not in have:
            session.add(
                TeacherClassAssignment(teacher_staff_id=staff_id, class_id=cid, role="SUBJECT")
            )
    await session.flush()
