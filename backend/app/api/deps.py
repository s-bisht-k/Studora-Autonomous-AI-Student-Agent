"""Request-scoped dependencies: current actor, permission checks, rate limits (INV-2, INV-8)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.core.permissions import (
    MARKER_ATTR,
    Actor,
    ForbiddenError,
    Permission,
    PermissionMarker,
    route_is_declared,
)
from app.core.ratelimit import RateLimiter
from app.core.security import PasswordService, TokenError, decode_access_token
from app.db.session import get_session
from app.repositories import identity as repo
from app.services.auth import ActorCache, AuthService, build_actor, invalid_session
from app.services.users import UserService

SessionDep = Annotated[AsyncSession, Depends(get_session)]
CSRF_HEADER = "X-CSRF-Protection"


def get_settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_auth_service(request: Request) -> AuthService:
    service: AuthService = request.app.state.auth_service
    return service


def get_user_service(request: Request) -> UserService:
    service: UserService = request.app.state.user_service
    return service


def get_limiter(request: Request) -> RateLimiter:
    limiter: RateLimiter = request.app.state.limiter
    return limiter


def get_passwords(request: Request) -> PasswordService:
    passwords: PasswordService = request.app.state.passwords
    return passwords


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


async def enforce_declared_permission(request: Request) -> None:
    """App-wide guard: a route that declares no permission and is not public is rejected."""
    route = request.scope.get("route")
    if route is None or not route_is_declared(route, request.method):
        raise AppError("ROUTE_NOT_REGISTERED", "This endpoint has no permission policy.", 403)


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise AppError("UNAUTHENTICATED", "Authentication is required.", 401)
    return token.strip()


# Documentation only: registers the "Authorize" button in /docs and the lock icon on protected
# routes. auto_error=False so our own envelope (UNAUTHENTICATED) is still what clients receive;
# the actual token check stays in _bearer()/decode_access_token below.
bearer_scheme = HTTPBearer(
    auto_error=False, description="Access token from POST /api/v1/auth/login"
)


async def get_current_actor(
    request: Request,
    session: SessionDep,
    _docs_scheme: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)] = None,
) -> Actor:
    """Validate the bearer token, confirm the user is still active, and build the Actor."""
    settings: Settings = request.app.state.settings
    cache: ActorCache = request.app.state.actor_cache
    try:
        claims = decode_access_token(settings, _bearer(request))
    except TokenError:
        raise AppError("UNAUTHENTICATED", "Authentication is required.", 401) from None
    actor = cache.get(claims.user_id)
    if actor is None:
        user = await repo.get_user(session, claims.user_id)
        if user is None or not user.is_active:
            raise invalid_session()
        actor = await build_actor(session, user, settings)  # DB role beats the token claim
        cache.put(actor)
    return replace(actor, mfa_pending=claims.mfa_pending)


ActorDep = Annotated[Actor, Depends(get_current_actor)]


def require(
    *permissions: Permission, any_of: bool = False, allow_mfa_pending: bool = False
) -> Callable[..., Awaitable[Actor]]:
    """Declare what a route needs. With no permissions it means 'any authenticated user'."""

    async def dependency(actor: ActorDep) -> Actor:
        if actor.mfa_pending and not allow_mfa_pending:
            raise AppError("MFA_ENROLLMENT_REQUIRED", "Complete MFA enrollment first.", 403)
        if permissions:
            held = [actor.has(p) for p in permissions]
            if not (any(held) if any_of else all(held)):
                raise ForbiddenError
        return actor

    setattr(dependency, MARKER_ATTR, PermissionMarker(permissions, any_of, allow_mfa_pending))
    return dependency


def per_user_limit(spec_setting: str = "RATE_LIMIT_EXPENSIVE") -> Callable[..., Awaitable[None]]:
    """Dependency factory: limit one authenticated user (for chat/report endpoints later)."""

    async def dependency(request: Request, actor: ActorDep) -> None:
        settings: Settings = request.app.state.settings
        limiter: RateLimiter = request.app.state.limiter
        limiter.hit(f"user:{actor.user_id}:{spec_setting}", getattr(settings, spec_setting))

    return dependency


def require_csrf_header(request: Request) -> None:
    """Cookie-authenticated POSTs must carry a custom header a cross-site form cannot send."""
    if request.headers.get(CSRF_HEADER) != "1":
        raise AppError("CSRF_REJECTED", "Missing CSRF protection header.", 403)
