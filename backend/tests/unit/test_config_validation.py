from __future__ import annotations

from pathlib import Path

import pytest
from app.core.config import ConfigError, fail_fast, get_settings, load_settings

GOOD_PROD = {
    "ENVIRONMENT": "production",
    "APP_SECRET_KEY": "k9Qz2vXp7LmN4rTa8WcY1uBd6HgJ3sEf5oIq0AzP",  # gitleaks:allow (test fixture)
    "DATABASE_URL": "postgresql+asyncpg://app:Zx81hQ7mPq2@db:5432/school",
    "COOKIE_SECURE": "true",
    "GEMINI_API_KEY": "AIzaSyExampleExampleExampleExample1234",
    "CORS_ALLOWED_ORIGINS": "https://school.example.org",
}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No inherited env and no .env file in the working directory."""
    monkeypatch.chdir(tmp_path)
    for key in [*GOOD_PROD, "ACCESS_TOKEN_MINUTES", "LOG_LLM_PAYLOADS", "LLM_PROVIDER"]:
        monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()


def _set(monkeypatch: pytest.MonkeyPatch, **values: str) -> None:
    for k, v in values.items():
        monkeypatch.setenv(k, v)


def test_missing_required_variables_names_each_one(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ConfigError) as exc:
        load_settings()
    message = str(exc.value)
    assert "APP_SECRET_KEY" in message
    assert "DATABASE_URL" in message


def test_invalid_value_is_rejected_with_field_name(monkeypatch: pytest.MonkeyPatch) -> None:
    _set(
        monkeypatch,
        APP_SECRET_KEY="x" * 20,
        DATABASE_URL="postgresql+asyncpg://u:p@h/d",
        ACCESS_TOKEN_MINUTES="9999",
    )
    with pytest.raises(ConfigError, match="ACCESS_TOKEN_MINUTES"):
        load_settings()


def test_development_accepts_placeholder_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    _set(
        monkeypatch,
        APP_SECRET_KEY="change-me-min-32-chars-change-me!!",
        DATABASE_URL="postgresql+asyncpg://app:change-me@localhost/school",
    )
    assert load_settings().ENVIRONMENT == "development"


def test_production_accepts_strong_config(monkeypatch: pytest.MonkeyPatch) -> None:
    _set(monkeypatch, **GOOD_PROD)
    assert load_settings().ENVIRONMENT == "production"


@pytest.mark.parametrize(
    ("override", "expected"),
    [
        ({"APP_SECRET_KEY": "change-me-min-32-chars-change-me!!"}, "APP_SECRET_KEY"),
        ({"APP_SECRET_KEY": "short-but-random-1234"}, "APP_SECRET_KEY"),
        ({"DATABASE_URL": "postgresql+asyncpg://app:change-me@db:5432/school"}, "DATABASE_URL"),
        ({"COOKIE_SECURE": "false"}, "COOKIE_SECURE"),
        ({"GEMINI_API_KEY": "your-key-here"}, "GEMINI_API_KEY"),
        ({"LOG_LLM_PAYLOADS": "true"}, "LOG_LLM_PAYLOADS"),
        ({"CORS_ALLOWED_ORIGINS": "*"}, "CORS_ALLOWED_ORIGINS"),
        ({"CORS_ALLOWED_ORIGINS": "http://localhost:5173"}, "CORS_ALLOWED_ORIGINS"),
    ],
)
def test_production_rejects_weak_or_default_values(
    monkeypatch: pytest.MonkeyPatch, override: dict[str, str], expected: str
) -> None:
    _set(monkeypatch, **{**GOOD_PROD, **override})
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert expected in str(exc.value)


def test_production_with_fake_provider_does_not_need_gemini_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set(monkeypatch, **{**GOOD_PROD, "GEMINI_API_KEY": "your-key-here", "LLM_PROVIDER": "fake"})
    assert load_settings().LLM_PROVIDER == "fake"


def test_production_with_vertex_project_does_not_need_gemini_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set(
        monkeypatch,
        **{**GOOD_PROD, "GEMINI_API_KEY": "your-key-here", "GOOGLE_CLOUD_PROJECT": "my-project"},
    )
    assert load_settings().GOOGLE_CLOUD_PROJECT == "my-project"


def test_error_message_never_echoes_secret_values(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "super-private-value-abcdefghij"
    _set(
        monkeypatch,
        APP_SECRET_KEY=secret,
        DATABASE_URL="postgresql+asyncpg://u:p@h/d",
        ACCESS_TOKEN_MINUTES="not-a-number",
    )
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert secret not in str(exc.value)


def test_fail_fast_exits_with_code_2_and_clear_message(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        fail_fast()
    assert exc.value.code == 2
    assert "Invalid configuration" in capsys.readouterr().err


def test_list_helpers_split_comma_values(monkeypatch: pytest.MonkeyPatch) -> None:
    _set(
        monkeypatch,
        APP_SECRET_KEY="x" * 20,
        DATABASE_URL="postgresql+asyncpg://u:p@h/d",
        CORS_ALLOWED_ORIGINS="https://a.example, https://b.example",
        MFA_REQUIRED_ROLES="SUPER_ADMIN,ACCOUNTANT",
    )
    s = load_settings()
    assert s.cors_origins == ["https://a.example", "https://b.example"]
    assert s.mfa_required_roles == ["SUPER_ADMIN", "ACCOUNTANT"]


def test_production_rejects_a_weak_metrics_token(monkeypatch: pytest.MonkeyPatch) -> None:
    _set(monkeypatch, **GOOD_PROD, METRICS_TOKEN="short")
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "METRICS_TOKEN" in str(exc.value)
    get_settings.cache_clear()
    _set(monkeypatch, METRICS_TOKEN="q8Zr5LmT2vXp9WcY4uBd7HgJ1sEf")
    assert load_settings().METRICS_TOKEN
