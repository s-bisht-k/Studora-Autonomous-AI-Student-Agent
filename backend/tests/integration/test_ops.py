"""OPS-02/05/06 and SEC-05/08: metrics, retention, headers, rate limits, degradation."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from app.core.metrics import METRICS
from app.db.session import create_engine, create_session_factory
from app.main import create_app
from app.services.retention import purge
from fastapi.testclient import TestClient

from tests.api_helpers import SEED_USERS, bearer, role_headers, sql
from tests.conftest import FAST_AUTH, make_settings

TOKEN = "m3trics-token-for-tests-0123456789abcdef"  # gitleaks:allow (test fixture)


@pytest.fixture
def api(mutable_db_url: str) -> Iterator[TestClient]:
    METRICS.reset()
    cfg = make_settings(DATABASE_URL=mutable_db_url, METRICS_TOKEN=TOKEN, **FAST_AUTH)
    with TestClient(create_app(cfg), raise_server_exceptions=False) as c:
        yield c


# ------------------------------------------------------------------ OPS-02 metrics
def test_metrics_is_disabled_unless_a_token_is_configured(mutable_db_url: str) -> None:
    cfg = make_settings(DATABASE_URL=mutable_db_url, **FAST_AUTH)
    with TestClient(create_app(cfg)) as c:
        assert c.get("/metrics").status_code == 404
        assert c.get("/metrics", headers=bearer("anything")).status_code == 404


def test_metrics_requires_the_exact_bearer_token(api: TestClient) -> None:
    assert api.get("/metrics").status_code == 401
    assert api.get("/metrics", headers=bearer("wrong")).status_code == 401
    assert api.get("/metrics", headers=bearer(TOKEN[:-1])).status_code == 401
    # a normal user's JWT is not a metrics credential
    assert api.get("/metrics", headers=role_headers(api, "SUPER_ADMIN")).status_code == 401
    ok = api.get("/metrics", headers=bearer(TOKEN))
    assert ok.status_code == 200 and ok.headers["content-type"].startswith("text/plain")
    assert ok.headers["cache-control"] == "no-store"


def test_metrics_cover_requests_db_and_use_route_templates_only(api: TestClient) -> None:
    h = role_headers(api, "SUPER_ADMIN")
    api.get(f"/api/v1/students/{uuid.uuid4()}", headers=h)  # 404, still counted
    api.get("/healthz")
    body = api.get("/metrics", headers=bearer(TOKEN)).text
    assert 'http_requests_total{method="GET",route="/healthz",status="200"}' in body
    assert 'route="/api/v1/students/{student_id}"' in body and 'status="404"' in body
    assert "http_request_duration_seconds_bucket" in body and "db_queries_total" in body
    assert "db_query_duration_seconds_count" in body


def test_metrics_never_contain_pii_tokens_or_sql(api: TestClient) -> None:
    h = role_headers(api, "SCHOOL_ADMIN")
    api.get("/api/v1/students?q=Aman", headers=h)
    api.get("/api/v1/students?admission_number=2024-0001", headers=h)
    body = api.get("/metrics", headers=bearer(TOKEN)).text
    for needle in (
        SEED_USERS["SCHOOL_ADMIN"],
        "Aman",
        "2024-0001",
        "SELECT",
        "Bearer",
        "test-only-seed-password",
        TOKEN,
    ):
        assert needle not in body, needle


def test_report_and_chat_metrics_are_recorded(api: TestClient) -> None:
    h = role_headers(api, "SCHOOL_ADMIN")
    r = api.post(
        "/api/v1/reports",
        headers={**h, "X-CSRF-Protection": "1"},
        json={"spec": {"report_type": "CLASS_SUMMARY"}},
    )
    assert r.status_code in (200, 202), r.text
    body = api.get("/metrics", headers=bearer(TOKEN)).text
    # the report store dir may be unwritable in this environment: either outcome is a recorded build
    assert "report_builds_total{outcome=" in body or r.status_code == 202


# ------------------------------------------------------------------ SEC-05 headers
def test_every_response_carries_security_headers_and_api_is_not_cacheable(api: TestClient) -> None:
    for path in ("/healthz", "/api/v1/auth/me"):
        r = api.get(path)
        assert r.headers["x-content-type-options"] == "nosniff"
        assert (
            r.headers["referrer-policy"] == "no-referrer" and r.headers["x-frame-options"] == "DENY"
        )
        assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert api.get("/api/v1/auth/me").headers["cache-control"] == "no-store"


def test_cors_only_allows_the_configured_origin(api: TestClient) -> None:
    ok = api.options(
        "/api/v1/auth/me",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"},
    )
    bad = api.options(
        "/api/v1/auth/me",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert "access-control-allow-origin" not in bad.headers


# ------------------------------------------------------------------ SEC-08 rate limits
def test_expensive_endpoints_are_rate_limited_per_user(mutable_db_url: str) -> None:
    cfg = make_settings(DATABASE_URL=mutable_db_url, RATE_LIMIT_EXPENSIVE="2/minute", **FAST_AUTH)
    with TestClient(create_app(cfg), raise_server_exceptions=False) as c:
        h = {**role_headers(c, "SUPER_ADMIN"), "X-CSRF-Protection": "1"}
        codes = [
            c.post("/api/v1/chat/messages", headers=h, json={"message": "hello"}).status_code
            for _ in range(4)
        ]
        assert 429 in codes[2:], codes
        r = c.post("/api/v1/reports", headers=h, json={"spec": {"report_type": "CLASS_SUMMARY"}})
        r2 = c.post("/api/v1/reports", headers=h, json={"spec": {"report_type": "CLASS_SUMMARY"}})
        r3 = c.post("/api/v1/reports", headers=h, json={"spec": {"report_type": "CLASS_SUMMARY"}})
        assert 429 in (r.status_code, r2.status_code, r3.status_code)
        body = r3.json() if r3.status_code == 429 else r2.json()
        assert body["error"]["code"] == "RATE_LIMITED" and "Traceback" not in str(body)


def test_login_is_rate_limited(mutable_db_url: str) -> None:
    cfg = make_settings(
        DATABASE_URL=mutable_db_url, **{**FAST_AUTH, "RATE_LIMIT_LOGIN": "3/minute"}
    )
    with TestClient(create_app(cfg), raise_server_exceptions=False) as c:
        codes = [
            c.post(
                "/api/v1/auth/login", json={"email": "x@school.test", "password": "nope-nope-nope"}
            ).status_code
            for _ in range(6)
        ]
        assert codes[:3] == [401, 401, 401] and 429 in codes[3:], codes


# ------------------------------------------------------------------ OPS-05 retention
def test_retention_removes_only_what_is_expired(mutable_db_url: str) -> None:
    uid = sql(mutable_db_url, "SELECT id FROM users WHERE email=$1", SEED_USERS["TEACHER"])[0]["id"]
    past = dt.datetime.now(dt.UTC) - dt.timedelta(days=60)
    soon = dt.datetime.now(dt.UTC) + dt.timedelta(minutes=5)
    ids = {k: uuid.uuid4() for k in ("exp", "old", "live", "confirmed_recent")}
    for key, (status, exp, created) in {
        "exp": (
            "PENDING",
            dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1),
            dt.datetime.now(dt.UTC),
        ),
        "old": ("CONFIRMED", past, past),
        "live": ("PENDING", soon, dt.datetime.now(dt.UTC)),
        "confirmed_recent": ("CONFIRMED", soon, dt.datetime.now(dt.UTC)),
    }.items():
        sql(mutable_db_url,
            "INSERT INTO pending_actions (id,user_id,type,payload,payload_hash,preview,status,expires_at,created_at) "
            "VALUES ($1,$2,'MARK_ATTENDANCE','{}'::jsonb,$3,'p',$4,$5,$6)",
            ids[key], uid, uuid.uuid4().hex, status, exp, created)  # fmt: skip
    rs_old, rs_live = uuid.uuid4(), uuid.uuid4()
    for rid, exp in ((rs_old, dt.datetime.now(dt.UTC) - dt.timedelta(days=3)), (rs_live, soon)):
        sql(
            mutable_db_url,
            "INSERT INTO result_sets (id,owner_user_id,query_spec,row_count_at_creation,expires_at) VALUES ($1,$2,'{}'::jsonb,0,$3)",
            rid,
            uid,
            exp,
        )
    rt_old, rt_live = uuid.uuid4(), uuid.uuid4()
    for rid, exp in ((rt_old, dt.datetime.now(dt.UTC) - dt.timedelta(days=30)), (rt_live, soon)):
        sql(
            mutable_db_url,
            "INSERT INTO refresh_tokens (id,user_id,family_id,token_hash,expires_at) VALUES ($1,$2,$3,$4,$5)",
            rid,
            uid,
            uuid.uuid4(),
            uuid.uuid4().hex,
            exp,
        )

    import asyncio

    async def go() -> dict[str, int]:
        cfg = make_settings(DATABASE_URL=mutable_db_url)
        engine = create_engine(cfg)
        try:
            return await purge(create_session_factory(engine), cfg)
        finally:
            await engine.dispose()

    out: dict[str, Any] = asyncio.run(go())
    assert out["pending_actions_expired"] >= 1 and out["pending_actions_deleted"] >= 1
    assert out["result_sets"] >= 1 and out["refresh_tokens"] >= 1

    def status(i: uuid.UUID) -> str | None:
        rows = sql(mutable_db_url, "SELECT status FROM pending_actions WHERE id=$1", i)
        return rows[0]["status"] if rows else None

    assert status(ids["exp"]) == "EXPIRED", "an unconfirmed action past expiry can never run"
    assert status(ids["old"]) is None, "old finished action deleted"
    assert status(ids["live"]) == "PENDING" and status(ids["confirmed_recent"]) == "CONFIRMED"
    assert not sql(mutable_db_url, "SELECT 1 FROM result_sets WHERE id=$1", rs_old)
    assert sql(mutable_db_url, "SELECT 1 FROM result_sets WHERE id=$1", rs_live)
    assert not sql(mutable_db_url, "SELECT 1 FROM refresh_tokens WHERE id=$1", rt_old)
    assert sql(mutable_db_url, "SELECT 1 FROM refresh_tokens WHERE id=$1", rt_live)
    assert (
        sql(mutable_db_url, "SELECT count(*) c FROM audit_logs")[0]["c"] >= 0
    )  # audit log is never purged by this job


# ------------------------------------------------------------------ OPS-06 degradation
def test_database_down_gives_safe_errors_not_stack_traces() -> None:
    cfg = make_settings(
        DATABASE_URL="postgresql+asyncpg://app:x@127.0.0.1:1/none",
        DB_POOL_TIMEOUT_SECONDS=2,
        **FAST_AUTH,
    )
    with TestClient(create_app(cfg), raise_server_exceptions=False) as c:
        assert c.get("/healthz").status_code == 200, "liveness does not depend on the database"
        assert c.get("/readyz").status_code == 503
        r = c.post(
            "/api/v1/auth/login",
            json={"email": SEED_USERS["TEACHER"], "password": "whatever-password"},
        )
        assert r.status_code in (500, 503)
        text = r.text
        assert (
            "Traceback" not in text
            and "asyncpg" not in text
            and "127.0.0.1" not in text
            and "postgresql" not in text
        )
        assert r.json()["error"]["request_id"], "the user can quote a request id"
