"""Auth request/response schemas. Unknown fields are rejected (extra='forbid')."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class LoginRequest(StrictModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=256)
    mfa_code: str | None = Field(default=None, min_length=6, max_length=20)

    @field_validator("email")
    @classmethod
    def _lower(cls, value: str) -> str:
        return value.lower()


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105 - OAuth token type label, not a secret
    expires_in: int
    mfa_enrollment_required: bool = False


class MeResponse(BaseModel):
    id: uuid.UUID
    email: str
    name: str
    role: str
    permissions: list[str]
    assigned_class_ids: list[uuid.UUID]
    mfa_enabled: bool
    mfa_pending: bool


class MfaEnrollResponse(BaseModel):
    secret: str
    otpauth_uri: str


class MfaVerifyRequest(StrictModel):
    code: str = Field(min_length=6, max_length=10)


class MfaVerifyResponse(BaseModel):
    recovery_codes: list[str]
    access_token: str | None = None
    token_type: str = "bearer"  # noqa: S105
    expires_in: int | None = None
