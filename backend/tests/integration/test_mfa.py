"""AUTH-09: TOTP enrollment, required-role gating, recovery codes."""

from __future__ import annotations

from typing import Any

import pyotp
from fastapi.testclient import TestClient

from tests.api_helpers import CSRF, bearer, create_user, login, role_headers


def _enroll(api: TestClient, headers: dict[str, str]) -> str:
    r = api.post("/api/v1/auth/mfa/enroll", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["otpauth_uri"].startswith("otpauth://totp/")
    return str(r.json()["secret"])


def test_full_enrollment_then_login_requires_code(api: TestClient) -> None:
    admin = role_headers(api, "SUPER_ADMIN")
    email, password, _ = create_user(api, admin, "ACCOUNTANT")
    headers = bearer(login(api, email, password).json()["access_token"])
    secret = _enroll(api, headers)
    bad = api.post("/api/v1/auth/mfa/verify", headers=headers, json={"code": "000000"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "MFA_CODE_INVALID"
    ok = api.post(
        "/api/v1/auth/mfa/verify", headers=headers, json={"code": pyotp.TOTP(secret).now()}
    )
    assert ok.status_code == 200
    codes = ok.json()["recovery_codes"]
    assert len(codes) == 8 and len(set(codes)) == 8
    # login now needs the code
    assert login(api, email, password).status_code == 401
    assert login(api, email, password, mfa_code="123456").status_code == 401
    good = login(api, email, password, mfa_code=pyotp.TOTP(secret).now())
    assert good.status_code == 200
    # enrolling again is refused
    assert (
        api.post("/api/v1/auth/mfa/enroll", headers=bearer(good.json()["access_token"])).status_code
        == 409
    )


def test_secret_is_encrypted_at_rest_and_recovery_codes_hashed(
    api: TestClient, mutable_db_url: str
) -> None:
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    import asyncpg

    admin = role_headers(api, "SUPER_ADMIN")
    email, password, _ = create_user(api, admin, "TEACHER")
    headers = bearer(login(api, email, password).json()["access_token"])
    secret = _enroll(api, headers)
    codes = api.post(
        "/api/v1/auth/mfa/verify", headers=headers, json={"code": pyotp.TOTP(secret).now()}
    ).json()["recovery_codes"]

    async def fetch() -> Any:
        conn = await asyncpg.connect(mutable_db_url.replace("+asyncpg", ""))
        try:
            return await conn.fetchrow(
                "SELECT mfa_secret_enc, mfa_recovery_hashes::text h FROM users WHERE email=$1",
                email,
            )
        finally:
            await conn.close()

    with ThreadPoolExecutor(1) as pool:
        row = pool.submit(asyncio.run, fetch()).result()
    assert secret not in row["mfa_secret_enc"]
    assert all(c not in row["h"] for c in codes)


def test_recovery_code_works_once(api: TestClient) -> None:
    admin = role_headers(api, "SUPER_ADMIN")
    email, password, _ = create_user(api, admin, "TEACHER")
    headers = bearer(login(api, email, password).json()["access_token"])
    secret = _enroll(api, headers)
    codes = api.post(
        "/api/v1/auth/mfa/verify", headers=headers, json={"code": pyotp.TOTP(secret).now()}
    ).json()["recovery_codes"]
    assert login(api, email, password, mfa_code=codes[0]).status_code == 200
    assert login(api, email, password, mfa_code=codes[0]).status_code == 401  # single use
    assert login(api, email, password, mfa_code=codes[1]).status_code == 200


def test_required_role_gets_restricted_token_until_enrolled(api_factory: Any) -> None:
    api = api_factory(MFA_REQUIRED_ROLES="ACCOUNTANT")
    admin = role_headers(api, "SUPER_ADMIN")  # SUPER_ADMIN not required in this config
    email, password, _ = create_user(api, admin, "ACCOUNTANT")
    first = login(api, email, password)
    assert first.status_code == 200
    assert first.json()["mfa_enrollment_required"] is True
    assert "refresh_token" not in first.cookies  # no long-lived session while pending
    pending = bearer(first.json()["access_token"])
    me = api.get("/api/v1/auth/me", headers=pending).json()
    assert me["mfa_pending"] is True and me["permissions"] == []
    # everything except /auth/me, /auth/mfa/* and logout is blocked
    blocked = api.get("/api/v1/users", headers=pending)
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "MFA_ENROLLMENT_REQUIRED"
    secret = _enroll(api, pending)
    done = api.post(
        "/api/v1/auth/mfa/verify", headers=pending, json={"code": pyotp.TOTP(secret).now()}
    )
    assert done.status_code == 200
    full = bearer(done.json()["access_token"])
    assert "refresh_token" in done.cookies
    me = api.get("/api/v1/auth/me", headers=full).json()
    assert me["mfa_pending"] is False and me["mfa_enabled"] is True and me["permissions"]
    assert api.post("/api/v1/auth/logout", headers={**pending, **CSRF}).status_code == 204


def test_verify_without_enroll_and_bad_input(api: TestClient) -> None:
    admin = role_headers(api, "SUPER_ADMIN")
    email, password, _ = create_user(api, admin, "TEACHER")
    headers = bearer(login(api, email, password).json()["access_token"])
    r = api.post("/api/v1/auth/mfa/verify", headers=headers, json={"code": "123456"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "MFA_NOT_STARTED"
    assert (
        api.post("/api/v1/auth/mfa/verify", headers=headers, json={"code": "1"}).status_code == 422
    )
    assert (
        api.post(
            "/api/v1/auth/mfa/verify", headers=headers, json={"code": "123456", "x": 1}
        ).status_code
        == 422
    )


def test_mfa_events_are_audited(api: TestClient) -> None:
    admin = role_headers(api, "SUPER_ADMIN")
    email, password, user_id = create_user(api, admin, "TEACHER")
    headers = bearer(login(api, email, password).json()["access_token"])
    secret = _enroll(api, headers)
    api.post("/api/v1/auth/mfa/verify", headers=headers, json={"code": pyotp.TOTP(secret).now()})
    for action in ("AUTH_MFA_ENROLL_STARTED", "AUTH_MFA_ENABLED"):
        rows = api.get(
            "/api/v1/audit-logs", headers=admin, params={"action": action, "limit": 100}
        ).json()["items"]
        assert any(r["resource_id"] == user_id for r in rows), action
        assert secret not in str(rows)
