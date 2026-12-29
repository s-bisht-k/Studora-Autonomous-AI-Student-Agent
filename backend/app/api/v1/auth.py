"""Auth endpoints. Prefix /api/v1/auth (cookie path is scoped to the same prefix)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response

from app.api.deps import (
    SessionDep,
    client_ip,
    get_auth_service,
    get_limiter,
    get_settings_dep,
    require,
    require_csrf_header,
)
from app.core.config import Settings
from app.core.errors import AppError
from app.core.permissions import Actor
from app.schemas.auth import (
    LoginRequest,
    MeResponse,
    MfaEnrollResponse,
    MfaVerifyRequest,
    MfaVerifyResponse,
    TokenResponse,
)
from app.services.auth import AuthService, SessionTokens

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
COOKIE_NAME = "refresh_token"
COOKIE_PATH = "/api/v1/auth"


def _set_cookie(response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=settings.REFRESH_TOKEN_DAYS * 86400,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="strict",
        path=COOKIE_PATH,
    )


def _clear_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        COOKIE_NAME,
        path=COOKIE_PATH,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="strict",
    )


def _token_response(tokens: SessionTokens) -> TokenResponse:
    return TokenResponse(
        access_token=tokens.access_token,
        expires_in=tokens.expires_in,
        mfa_enrollment_required=tokens.mfa_enrollment_required,
    )


@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    session: SessionDep,
    service: AuthService = Depends(get_auth_service),
    settings: Settings = Depends(get_settings_dep),
) -> TokenResponse:
    ip = client_ip(request)
    # Throttle by IP+username (and by IP alone, so one address cannot spray many usernames).
    limiter = get_limiter(request)
    limiter.hit(f"login:{ip}:{body.email}", settings.RATE_LIMIT_LOGIN)
    limiter.hit(f"login-ip:{ip}", f"{settings.LOGIN_IP_LIMIT_PER_MINUTE}/minute")
    tokens = await service.login(
        session,
        email=body.email,
        password=body.password,
        mfa_code=body.mfa_code,
        ip=ip,
        user_agent=request.headers.get("user-agent"),
    )
    if tokens.refresh_token:
        _set_cookie(response, settings, tokens.refresh_token)
    response.headers["Cache-Control"] = "no-store"
    return _token_response(tokens)


@router.post("/refresh", response_model=TokenResponse, dependencies=[Depends(require_csrf_header)])
async def refresh(
    request: Request,
    response: Response,
    session: SessionDep,
    service: AuthService = Depends(get_auth_service),
    settings: Settings = Depends(get_settings_dep),
) -> TokenResponse:
    get_limiter(request).hit(f"refresh-ip:{client_ip(request)}", "30/minute")
    tokens = await service.refresh(
        session,
        raw_token=request.cookies.get(COOKIE_NAME),
        user_agent=request.headers.get("user-agent"),
        ip=client_ip(request),
    )
    if not tokens.refresh_token:  # cannot happen for a non-pending session; fail closed
        raise AppError("INVALID_SESSION", "Your session is invalid. Please log in again.", 401)
    _set_cookie(response, settings, tokens.refresh_token)
    response.headers["Cache-Control"] = "no-store"
    return _token_response(tokens)


@router.post(
    "/logout",
    status_code=204,
    dependencies=[Depends(require_csrf_header)],
)
async def logout(
    request: Request,
    session: SessionDep,
    actor: Actor = Depends(require(allow_mfa_pending=True)),
    service: AuthService = Depends(get_auth_service),
    settings: Settings = Depends(get_settings_dep),
) -> Response:
    await service.logout(
        session, actor, raw_token=request.cookies.get(COOKIE_NAME), ip=client_ip(request)
    )
    response = Response(status_code=204)
    _clear_cookie(response, settings)
    return response


@router.get("/me", response_model=MeResponse)
async def me(
    session: SessionDep,
    actor: Actor = Depends(require(allow_mfa_pending=True)),
    service: AuthService = Depends(get_auth_service),
) -> MeResponse:
    name, mfa_enabled = await service.profile(session, actor)
    return MeResponse(
        id=actor.user_id,
        email=actor.email,
        name=name,
        role=actor.role.value,
        permissions=sorted(p.value for p in actor.permissions) if not actor.mfa_pending else [],
        assigned_class_ids=sorted(actor.assigned_class_ids),
        mfa_enabled=mfa_enabled,
        mfa_pending=actor.mfa_pending,
    )


@router.post("/mfa/enroll", response_model=MfaEnrollResponse)
async def mfa_enroll(
    session: SessionDep,
    actor: Actor = Depends(require(allow_mfa_pending=True)),
    service: AuthService = Depends(get_auth_service),
) -> MfaEnrollResponse:
    secret, uri = await service.mfa_enroll(session, actor)
    return MfaEnrollResponse(secret=secret, otpauth_uri=uri)


@router.post("/mfa/verify", response_model=MfaVerifyResponse)
async def mfa_verify(
    body: MfaVerifyRequest,
    request: Request,
    response: Response,
    session: SessionDep,
    actor: Actor = Depends(require(allow_mfa_pending=True)),
    service: AuthService = Depends(get_auth_service),
    settings: Settings = Depends(get_settings_dep),
) -> MfaVerifyResponse:
    get_limiter(request).hit(f"mfa-verify:{actor.user_id}", settings.RATE_LIMIT_LOGIN)
    codes, tokens = await service.mfa_verify(
        session, actor, code=body.code, user_agent=request.headers.get("user-agent")
    )
    response.headers["Cache-Control"] = "no-store"
    if tokens and tokens.refresh_token:
        _set_cookie(response, settings, tokens.refresh_token)
        return MfaVerifyResponse(
            recovery_codes=codes, access_token=tokens.access_token, expires_in=tokens.expires_in
        )
    return MfaVerifyResponse(recovery_codes=codes)
