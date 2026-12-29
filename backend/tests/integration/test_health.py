from __future__ import annotations

import pytest
from app.main import create_app
from fastapi.testclient import TestClient

from tests.conftest import make_settings

pytestmark = pytest.mark.integration


def test_healthz_is_alive_without_database() -> None:
    # Port 1 can never be a database: liveness must not depend on it.
    bad = make_settings(DATABASE_URL="postgresql+asyncpg://x:y@127.0.0.1:1/none")
    with TestClient(create_app(bad)) as client:
        response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_ok_with_database(client: TestClient) -> None:
    response = client.get("/readyz")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ready"
    assert body["checks"]["database"] == "ok"
    assert body["checks"]["migrations"] == "ok"


def test_readyz_fails_when_database_is_down() -> None:
    bad = make_settings(
        DATABASE_URL="postgresql+asyncpg://x:y@127.0.0.1:1/none", DB_POOL_TIMEOUT_SECONDS=2
    )
    with TestClient(create_app(bad)) as client:
        response = client.get("/readyz")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["database"] == "fail"
    # The probe must not leak connection details.
    assert "127.0.0.1" not in response.text
    assert "asyncpg" not in response.text


def test_readyz_fails_when_database_is_not_migrated(empty_db_url: str) -> None:
    with TestClient(create_app(make_settings(DATABASE_URL=empty_db_url))) as client:
        response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "ok", "migrations": "behind"}
