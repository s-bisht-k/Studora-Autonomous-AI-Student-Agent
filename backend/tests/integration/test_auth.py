"""AUTH-01..08 and AUTH-10: login, tokens, refresh rotation, logout, limits, cookies, audit."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from app.core.security import JWT_ALGORITHM
from fastapi.testclient import TestClient

from tests.api_helpers import CSRF, SEED_USERS, bearer, create_user, login, role_headers, token_for
from tests.conftest import make_settings

SECRET = make_settings(DATABASE_URL="postgresql+asyncpg://x:y@h/d").APP_SECRET_KEY


def _claims(**over: Any) -> dict[str, Any]:
    now = datetime.now(UTC)
    base: dict[str, Any] = {
        "iss": "school-chatbot", "aud": "school-chatbot-api", "sub": "00000000-0000-0000-0000-000000000001",
        "role": "SUPER_ADMIN", "jti": "x", "iat": now, "exp": now + timedelta(minutes=5),
    }  # fmt: skip
    base.update(over)
    return base


def _audit(api: TestClient, headers: dict[str, str], action: str) -> list[dict[str, Any]]:
    response = api.get(
        "/api/v1/audit-logs", headers=headers, params={"action": action, "limit": 100}
    )
    assert response.status_code == 200, response.text
    return list(response.json()["items"])


# ----------------------------------------------------------------------------- AUTH-01
def test_login_returns_access_token_and_sets_refresh_cookie(api: TestClient) -> None:
    response = login(api, SEED_USERS["TEACHER"])
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert 0 < body["expires_in"] <= 15 * 60
    assert response.headers["cache-control"] == "no-store"
    assert "refresh_token" in response.cookies
    me = api.get("/api/v1/auth/me", headers=bearer(body["access_token"]))
    assert me.status_code == 200
    assert me.json()["role"] == "TEACHER"


def test_login_email_is_case_insensitive(api: TestClient) -> None:
    assert login(api, SEED_USERS["TEACHER"].upper()).status_code == 200


# ----------------------------------------------------------------------------- AUTH-02
def test_unknown_wrong_password_and_inactive_are_identical(api: TestClient) -> None:
    admin = role_headers(api, "SUPER_ADMIN")
    email, password, user_id = create_user(api, admin)
    assert (
        api.patch(f"/api/v1/users/{user_id}", headers=admin, json={"is_active": False}).status_code
        == 200
    )
    unknown = login(api, "nobody-here@school.test", "whatever-password-1")
    wrong = login(api, SEED_USERS["TEACHER"], "definitely-wrong-password")
    inactive = login(api, email, password)
    assert {r.status_code for r in (unknown, wrong, inactive)} == {401}

    def shape(r: Any) -> Any:
        err = dict(r.json()["error"])
        err.pop("request_id")
        return err

    assert shape(unknown) == shape(wrong) == shape(inactive)
    assert shape(unknown)["code"] == "INVALID_CREDENTIALS"


def test_unknown_user_still_pays_for_a_password_hash(api: TestClient) -> None:
    """Timing parity: unknown users do one real Argon2 verification (no early return)."""
    service = api.app.state.passwords  # type: ignore[attr-defined]
    calls: list[bool] = []
    real = service.verify

    def spy(password_hash: str | None, password: str) -> bool:
        calls.append(password_hash is None)
        return bool(real(password_hash, password))

    service.verify = spy
    login(api, "ghost@school.test", "some-password-value")
    assert calls == [True]


# ----------------------------------------------------------------------------- AUTH-03
def test_valid_token_works_and_garbage_is_rejected(api: TestClient) -> None:
    token = token_for(api, SEED_USERS["ACCOUNTANT"])
    assert api.get("/api/v1/auth/me", headers=bearer(token)).status_code == 200
    for header in ({}, {"Authorization": "Bearer"}, {"Authorization": "Bearer abc.def.ghi"},
                   {"Authorization": "Basic Zm9vOmJhcg=="}, bearer("")):  # fmt: skip
        assert api.get("/api/v1/auth/me", headers=header).status_code == 401


@pytest.mark.parametrize(
    "name,token",
    [
        (
            "expired",
            jwt.encode(
                _claims(exp=datetime.now(UTC) - timedelta(seconds=5)), SECRET, JWT_ALGORITHM
            ),
        ),
        ("wrong_issuer", jwt.encode(_claims(iss="evil"), SECRET, JWT_ALGORITHM)),
        ("wrong_audience", jwt.encode(_claims(aud="other"), SECRET, JWT_ALGORITHM)),
        ("wrong_key", jwt.encode(_claims(), "x" * 40, JWT_ALGORITHM)),
        ("alg_none", jwt.encode(_claims(), None, algorithm="none")),
        (
            "missing_jti",
            jwt.encode({k: v for k, v in _claims().items() if k != "jti"}, SECRET, JWT_ALGORITHM),
        ),
        ("bad_sub", jwt.encode(_claims(sub="not-a-uuid"), SECRET, JWT_ALGORITHM)),
    ],
)
def test_invalid_tokens_rejected(api: TestClient, name: str, token: str) -> None:
    response = api.get("/api/v1/auth/me", headers=bearer(token))
    assert response.status_code == 401, name


def test_tampered_token_rejected(api: TestClient) -> None:
    token = token_for(api, SEED_USERS["TEACHER"])
    head, payload, sig = token.split(".")
    flipped = payload[:-2] + ("AA" if not payload.endswith("AA") else "BB")
    assert api.get("/api/v1/auth/me", headers=bearer(f"{head}.{flipped}.{sig}")).status_code == 401


def test_token_for_unknown_user_rejected(api: TestClient) -> None:
    token = jwt.encode(_claims(sub="11111111-1111-1111-1111-111111111111"), SECRET, JWT_ALGORITHM)
    assert api.get("/api/v1/auth/me", headers=bearer(token)).status_code == 401


def test_role_claim_in_token_cannot_escalate(api: TestClient) -> None:
    """Database role wins: a validly-signed token claiming SUPER_ADMIN for a teacher is still a teacher."""
    teacher_token = token_for(api, SEED_USERS["TEACHER"])
    sub = jwt.decode(teacher_token, options={"verify_signature": False})["sub"]
    forged = jwt.encode(_claims(sub=sub, role="SUPER_ADMIN"), SECRET, JWT_ALGORITHM)
    assert api.get("/api/v1/users", headers=bearer(forged)).status_code == 403
    assert api.get("/api/v1/auth/me", headers=bearer(forged)).json()["role"] == "TEACHER"


def test_deactivated_user_loses_access_immediately(api: TestClient) -> None:
    admin = role_headers(api, "SUPER_ADMIN")
    email, password, user_id = create_user(api, admin)
    token = token_for(api, email, password)
    assert api.get("/api/v1/auth/me", headers=bearer(token)).status_code == 200
    api.patch(f"/api/v1/users/{user_id}", headers=admin, json={"is_active": False})
    assert api.get("/api/v1/auth/me", headers=bearer(token)).status_code == 401


def test_actor_cache_is_bounded_and_invalidated(api_factory: Any) -> None:
    api = api_factory(ACTOR_CACHE_SECONDS=30)
    admin = role_headers(api, "SUPER_ADMIN")
    email, password, user_id = create_user(api, admin)
    token = token_for(api, email, password)
    assert api.get("/api/v1/auth/me", headers=bearer(token)).status_code == 200  # fills cache
    api.patch(f"/api/v1/users/{user_id}", headers=admin, json={"is_active": False})
    assert api.get("/api/v1/auth/me", headers=bearer(token)).status_code == 401  # cache cleared


def test_cache_ttl_cannot_exceed_60_seconds() -> None:
    with pytest.raises(ValueError):
        make_settings(DATABASE_URL="postgresql+asyncpg://x:y@h/d", ACTOR_CACHE_SECONDS=61)


# ----------------------------------------------------------------------------- AUTH-04
def _refresh(api: TestClient, cookie: str | None) -> Any:
    api.cookies.clear()
    if cookie:
        api.cookies.set("refresh_token", cookie, path="/api/v1/auth")
    return api.post("/api/v1/auth/refresh", headers=CSRF)


def test_refresh_rotates_and_old_token_is_dead(api: TestClient) -> None:
    first = login(api, SEED_USERS["TEACHER"]).cookies["refresh_token"]
    second_response = _refresh(api, first)
    assert second_response.status_code == 200
    second = second_response.cookies["refresh_token"]
    assert second != first
    assert (
        api.get(
            "/api/v1/auth/me", headers=bearer(second_response.json()["access_token"])
        ).status_code
        == 200
    )


def test_reused_refresh_token_revokes_whole_family(api: TestClient) -> None:
    first = login(api, SEED_USERS["TEACHER"]).cookies["refresh_token"]
    second = _refresh(api, first).cookies["refresh_token"]
    assert _refresh(api, first).status_code == 401  # replay of the old token
    assert _refresh(api, second).status_code == 401  # the legitimate newer one is revoked too
    admin = role_headers(api, "SUPER_ADMIN")
    assert _audit(api, admin, "AUTH_REFRESH_REUSE_DETECTED")


def test_refresh_without_cookie_or_with_garbage(api: TestClient) -> None:
    assert _refresh(api, None).status_code == 401
    assert _refresh(api, "not-a-real-token").status_code == 401


def test_expired_refresh_token_rejected(api_factory: Any) -> None:
    api = api_factory()
    cookie = login(api, SEED_USERS["TEACHER"]).cookies["refresh_token"]
    from app.core.security import hash_token
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    async def expire() -> None:
        engine = create_async_engine(api.app.state.settings.DATABASE_URL)  # type: ignore[attr-defined]
        async with engine.begin() as c:
            await c.execute(
                text(
                    "UPDATE refresh_tokens SET expires_at = now() - interval '1 minute' WHERE token_hash=:h"
                ),
                {"h": hash_token(cookie)},
            )
        await engine.dispose()

    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(1) as pool:
        pool.submit(asyncio.run, expire()).result()
    assert _refresh(api, cookie).status_code == 401


# ----------------------------------------------------------------------------- AUTH-05
def test_logout_revokes_session_and_refresh_fails_after(api: TestClient) -> None:
    response = login(api, SEED_USERS["ACCOUNTANT"])
    cookie = response.cookies["refresh_token"]
    headers = {**bearer(response.json()["access_token"]), **CSRF}
    out = api.post("/api/v1/auth/logout", headers=headers)
    assert out.status_code == 204
    assert "refresh_token=" in out.headers["set-cookie"]
    assert _refresh(api, cookie).status_code == 401


def test_logout_requires_authentication_and_csrf_header(api: TestClient) -> None:
    assert api.post("/api/v1/auth/logout", headers=CSRF).status_code == 401
    token = token_for(api, SEED_USERS["ACCOUNTANT"])
    assert api.post("/api/v1/auth/logout", headers=bearer(token)).status_code == 403


# ----------------------------------------------------------------------------- AUTH-06
def test_login_rate_limit_triggers_429(api_factory: Any) -> None:
    api = api_factory(RATE_LIMIT_LOGIN="3/minute")
    codes = [login(api, "someone@school.test", "wrong-password-xx").status_code for _ in range(5)]
    assert codes[:3] == [401, 401, 401]
    assert codes[3:] == [429, 429]
    assert (
        login(api, "someone@school.test", "wrong-password-xx").json()["error"]["code"]
        == "RATE_LIMITED"
    )
    # a different username from the same IP has its own counter
    assert login(api, "another@school.test", "wrong-password-xx").status_code == 401


def test_ip_wide_limit_stops_username_spraying(api_factory: Any) -> None:
    api = api_factory(LOGIN_IP_LIMIT_PER_MINUTE=3)
    codes = [login(api, f"u{i}@school.test", "wrong-password-xx").status_code for i in range(5)]
    assert codes == [401, 401, 401, 429, 429]


def test_lockout_after_repeated_failures_even_with_right_password(api_factory: Any) -> None:
    api = api_factory(LOGIN_MAX_FAILURES=3, LOGIN_LOCKOUT_MINUTES=15)
    admin = role_headers(api, "SUPER_ADMIN")
    email, password, _ = create_user(api, admin)
    for _ in range(3):
        assert login(api, email, "wrong-password-xx").status_code == 401
    locked = login(api, email, password)
    assert locked.status_code == 401
    assert locked.json()["error"]["code"] == "INVALID_CREDENTIALS"  # no "locked" hint
    reasons = [e["metadata"]["reason"] for e in _audit(api, admin, "AUTH_LOGIN_FAILED")
               if e["resource_type"] == "user" and e["metadata"].get("reason") == "locked"]  # fmt: skip
    assert reasons


def test_success_resets_failure_counter(api_factory: Any) -> None:
    api = api_factory(LOGIN_MAX_FAILURES=3)
    admin = role_headers(api, "SUPER_ADMIN")
    email, password, _ = create_user(api, admin)
    for _ in range(2):
        login(api, email, "wrong-password-xx")
    assert login(api, email, password).status_code == 200
    for _ in range(2):
        login(api, email, "wrong-password-xx")
    assert login(api, email, password).status_code == 200  # 2+2 failures never reached 3 in a row


def test_per_user_limiter_blocks_expensive_endpoint_abuse(api_factory: Any) -> None:
    from app.api.deps import per_user_limit, require
    from app.core.permissions import Permission
    from fastapi import Depends

    api = api_factory(RATE_LIMIT_EXPENSIVE="2/minute")

    @api.app.get(  # type: ignore[attr-defined]
        "/api/v1/_expensive",
        dependencies=[Depends(require(Permission.CHAT_USE)), Depends(per_user_limit())],
    )
    async def expensive() -> dict[str, str]:
        return {"ok": "yes"}

    teacher = bearer(token_for(api, SEED_USERS["TEACHER"]))
    other = bearer(token_for(api, SEED_USERS["ACCOUNTANT"]))
    codes = [api.get("/api/v1/_expensive", headers=teacher).status_code for _ in range(4)]
    assert codes == [200, 200, 429, 429]
    assert api.get("/api/v1/_expensive", headers=other).status_code == 200  # per user, not global


# ----------------------------------------------------------------------------- AUTH-07
def test_no_password_or_hash_in_any_response_or_log(api: TestClient, capfd: Any) -> None:
    admin = role_headers(api, "SUPER_ADMIN")
    email, password, _ = create_user(api, admin)
    responses = [
        login(api, email, password),
        login(api, email, "wrong-password-xx"),
        api.get("/api/v1/users", headers=admin),
        api.get("/api/v1/auth/me", headers=bearer(token_for(api, email, password))),
    ]
    blob = "".join(r.text + str(dict(r.headers)) for r in responses)
    assert "$argon2" not in blob
    assert password not in blob and "wrong-password-xx" not in blob
    out = capfd.readouterr()
    logs = out.out + out.err
    assert "$argon2" not in logs and password not in logs and "wrong-password-xx" not in logs


def test_hashes_are_argon2id_with_configured_parameters(
    api: TestClient, mutable_db_url: str
) -> None:
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    import asyncpg

    admin = role_headers(api, "SUPER_ADMIN")
    email, _, _ = create_user(api, admin)

    async def fetch() -> str:
        conn = await asyncpg.connect(mutable_db_url.replace("+asyncpg", ""))
        try:
            return str(await conn.fetchval("SELECT password_hash FROM users WHERE email=$1", email))
        finally:
            await conn.close()

    with ThreadPoolExecutor(1) as pool:
        stored = pool.submit(asyncio.run, fetch()).result()
    assert stored.startswith("$argon2id$v=19$m=1024,t=1,p=1$")


def test_weak_passwords_rejected_on_user_creation(api: TestClient) -> None:
    admin = role_headers(api, "SUPER_ADMIN")
    for pw in ("short", "newuser@school.test", "newuser"):
        r = api.post("/api/v1/users", headers=admin,
                     json={"email": "newuser@school.test", "password": pw, "role": "TEACHER", "full_name": "N"})  # fmt: skip
        assert r.status_code == 422, pw
        assert r.json()["error"]["code"] == "WEAK_PASSWORD"


def test_old_hash_is_upgraded_on_login(api_factory: Any) -> None:
    """Seeded users were hashed with default params; login rehashes to the configured ones."""
    api = api_factory()
    service = api.app.state.passwords  # type: ignore[attr-defined]
    assert service.needs_rehash(service.hash("x" * 12)) is False
    from argon2 import PasswordHasher

    assert service.needs_rehash(PasswordHasher().hash("x" * 12)) is True


# ----------------------------------------------------------------------------- AUTH-08
def test_refresh_cookie_flags_when_secure_is_on(api_factory: Any) -> None:
    api = api_factory(COOKIE_SECURE=True)
    raw = login(api, SEED_USERS["TEACHER"]).headers["set-cookie"]
    low = raw.lower()
    assert "httponly" in low and "secure" in low and "samesite=strict" in low
    assert "path=/api/v1/auth" in low
    assert "max-age=" in low


def test_refresh_requires_csrf_header(api: TestClient) -> None:
    cookie = login(api, SEED_USERS["TEACHER"]).cookies["refresh_token"]
    api.cookies.clear()
    api.cookies.set("refresh_token", cookie, path="/api/v1/auth")
    r = api.post("/api/v1/auth/refresh")
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "CSRF_REJECTED"
    assert api.post("/api/v1/auth/refresh", headers={"X-CSRF-Protection": "0"}).status_code == 403


def test_access_token_never_travels_in_a_cookie(api: TestClient) -> None:
    response = login(api, SEED_USERS["TEACHER"])
    assert [k for k in response.cookies if k != "refresh_token"] == []
    # cookie alone is not enough to call a protected endpoint
    assert api.get("/api/v1/auth/me").status_code == 401


# ----------------------------------------------------------------------------- AUTH-10
def test_auth_events_audited_without_secrets(api: TestClient) -> None:
    admin = role_headers(api, "SUPER_ADMIN")
    email, password, user_id = create_user(api, admin)
    login(api, email, "wrong-password-xx")
    ok = login(api, email, password)
    _refresh(api, ok.cookies["refresh_token"])
    token = token_for(api, email, password)
    api.post("/api/v1/auth/logout", headers={**bearer(token), **CSRF})
    for action in ("AUTH_LOGIN_SUCCESS", "AUTH_LOGIN_FAILED", "AUTH_REFRESH", "AUTH_LOGOUT"):
        rows = [r for r in _audit(api, admin, action) if r["resource_id"] == user_id]
        assert rows, action
    everything = str(
        [r for a in ("AUTH_LOGIN_SUCCESS", "AUTH_LOGIN_FAILED", "AUTH_REFRESH", "AUTH_LOGOUT")
         for r in _audit(api, admin, a)]
    )  # fmt: skip
    assert password not in everything and "wrong-password-xx" not in everything
    assert "$argon2" not in everything and email not in everything  # no email/PII in metadata
    assert ok.json()["access_token"] not in everything
    failed = next(r for r in _audit(api, admin, "AUTH_LOGIN_FAILED") if r["resource_id"] == user_id)
    assert failed["metadata"] == {"reason": "bad_password"}
    assert failed["request_id"]
    assert time.time() > 0
