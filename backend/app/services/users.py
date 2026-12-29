"""User administration (SUPER_ADMIN only). Every change is audited."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.core.pagination import MAX_PAGE_SIZE, decode_cursor, encode_cursor
from app.core.permissions import Actor, NotFoundError, Permission, Role, ensure
from app.core.security import PasswordService
from app.models.identity import Staff, User
from app.models.school import SchoolClass
from app.repositories import identity as repo
from app.services import audit
from app.services.auth import ActorCache


class UserService:
    def __init__(self, settings: Settings, passwords: PasswordService, cache: ActorCache) -> None:
        self.settings = settings
        self.passwords = passwords
        self.cache = cache

    def _check_password(self, password: str, email: str) -> None:
        if len(password) < self.settings.PASSWORD_MIN_LENGTH:
            raise AppError(
                "WEAK_PASSWORD",
                f"Password must be at least {self.settings.PASSWORD_MIN_LENGTH} characters.",
                422,
            )
        if password.lower() == email.lower() or password.lower() == email.split("@")[0].lower():
            raise AppError("WEAK_PASSWORD", "Password must not be based on the email address.", 422)

    async def create(
        self,
        session: AsyncSession,
        actor: Actor,
        *,
        email: str,
        password: str,
        role: Role,
        full_name: str,
    ) -> User:
        ensure(actor, Permission.USER_MANAGE)
        self._check_password(password, email)
        try:
            user = await repo.add_user(
                session, email=email, password_hash=self.passwords.hash(password), role=role.value
            )
            session.add(
                Staff(
                    user_id=user.id,
                    staff_code=f"STF-{uuid.uuid4().hex[:8].upper()}",
                    full_name=full_name,
                )
            )
            await audit.log(
                session,
                action="USER_CREATED",
                actor=actor,
                resource_type="user",
                resource_id=user.id,
                metadata={"new_role": role.value},
            )
            await session.commit()
        except IntegrityError:
            await session.rollback()
            raise AppError("EMAIL_TAKEN", "A user with this email already exists.", 409) from None
        return user

    async def list_users(
        self, session: AsyncSession, actor: Actor, *, limit: int, cursor: str | None
    ) -> tuple[list[User], str | None]:
        ensure(actor, Permission.USER_MANAGE)
        limit = max(1, min(limit, MAX_PAGE_SIZE))
        after = None
        if cursor:
            data = decode_cursor(cursor)
            try:
                after = (datetime.fromisoformat(str(data["c"])), uuid.UUID(str(data["i"])))
            except (KeyError, ValueError):
                raise AppError("INVALID_CURSOR", "The page cursor is not valid.", 400) from None
        rows = await repo.list_users(session, limit=limit + 1, after=after)
        more = len(rows) > limit
        rows = rows[:limit]
        nxt = (
            encode_cursor({"c": rows[-1].created_at.isoformat(), "i": str(rows[-1].id)})
            if more
            else None
        )
        return rows, nxt

    async def patch(
        self,
        session: AsyncSession,
        actor: Actor,
        user_id: uuid.UUID,
        *,
        role: Role | None,
        is_active: bool | None,
        password: str | None,
        full_name: str | None,
    ) -> User:
        ensure(actor, Permission.USER_MANAGE)
        user = await repo.get_user(session, user_id, lock=True)
        if user is None:
            raise NotFoundError("User not found.")
        if user.id == actor.user_id and (
            (role is not None and role.value != user.role) or is_active is False
        ):
            raise AppError(
                "CANNOT_MODIFY_SELF", "You cannot change your own role or deactivate yourself.", 409
            )
        now = datetime.now(UTC)
        if role is not None and role.value != user.role:
            await audit.log(
                session,
                action="USER_ROLE_CHANGED",
                actor=actor,
                resource_type="user",
                resource_id=user.id,
                metadata={"old_role": user.role, "new_role": role.value},
            )
            user.role = role.value
            await repo.revoke_user_tokens(session, user.id, now)  # force re-login with new role
        if is_active is not None and is_active != user.is_active:
            user.is_active = is_active
            await audit.log(
                session,
                action="USER_ACTIVATED" if is_active else "USER_DEACTIVATED",
                actor=actor,
                resource_type="user",
                resource_id=user.id,
            )
            if not is_active:
                await repo.revoke_user_tokens(session, user.id, now)
        if password is not None:
            self._check_password(password, user.email)
            user.password_hash = self.passwords.hash(password)
            await repo.revoke_user_tokens(session, user.id, now)
            await audit.log(
                session,
                action="USER_PASSWORD_RESET",
                actor=actor,
                resource_type="user",
                resource_id=user.id,
            )
        if full_name is not None:
            staff = await repo.get_staff_by_user(session, user.id)
            if staff is None:
                raise AppError("NO_STAFF_RECORD", "This user has no staff record.", 422)
            if staff.full_name != full_name:
                staff.full_name = full_name
                await audit.log(
                    session,
                    action="USER_NAME_CHANGED",
                    actor=actor,
                    resource_type="user",
                    resource_id=user.id,
                )
        await session.commit()
        self.cache.invalidate(user.id)
        return user

    async def assign_classes(
        self, session: AsyncSession, actor: Actor, user_id: uuid.UUID, class_ids: list[uuid.UUID]
    ) -> list[uuid.UUID]:
        ensure(actor, Permission.USER_MANAGE)
        user = await repo.get_user(session, user_id)
        if user is None:
            raise NotFoundError("User not found.")
        if user.role != Role.TEACHER.value:
            raise AppError("NOT_A_TEACHER", "Only TEACHER users can be assigned classes.", 422)
        staff = await repo.get_staff_by_user(session, user.id)
        if staff is None:
            raise AppError("NO_STAFF_RECORD", "This user has no staff record.", 422)
        unique = list(dict.fromkeys(class_ids))
        found = set(
            (
                await session.execute(select(SchoolClass.id).where(SchoolClass.id.in_(unique)))
            ).scalars()
        )
        if found != set(unique):
            raise AppError("UNKNOWN_CLASS", "One or more classes do not exist.", 422)
        await repo.replace_assignments(session, staff.id, unique)
        await audit.log(
            session,
            action="USER_CLASSES_ASSIGNED",
            actor=actor,
            resource_type="user",
            resource_id=user.id,
            metadata={"class_ids": [str(c) for c in unique]},
        )
        await session.commit()
        self.cache.invalidate(user.id)
        return unique
