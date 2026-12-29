"""Password hashing (Argon2id), JWT access tokens, refresh/recovery token hashing, MFA secrets."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.fernet import Fernet, InvalidToken

from app.core.config import Settings

JWT_ALGORITHM = "HS256"


class TokenError(Exception):
    """The access token is missing, malformed, expired or otherwise invalid."""


def build_hasher(settings: Settings) -> PasswordHasher:
    """Argon2id with parameters from configuration (docs: reviewed library defaults)."""
    return PasswordHasher(
        time_cost=settings.ARGON2_TIME_COST,
        memory_cost=settings.ARGON2_MEMORY_KIB,
        parallelism=settings.ARGON2_PARALLELISM,
    )


class PasswordService:
    """Hash and verify passwords. Never logs or returns the password or the hash."""

    def __init__(self, settings: Settings) -> None:
        self._hasher = build_hasher(settings)
        # A real hash of a throwaway string: verifying against it costs the same as a real
        # verification, so unknown users cannot be told apart by response time.
        self._dummy_hash = self._hasher.hash(secrets.token_urlsafe(24))

    def hash(self, password: str) -> str:
        return self._hasher.hash(password)

    def verify(self, password_hash: str | None, password: str) -> bool:
        """True only when the password matches. ``None`` hash burns equal time and is False."""
        target = password_hash or self._dummy_hash
        try:
            ok = self._hasher.verify(target, password)
        except (VerificationError, InvalidHashError):
            return False
        return ok and password_hash is not None

    def needs_rehash(self, password_hash: str) -> bool:
        return self._hasher.check_needs_rehash(password_hash)


@dataclass(frozen=True)
class AccessClaims:
    user_id: uuid.UUID
    role: str
    jti: str
    expires_at: datetime
    mfa_pending: bool


def create_access_token(
    settings: Settings,
    *,
    user_id: uuid.UUID,
    role: str,
    mfa_pending: bool = False,
    now: datetime | None = None,
) -> tuple[str, datetime]:
    """Sign a short-lived access JWT. Returns (token, expiry)."""
    issued = now or datetime.now(UTC)
    expires = issued + timedelta(minutes=settings.ACCESS_TOKEN_MINUTES)
    payload: dict[str, Any] = {
        "iss": settings.JWT_ISSUER,
        "aud": settings.JWT_AUDIENCE,
        "sub": str(user_id),
        "role": role,
        "jti": uuid.uuid4().hex,
        "iat": issued,
        "exp": expires,
        "mfa_pending": mfa_pending,
    }
    return jwt.encode(payload, settings.APP_SECRET_KEY, algorithm=JWT_ALGORITHM), expires


def decode_access_token(settings: Settings, token: str) -> AccessClaims:
    """Validate signature, expiry, issuer, audience and required claims."""
    try:
        data = jwt.decode(
            token,
            settings.APP_SECRET_KEY,
            algorithms=[JWT_ALGORITHM],  # pins the algorithm: "none"/RS* confusion is rejected
            issuer=settings.JWT_ISSUER,
            audience=settings.JWT_AUDIENCE,
            options={"require": ["exp", "iss", "aud", "sub", "jti", "iat"]},
        )
        return AccessClaims(
            user_id=uuid.UUID(str(data["sub"])),
            role=str(data["role"]),
            jti=str(data["jti"]),
            expires_at=datetime.fromtimestamp(int(data["exp"]), UTC),
            mfa_pending=bool(data.get("mfa_pending", False)),
        )
    except (jwt.PyJWTError, KeyError, ValueError):
        raise TokenError("invalid token") from None


def new_opaque_token() -> str:
    """256-bit URL-safe random token (refresh tokens, recovery codes use their own format)."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """SHA-256 hex of a high-entropy token. Fast hashing is correct for 256-bit random values."""
    return hashlib.sha256(token.encode()).hexdigest()


def new_recovery_codes(count: int = 8) -> list[str]:
    """Human-typable one-time codes like ``a1b2c-d3e4f``."""
    codes = []
    for _ in range(count):
        raw = secrets.token_hex(5)
        codes.append(f"{raw[:5]}-{raw[5:]}")
    return codes


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def _fernet(settings: Settings) -> Fernet:
    key = base64.urlsafe_b64encode(
        hashlib.sha256(b"mfa-secret-v1:" + settings.APP_SECRET_KEY.encode()).digest()
    )
    return Fernet(key)


def encrypt_secret(settings: Settings, plaintext: str) -> str:
    """Encrypt a TOTP secret for storage (key derived from APP_SECRET_KEY)."""
    return _fernet(settings).encrypt(plaintext.encode()).decode()


def decrypt_secret(settings: Settings, token: str) -> str:
    try:
        return _fernet(settings).decrypt(token.encode()).decode()
    except InvalidToken:
        raise TokenError("cannot decrypt secret") from None


def ip_hash(settings: Settings, ip: str | None) -> str | None:
    """Keyed hash of a client IP for audit rows (the raw IP is never stored)."""
    if not ip:
        return None
    digest = hmac.new(settings.APP_SECRET_KEY.encode(), ip.encode(), hashlib.sha256)
    return digest.hexdigest()[:32]
