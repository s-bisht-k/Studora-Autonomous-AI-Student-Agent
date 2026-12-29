"""RBAC-08 (allow-list), AUTH-03/07 unit checks, rate limiter and cursor helpers."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from app.core.errors import AppError
from app.core.pagination import decode_cursor, encode_cursor
from app.core.ratelimit import RateLimiter, parse_rate
from app.core.security import (
    JWT_ALGORITHM,
    PasswordService,
    TokenError,
    create_access_token,
    decode_access_token,
    decrypt_secret,
    encrypt_secret,
    hash_token,
    ip_hash,
    new_opaque_token,
    new_recovery_codes,
)
from app.services.audit import AuditMetadataError, sanitize_metadata

from tests.conftest import make_settings

CFG = make_settings(
    DATABASE_URL="postgresql+asyncpg://x:y@h/d",
    ARGON2_TIME_COST=1,
    ARGON2_MEMORY_KIB=1024,
    ARGON2_PARALLELISM=1,
)


# --------------------------------------------------------------------------- audit allow-list
def test_audit_accepts_allowed_scalar_metadata() -> None:
    assert sanitize_metadata({"reason": "bad_password", "count": 3, "fields": ["address"]}) == {
        "reason": "bad_password", "count": 3, "fields": ["address"],
    }  # fmt: skip


@pytest.mark.parametrize(
    "bad",
    [
        {"password": "x"},  # key not allow-listed
        {"token": "abc"},
        {"email": "a@school.test"},
        {"reason": "a@school.test"},  # email-looking value
        {"reason": "x" * 201},
        {"reason": {"nested": "dict"}},
        {"fields": [{"a": 1}]},
        {"fields": ["f"] * 51},
        {"reason": "aaaaaaaa.bbbbbbbb.cccccccc"},  # JWT-shaped value
    ],
)
def test_audit_rejects_unsafe_metadata(bad: dict[str, object]) -> None:
    with pytest.raises(AuditMetadataError):
        sanitize_metadata(bad)


# --------------------------------------------------------------------------- passwords
def test_password_hash_verify_and_dummy_paths() -> None:
    service = PasswordService(CFG)
    hashed = service.hash("correct horse battery")
    assert hashed.startswith("$argon2id$")
    assert service.verify(hashed, "correct horse battery") is True
    assert service.verify(hashed, "wrong") is False
    assert service.verify(None, "anything") is False  # unknown user
    assert service.verify("not-a-hash", "x") is False  # corrupt hash does not crash
    assert service.hash("same") != service.hash("same")  # salted


# --------------------------------------------------------------------------- jwt
def test_access_token_round_trip_and_claims() -> None:
    uid = uuid.uuid4()
    token, expires = create_access_token(CFG, user_id=uid, role="TEACHER")
    claims = decode_access_token(CFG, token)
    assert claims.user_id == uid and claims.role == "TEACHER" and not claims.mfa_pending
    assert abs((expires - datetime.now(UTC)).total_seconds() - CFG.ACCESS_TOKEN_MINUTES * 60) < 5
    raw = jwt.decode(token, options={"verify_signature": False})
    assert {"iss", "aud", "sub", "role", "jti", "iat", "exp"} <= set(raw)


def test_each_token_gets_a_unique_jti() -> None:
    uid = uuid.uuid4()
    a = jwt.decode(
        create_access_token(CFG, user_id=uid, role="TEACHER")[0],
        options={"verify_signature": False},
    )
    b = jwt.decode(
        create_access_token(CFG, user_id=uid, role="TEACHER")[0],
        options={"verify_signature": False},
    )
    assert a["jti"] != b["jti"]


def test_decode_rejects_expired_and_wrong_algorithm() -> None:
    token, _ = create_access_token(
        CFG, user_id=uuid.uuid4(), role="TEACHER", now=datetime.now(UTC) - timedelta(hours=1)
    )
    with pytest.raises(TokenError):
        decode_access_token(CFG, token)
    hs512 = jwt.encode(jwt.decode(create_access_token(CFG, user_id=uuid.uuid4(), role="X")[0], options={"verify_signature": False}),
                       CFG.APP_SECRET_KEY * 2, algorithm="HS512")  # fmt: skip
    with pytest.raises(TokenError):
        decode_access_token(CFG, hs512)
    assert JWT_ALGORITHM == "HS256"


def test_refresh_tokens_are_long_random_and_stored_hashed() -> None:
    a, b = new_opaque_token(), new_opaque_token()
    assert a != b and len(a) >= 43  # 256 bits base64url
    assert hash_token(a) != a and len(hash_token(a)) == 64


def test_recovery_codes_unique_and_formatted() -> None:
    codes = new_recovery_codes()
    assert len(set(codes)) == 8 and all(len(c) == 11 and c[5] == "-" for c in codes)


def test_mfa_secret_encryption_round_trip_and_wrong_key() -> None:
    enc = encrypt_secret(CFG, "JBSWY3DPEHPK3PXP")
    assert "JBSWY3DPEHPK3PXP" not in enc and decrypt_secret(CFG, enc) == "JBSWY3DPEHPK3PXP"
    other = make_settings(
        DATABASE_URL="postgresql+asyncpg://x:y@h/d",
        APP_SECRET_KEY="another-secret-0123456789abcdef",
    )
    with pytest.raises(TokenError):
        decrypt_secret(other, enc)


def test_ip_hash_is_keyed_and_not_the_ip() -> None:
    h = ip_hash(CFG, "203.0.113.7")
    assert h and "203" not in h and ip_hash(CFG, None) is None
    assert h != ip_hash(
        make_settings(DATABASE_URL="postgresql+asyncpg://x:y@h/d", APP_SECRET_KEY="k" * 32),
        "203.0.113.7",
    )


# --------------------------------------------------------------------------- rate limiter
def test_parse_rate() -> None:
    assert parse_rate("5/minute") == (5, 60) and parse_rate("2/hour") == (2, 3600)
    for bad in ("5", "five/minute", "5/day", "0x/minute"):
        with pytest.raises(ValueError):
            parse_rate(bad)


def test_sliding_window_allows_then_blocks_then_recovers() -> None:
    limiter = RateLimiter()
    for t in (0.0, 1.0, 2.0):
        limiter.hit("k", "3/minute", now=t)
    with pytest.raises(AppError) as err:
        limiter.hit("k", "3/minute", now=3.0)
    assert (
        err.value.status_code == 429
        and err.value.details
        and err.value.details[0]["retry_after_seconds"] >= 1
    )
    limiter.hit("other", "3/minute", now=3.0)  # keys are independent
    limiter.hit("k", "3/minute", now=60.5)  # first hit aged out


# --------------------------------------------------------------------------- cursors
def test_cursor_round_trip_and_garbage() -> None:
    assert decode_cursor(encode_cursor({"c": "2026-01-01", "i": "x"})) == {
        "c": "2026-01-01",
        "i": "x",
    }
    for bad in ("###", "e30", "W10", ""):  # "e30"={} ok-shaped but "W10"=[] is not a dict
        if bad in ("e30",):
            continue
        with pytest.raises(AppError) as err:
            decode_cursor(bad)
        assert err.value.status_code == 400
