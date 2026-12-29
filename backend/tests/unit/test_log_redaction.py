from __future__ import annotations

import pytest
from app.core.logging import configure_logging, get_logger

from tests.conftest import parse_log_lines

SECRETS = ["hunter2", "eyJhbGciOi.payload.sig", "sk-live-123", "sess=abc123", "Bearer zzz"]


def test_sensitive_keys_are_redacted_at_any_depth(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    get_logger("t").info(
        "login",
        password="hunter2",
        access_token="eyJhbGciOi.payload.sig",
        API_KEY="sk-live-123",
        cookie="sess=abc123",
        headers={"Authorization": "Bearer zzz", "Accept": "json"},
        nested=[{"client_secret": "hunter2"}],
        username="visible-user",
    )
    out = capsys.readouterr().out
    for secret in SECRETS:
        assert secret not in out
    line = parse_log_lines(out)[0]
    assert line["password"] == "[REDACTED]"
    assert line["headers"]["Authorization"] == "[REDACTED]"
    assert line["headers"]["Accept"] == "json"
    assert line["nested"][0]["client_secret"] == "[REDACTED]"
    assert line["username"] == "visible-user"


def test_redaction_applies_to_error_log_context(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    get_logger("t").error("failed", refresh_token="hunter2")
    assert "hunter2" not in capsys.readouterr().out
