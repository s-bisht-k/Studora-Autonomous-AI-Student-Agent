"""Application settings, read from environment variables and validated at startup."""

from __future__ import annotations

import sys
from functools import lru_cache
from typing import Literal

from pydantic import Field, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["development", "test", "production"]

_WEAK_MARKERS = ("change-me", "changeme", "your-key-here", "set-from-official-docs", "secret123")
_MIN_SECRET_LENGTH = 32


class ConfigError(RuntimeError):
    """Raised when configuration is missing or unsafe. The message is safe to print."""


def _is_weak(value: str) -> bool:
    lowered = value.lower()
    return any(marker in lowered for marker in _WEAK_MARKERS)


class Settings(BaseSettings):
    """All configuration. Names match docs/REFERENCE.md section K6."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=True)

    ENVIRONMENT: Environment = "development"
    APP_SECRET_KEY: str = Field(min_length=16)
    JWT_ISSUER: str = "school-chatbot"
    JWT_AUDIENCE: str = "school-chatbot-api"
    ACCESS_TOKEN_MINUTES: int = Field(default=15, ge=1, le=60)
    REFRESH_TOKEN_DAYS: int = Field(default=7, ge=1, le=60)
    COOKIE_SECURE: bool = True
    CORS_ALLOWED_ORIGINS: str = "http://localhost:5173"
    SCHOOL_TZ: str = "Asia/Kolkata"
    LOG_LEVEL: str = "INFO"
    SEED_PASSWORD: str | None = None

    DATABASE_URL: str
    REPORT_DATABASE_URL: str | None = None
    DB_POOL_SIZE: int = Field(default=10, ge=1, le=100)
    DB_MAX_OVERFLOW: int = Field(default=5, ge=0, le=100)
    DB_POOL_TIMEOUT_SECONDS: int = Field(default=10, ge=1, le=120)
    DB_STATEMENT_TIMEOUT_MS: int = Field(default=8000, ge=100, le=120_000)

    RATE_LIMIT_LOGIN: str = "5/minute"
    RATE_LIMIT_EXPENSIVE: str = "30/minute"
    RATE_LIMIT_VOICE: str = "20/minute"
    # /metrics is disabled (404) unless this bearer token is set (Authorization: Bearer <token>).
    METRICS_TOKEN: str | None = None
    LOGIN_IP_LIMIT_PER_MINUTE: int = Field(default=30, ge=1, le=10_000)
    LOGIN_MAX_FAILURES: int = Field(default=5, ge=1, le=20)
    LOGIN_LOCKOUT_MINUTES: int = Field(default=15, ge=1, le=1440)
    PASSWORD_MIN_LENGTH: int = Field(default=12, ge=8, le=128)
    ARGON2_TIME_COST: int = Field(default=3, ge=1, le=10)
    ARGON2_MEMORY_KIB: int = Field(default=65536, ge=8, le=1_048_576)
    ARGON2_PARALLELISM: int = Field(default=4, ge=1, le=16)
    ACTOR_CACHE_SECONDS: int = Field(default=30, ge=0, le=60)
    MFA_ISSUER: str = "School Chatbot"
    MFA_REQUIRED_ROLES: str = ""
    SCHOOL_ADMIN_CAN_RECORD_PAYMENT: bool = False

    LLM_PROVIDER: Literal["gemini", "fake"] = "gemini"
    GEMINI_API_KEY: str = "your-key-here"
    GOOGLE_CLOUD_PROJECT: str = ""  # set => Vertex AI via Application Default Credentials
    GOOGLE_CLOUD_LOCATION: str = "global"
    LLM_MODEL_FAST: str = "set-from-official-docs"
    LLM_MODEL_STRONG: str = "set-from-official-docs"
    LLM_THINKING_LEVEL: Literal["", "minimal", "low", "medium", "high"] = "low"
    LLM_TIMEOUT_SECONDS: int = Field(default=30, ge=1, le=300)
    LLM_MAX_OUTPUT_TOKENS: int = Field(default=800, ge=1, le=8192)
    LLM_TEMPERATURE: float = Field(default=0.1, ge=0.0, le=2.0)
    LOG_LLM_PAYLOADS: bool = False
    VOICE_MAX_BYTES: int = Field(default=2_000_000, ge=1_000, le=10_000_000)  # one spoken request
    VOICE_MAX_SECONDS: int = Field(default=30, ge=1, le=120)

    MCP_BACKEND_MODE: Literal["inprocess", "http"] = "inprocess"
    MCP_BACKEND_URL: str = "http://localhost:8000/api/v1"
    MCP_TIMEOUT_SECONDS: float = Field(default=10.0, gt=0, le=60)
    MCP_MAX_ROWS_TO_LLM: int = Field(default=25, ge=1, le=100)
    AGENT_MAX_STEPS: int = Field(default=6, ge=1, le=20)
    AGENT_MAX_TOOL_CALLS: int = Field(default=8, ge=1, le=40)
    AGENT_TURN_DEADLINE_SECONDS: int = Field(default=45, ge=5, le=300)

    REPORT_STORAGE_DIR: str = "/var/app/reports"
    REPORT_TTL_HOURS: int = Field(default=24, ge=1)
    REPORT_SYNC_MAX_ROWS: int = Field(default=5000, ge=1)
    REPORT_SYNC_TIMEOUT_SECONDS: int = Field(default=10, ge=1)
    REPORT_MAX_ROWS: int = Field(default=200_000, ge=1)
    REPORT_MAX_FILE_MB: int = Field(default=50, ge=1)
    REPORT_DEDUPE_MINUTES: int = Field(default=10, ge=0)
    REPORT_QUERY_TIMEOUT_SECONDS: int = Field(default=120, ge=5, le=900)
    REPORT_STALE_SECONDS: int = Field(
        default=90, ge=5
    )  # a PROCESSING job without a heartbeat this long is reclaimed
    REPORT_HEARTBEAT_SECONDS: float = Field(default=10.0, gt=0)
    REPORT_MAX_ATTEMPTS: int = Field(default=3, ge=1, le=10)  # first try + 2 retries
    REPORT_POLL_SECONDS: float = Field(default=1.0, gt=0)
    REPORT_CLEANUP_MINUTES: int = Field(default=10, ge=1)
    REPORT_CHUNK_ROWS: int = Field(default=2000, ge=100, le=20000)

    CHAT_RETENTION_DAYS: int = Field(default=90, ge=1)
    PENDING_ACTION_TTL_MINUTES: int = Field(default=10, ge=1)
    RESULT_SET_TTL_MINUTES: int = Field(default=120, ge=1)
    TEACHER_ATTENDANCE_EDIT_DAYS: int = Field(default=2, ge=0)

    @property
    def cors_origins(self) -> list[str]:
        """CORS allow-list as a list (comma separated in the environment)."""
        return [o.strip() for o in self.CORS_ALLOWED_ORIGINS.split(",") if o.strip()]

    @property
    def mfa_required_roles(self) -> list[str]:
        """Roles that must use MFA (comma separated in the environment)."""
        return [r.strip() for r in self.MFA_REQUIRED_ROLES.split(",") if r.strip()]

    @model_validator(mode="after")
    def _reject_unsafe_production(self) -> Settings:
        if self.ENVIRONMENT != "production":
            return self
        problems: list[str] = []
        if len(self.APP_SECRET_KEY) < _MIN_SECRET_LENGTH or _is_weak(self.APP_SECRET_KEY):
            problems.append(
                f"APP_SECRET_KEY must be at least {_MIN_SECRET_LENGTH} characters "
                "and not a placeholder"
            )
        if _is_weak(self.DATABASE_URL):
            problems.append("DATABASE_URL still contains a placeholder password")
        if self.REPORT_DATABASE_URL and _is_weak(self.REPORT_DATABASE_URL):
            problems.append("REPORT_DATABASE_URL still contains a placeholder password")
        if not self.COOKIE_SECURE:
            problems.append("COOKIE_SECURE must be true")
        if (
            self.LLM_PROVIDER == "gemini"
            and not self.GOOGLE_CLOUD_PROJECT.strip()
            and _is_weak(self.GEMINI_API_KEY)
        ):
            problems.append("GEMINI_API_KEY is still a placeholder (or set GOOGLE_CLOUD_PROJECT)")
        if self.LOG_LLM_PAYLOADS:
            problems.append("LOG_LLM_PAYLOADS must be false")
        if self.METRICS_TOKEN is not None and (
            len(self.METRICS_TOKEN) < 24 or _is_weak(self.METRICS_TOKEN)
        ):
            problems.append("METRICS_TOKEN must be at least 24 characters and not a placeholder")
        if any(o == "*" or o.startswith("http://localhost") for o in self.cors_origins):
            problems.append("CORS_ALLOWED_ORIGINS must list real https origins, not * or localhost")
        if problems:
            raise ValueError("; ".join(problems))
        return self


def load_settings() -> Settings:
    """Build Settings, turning validation errors into one readable ConfigError."""
    try:
        return Settings()
    except ValidationError as exc:
        lines = []
        for err in exc.errors():
            where = ".".join(str(p) for p in err["loc"]) or "settings"
            lines.append(f"  - {where}: {err['msg']}")
        raise ConfigError("Invalid configuration:\n" + "\n".join(lines)) from None


@lru_cache
def get_settings() -> Settings:
    """Cached settings accessor for FastAPI dependencies."""
    return load_settings()


def fail_fast() -> Settings:
    """Load settings or exit the process with a clear message (used at startup)."""
    try:
        return get_settings()
    except ConfigError as exc:
        sys.stderr.write(f"{exc}\n")
        raise SystemExit(2) from None
