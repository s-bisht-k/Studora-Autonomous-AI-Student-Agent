"""Authentication: login, refresh rotation, logout, MFA. Owns its own transactions.

Security notes (see docs/DECISIONS.md D-33..D-36):
* every failed login looks identical to the client (same status, code, message);
* refresh tokens are random, stored only as SHA-256, rotate on every use, and reuse of an
  already-rotated token revokes the whole family (theft signal);
* the real reason for a failure goes only to the audit log, never to the response.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

import pyotp
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.core.permissions import Actor, Role, permissions_for_role
from app.core.security import (
    PasswordService,
    TokenError,
    constant_time_equals,
    create_access_token,
    decrypt_secret,
    encrypt_secret,
    hash_token,
    ip_hash,
    new_opaque_token,
    new_recovery_codes,
)
from app.models.identity import RefreshToken, User
from app.repositories import identity as repo
from app.services import audit

GENERIC_LOGIN_ERROR = AppError("INVALID_CREDENTIALS", "Invalid email or password.", 401)


def invalid_credentials() -> AppError:
    """A fresh copy of the one and only login failure (identical for every cause)."""
    return AppError(GENERIC_LOGIN_ERROR.code, GENERIC_LOGIN_ERROR.message, 401)


def invalid_session() -> AppError:
    return AppError(
        "INVALID_SESSION", "Your session is invalid or has expired. Please log in again.", 401
    )


class ActorCache:
    """Tiny TTL cache so the 'is the user still active?' check is not a DB hit on every call.

    Single-process only (ADR D-35). Max TTL is 60 s by contract; deactivation clears the entry.
    """

    def __init__(self, ttl_seconds: int) -> None:
        self._ttl = ttl_seconds
        self._items: dict[uuid.UUID, tuple[float, Actor]] = {}

    def get(self, user_id: uuid.UUID) -> Actor | None:
        item = self._items.get(user_id)
        if item is None or item[0] < time.monotonic():
            self._items.pop(user_id, None)
            return None
        return item[1]

    def put(self, actor: Actor) -> None:
        if self._ttl > 0:
            self._items[actor.user_id] = (time.monotonic() + self._ttl, actor)

    def invalidate(self, user_id: uuid.UUID) -> None:
        self._items.pop(user_id, None)

    def clear(self) -> None:
        self._items.clear()


async def build_actor(session: AsyncSession, user: User, settings: Settings) -> Actor:
    role = Role(user.role)
    classes = (
        await repo.assigned_class_ids(session, user.id) if role is Role.TEACHER else frozenset()
    )
    return Actor(
        user_id=user.id,
        role=role,
        email=user.email,
        permissions=permissions_for_role(
            role, school_admin_can_record_payment=settings.SCHOOL_ADMIN_CAN_RECORD_PAYMENT
        ),
        assigned_class_ids=classes,
    )


@dataclass(frozen=True)
class SessionTokens:
    access_token: str
    expires_in: int
    refresh_token: str | None
    mfa_enrollment_required: bool = False


class AuthService:
    def __init__(self, settings: Settings, passwords: PasswordService) -> None:
        self.settings = settings
        self.passwords = passwords

    # ------------------------------------------------------------------ helpers
    def _now(self) -> datetime:
        return datetime.now(UTC)

    def _mfa_required_for(self, user: User) -> bool:
        return user.role in self.settings.mfa_required_roles

    async def _issue(
        self,
        session: AsyncSession,
        user: User,
        *,
        family_id: uuid.UUID | None,
        user_agent: str | None,
        mfa_pending: bool = False,
    ) -> tuple[SessionTokens, RefreshToken | None]:
        access, expires = create_access_token(
            self.settings, user_id=user.id, role=user.role, mfa_pending=mfa_pending
        )
        expires_in = max(1, int((expires - self._now()).total_seconds()))
        if mfa_pending:
            return SessionTokens(access, expires_in, None, mfa_enrollment_required=True), None
        raw = new_opaque_token()
        row = await repo.add_refresh_token(
            session,
            user_id=user.id,
            family_id=family_id or uuid.uuid4(),
            token_hash=hash_token(raw),
            expires_at=self._now() + timedelta(days=self.settings.REFRESH_TOKEN_DAYS),
            user_agent_hash=hash_token(user_agent) if user_agent else None,
        )
        return SessionTokens(access, expires_in, raw), row

    def _verify_totp(self, user: User, code: str) -> bool:
        if not user.mfa_secret_enc:
            return False
        try:
            secret = decrypt_secret(self.settings, user.mfa_secret_enc)
        except TokenError:
            return False
        return bool(pyotp.TOTP(secret).verify(code.strip(), valid_window=1))

    def _consume_recovery_code(self, user: User, code: str) -> bool:
        hashes = list(user.mfa_recovery_hashes or [])
        digest = hash_token(code.strip().lower())
        for stored in hashes:
            if constant_time_equals(stored, digest):
                hashes.remove(stored)
                user.mfa_recovery_hashes = hashes  # reassign so the JSONB change is tracked
                return True
        return False

    async def _fail(
        self,
        session: AsyncSession,
        user: User | None,
        reason: str,
        email_known: bool,
        ip: str | None,
    ) -> AppError:
        """Record a failed attempt (counter, lockout, audit) and return the generic error."""
        now = self._now()
        if user is not None and email_known:
            user.failed_login_count += 1
            if user.failed_login_count >= self.settings.LOGIN_MAX_FAILURES:
                user.locked_until = now + timedelta(minutes=self.settings.LOGIN_LOCKOUT_MINUTES)
                user.failed_login_count = 0
        await audit.log(
            session,
            action="AUTH_LOGIN_FAILED",
            actor_user_id=user.id if user else None,
            actor_role=user.role if user else None,
            resource_type="user",
            resource_id=user.id if user else None,
            metadata={"reason": reason},
            ip_hash=ip_hash(self.settings, ip),
        )
        await session.commit()
        return invalid_credentials()

    # ------------------------------------------------------------------ public API
    async def login(
        self,
        session: AsyncSession,
        *,
        email: str,
        password: str,
        mfa_code: str | None,
        ip: str | None,
        user_agent: str | None,
    ) -> SessionTokens:
        user = await repo.get_user_by_email(session, email, lock=True)
        # Always run one Argon2 verification so unknown users cost the same time.
        password_ok = self.passwords.verify(user.password_hash if user else None, password)
        now = self._now()
        if user is None:
            return await self._raise_fail(session, None, "unknown_user", ip)
        if not user.is_active:
            return await self._raise_fail(session, user, "inactive", ip, count=False)
        if user.locked_until is not None and user.locked_until > now:
            return await self._raise_fail(session, user, "locked", ip, count=False)
        if not password_ok:
            return await self._raise_fail(session, user, "bad_password", ip)

        if user.mfa_enabled:
            if not mfa_code:
                return await self._raise_fail(session, user, "mfa_missing", ip)
            if not (
                self._verify_totp(user, mfa_code) or self._consume_recovery_code(user, mfa_code)
            ):
                return await self._raise_fail(session, user, "mfa_bad_code", ip)

        user.failed_login_count = 0
        user.locked_until = None
        user.last_login_at = now
        if self.passwords.needs_rehash(user.password_hash):
            user.password_hash = self.passwords.hash(password)

        pending = self._mfa_required_for(user) and not user.mfa_enabled
        tokens, _ = await self._issue(
            session, user, family_id=None, user_agent=user_agent, mfa_pending=pending
        )
        await audit.log(
            session,
            action="AUTH_LOGIN_SUCCESS",
            actor_user_id=user.id,
            actor_role=user.role,
            resource_type="user",
            resource_id=user.id,
            metadata={
                "mfa": "pending_enrollment"
                if pending
                else ("verified" if user.mfa_enabled else "none")
            },
            ip_hash=ip_hash(self.settings, ip),
        )
        await session.commit()
        return tokens

    async def _raise_fail(
        self,
        session: AsyncSession,
        user: User | None,
        reason: str,
        ip: str | None,
        count: bool = True,
    ) -> SessionTokens:
        raise await self._fail(session, user, reason, email_known=count, ip=ip)

    async def refresh(
        self,
        session: AsyncSession,
        *,
        raw_token: str | None,
        user_agent: str | None,
        ip: str | None,
    ) -> SessionTokens:
        if not raw_token:
            raise invalid_session()
        now = self._now()
        row = await repo.get_refresh_by_hash(session, hash_token(raw_token))
        if row is None:
            raise invalid_session()
        if row.revoked_at is not None or row.replaced_by is not None:
            # An already-used token came back: someone has a copy. Kill the whole family.
            await repo.revoke_family(session, row.family_id, now)
            await audit.log(
                session,
                action="AUTH_REFRESH_REUSE_DETECTED",
                actor_user_id=row.user_id,
                resource_type="user",
                resource_id=row.user_id,
                metadata={"family_id": str(row.family_id)},
                ip_hash=ip_hash(self.settings, ip),
            )
            await session.commit()
            raise invalid_session()
        user = await repo.get_user(session, row.user_id)
        if row.expires_at <= now or user is None or not user.is_active:
            await repo.revoke_family(session, row.family_id, now)
            await session.commit()
            raise invalid_session()
        tokens, new_row = await self._issue(
            session, user, family_id=row.family_id, user_agent=user_agent
        )
        if new_row is None:  # cannot happen when mfa_pending is False; fail closed
            raise invalid_session()
        row.revoked_at = now
        row.replaced_by = new_row.id
        await audit.log(
            session,
            action="AUTH_REFRESH",
            actor_user_id=user.id,
            actor_role=user.role,
            resource_type="user",
            resource_id=user.id,
            ip_hash=ip_hash(self.settings, ip),
        )
        await session.commit()
        return tokens

    async def logout(
        self, session: AsyncSession, actor: Actor, *, raw_token: str | None, ip: str | None
    ) -> None:
        now = self._now()
        if raw_token:
            row = await repo.get_refresh_by_hash(session, hash_token(raw_token))
            if row is not None and row.user_id == actor.user_id:
                await repo.revoke_family(session, row.family_id, now)
        await audit.log(
            session,
            action="AUTH_LOGOUT",
            actor=actor,
            resource_type="user",
            resource_id=actor.user_id,
            ip_hash=ip_hash(self.settings, ip),
        )
        await session.commit()

    # ------------------------------------------------------------------ MFA
    async def profile(self, session: AsyncSession, actor: Actor) -> tuple[str, bool]:
        """Display name and whether MFA is enabled for the signed-in user (for ``GET /auth/me``)."""
        staff = await repo.get_staff_by_user(session, actor.user_id)
        user = await repo.get_user(session, actor.user_id)
        return (staff.full_name if staff else actor.email), bool(user and user.mfa_enabled)

    async def mfa_enroll(self, session: AsyncSession, actor: Actor) -> tuple[str, str]:
        user = await repo.get_user(session, actor.user_id, lock=True)
        if user is None:
            raise invalid_session()
        if user.mfa_enabled:
            raise AppError("MFA_ALREADY_ENABLED", "MFA is already enabled for this account.", 409)
        secret = pyotp.random_base32()
        user.mfa_secret_enc = encrypt_secret(self.settings, secret)
        uri = pyotp.TOTP(secret).provisioning_uri(
            name=user.email, issuer_name=self.settings.MFA_ISSUER
        )
        await audit.log(
            session,
            action="AUTH_MFA_ENROLL_STARTED",
            actor=actor,
            resource_type="user",
            resource_id=user.id,
        )
        await session.commit()
        return secret, uri

    async def mfa_verify(
        self, session: AsyncSession, actor: Actor, *, code: str, user_agent: str | None
    ) -> tuple[list[str], SessionTokens | None]:
        """Finish enrollment. Returns one-time recovery codes (+ full session if it was pending)."""
        user = await repo.get_user(session, actor.user_id, lock=True)
        if user is None:
            raise invalid_session()
        if user.mfa_enabled:
            raise AppError("MFA_ALREADY_ENABLED", "MFA is already enabled for this account.", 409)
        if not user.mfa_secret_enc:
            raise AppError("MFA_NOT_STARTED", "Start MFA enrollment first.", 409)
        if not self._verify_totp(user, code):
            await audit.log(
                session,
                action="AUTH_MFA_VERIFY_FAILED",
                actor=actor,
                resource_type="user",
                resource_id=user.id,
            )
            await session.commit()
            raise AppError("MFA_CODE_INVALID", "That code is not valid.", 400)
        codes = new_recovery_codes()
        user.mfa_enabled = True
        user.mfa_recovery_hashes = [hash_token(c) for c in codes]
        tokens: SessionTokens | None = None
        if actor.mfa_pending:
            tokens, _ = await self._issue(session, user, family_id=None, user_agent=user_agent)
        await audit.log(
            session,
            action="AUTH_MFA_ENABLED",
            actor=actor,
            resource_type="user",
            resource_id=user.id,
            metadata={"count": len(codes)},
        )
        await session.commit()
        return codes, tokens


def actor_with(actor: Actor, *, mfa_pending: bool) -> Actor:
    return replace(actor, mfa_pending=mfa_pending)
