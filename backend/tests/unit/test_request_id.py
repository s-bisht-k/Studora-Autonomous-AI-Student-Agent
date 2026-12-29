from __future__ import annotations

import pytest
from app.main import create_app
from fastapi.testclient import TestClient

from tests.conftest import make_settings, parse_log_lines


def test_generates_request_id_when_missing() -> None:
    with TestClient(create_app(make_settings())) as c:
        rid = c.get("/healthz").headers["X-Request-ID"]
    assert len(rid) == 32 and rid.isalnum()


def test_accepts_valid_incoming_request_id() -> None:
    with TestClient(create_app(make_settings())) as c:
        r = c.get("/healthz", headers={"X-Request-ID": "trace-abc-12345"})
    assert r.headers["X-Request-ID"] == "trace-abc-12345"


@pytest.mark.parametrize("bad", ["short", "has space in it!!", "x" * 100, "a\tb-12345678"])
def test_replaces_invalid_incoming_request_id(bad: str) -> None:
    with TestClient(create_app(make_settings())) as c:
        r = c.get("/healthz", headers={"X-Request-ID": bad})
    assert r.headers["X-Request-ID"] != bad
    assert len(r.headers["X-Request-ID"]) == 32


def test_request_id_in_every_log_line_of_the_request(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with TestClient(create_app(make_settings())) as c:
        capsys.readouterr()  # drop startup lines
        c.get("/healthz", headers={"X-Request-ID": "trace-abc-12345"})
        c.get("/does-not-exist", headers={"X-Request-ID": "trace-def-67890"})
    lines = [ln for ln in parse_log_lines(capsys.readouterr().out) if ln.get("event") == "request"]
    assert [ln["request_id"] for ln in lines] == ["trace-abc-12345", "trace-def-67890"]
    assert [ln["status"] for ln in lines] == [200, 404]


def test_request_id_not_leaked_between_requests(capsys: pytest.CaptureFixture[str]) -> None:
    with TestClient(create_app(make_settings())) as c:
        c.get("/healthz", headers={"X-Request-ID": "trace-abc-12345"})
        capsys.readouterr()
        c.get("/healthz")
    lines = [ln for ln in parse_log_lines(capsys.readouterr().out) if ln.get("event") == "request"]
    assert lines[0]["request_id"] != "trace-abc-12345"
