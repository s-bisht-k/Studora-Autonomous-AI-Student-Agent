from __future__ import annotations

from collections.abc import Iterator

import pytest
from app.api.deps import enforce_declared_permission
from app.core.errors import AppError
from app.main import create_app
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

from tests.conftest import make_settings


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: int


@pytest.fixture
def client() -> Iterator[TestClient]:
    app: FastAPI = create_app(make_settings())
    # These probe routes only exercise error formatting; skip the deny-by-default route guard
    # (it has its own tests in tests/authz_matrix).
    app.dependency_overrides[enforce_declared_permission] = lambda: None

    @app.get("/t/app-error")
    async def app_error() -> None:
        raise AppError("CONFLICT", "Already confirmed.", 409, [{"field": "id", "issue": "used"}])

    @app.post("/t/validate")
    async def validate(body: Payload) -> None:
        return None

    @app.get("/t/boom")
    async def boom() -> None:
        raise RuntimeError("password=hunter2 SELECT * FROM students /srv/app/secret.py")

    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _assert_envelope(body: dict[str, object], code: str, request_id: str) -> dict[str, object]:
    assert set(body) == {"error"}
    error = body["error"]
    assert isinstance(error, dict)
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
    assert error["request_id"] == request_id
    return error


def test_app_error_uses_envelope_and_status(client: TestClient) -> None:
    r = client.get("/t/app-error")
    assert r.status_code == 409
    error = _assert_envelope(r.json(), "CONFLICT", r.headers["X-Request-ID"])
    assert error["details"] == [{"field": "id", "issue": "used"}]


def test_unknown_route_is_404_envelope(client: TestClient) -> None:
    r = client.get("/nope")
    assert r.status_code == 404
    _assert_envelope(r.json(), "NOT_FOUND", r.headers["X-Request-ID"])


def test_method_not_allowed_envelope(client: TestClient) -> None:
    r = client.post("/healthz")
    assert r.status_code == 405
    _assert_envelope(r.json(), "METHOD_NOT_ALLOWED", r.headers["X-Request-ID"])


def test_validation_error_is_422_and_does_not_echo_input(client: TestClient) -> None:
    r = client.post("/t/validate", json={"amount": "SECRET-INPUT-VALUE", "extra": 1})
    assert r.status_code == 422
    error = _assert_envelope(r.json(), "VALIDATION_ERROR", r.headers["X-Request-ID"])
    assert isinstance(error["details"], list) and len(error["details"]) == 2
    assert "SECRET-INPUT-VALUE" not in r.text


def test_unhandled_exception_is_generic_500_without_internals(client: TestClient) -> None:
    r = client.get("/t/boom")
    assert r.status_code == 500
    _assert_envelope(r.json(), "INTERNAL_ERROR", r.headers["X-Request-ID"])
    for leaked in ("hunter2", "SELECT", "/srv/app", "Traceback", "RuntimeError"):
        assert leaked not in r.text
