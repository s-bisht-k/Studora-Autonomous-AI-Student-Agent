"""FastAPI application factory."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.agent.providers.base import LLMProvider
from app.agent.runtime import ChatRuntime
from app.api.deps import enforce_declared_permission
from app.api.health import router as health_router
from app.api.v1.auth import router as auth_router
from app.api.v1.chat import router as chat_router
from app.api.v1.core import router as core_router
from app.api.v1.reports import router as reports_router
from app.api.v1.users import router as users_router
from app.core.config import Settings, fail_fast
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging, get_logger
from app.core.middleware import RequestContextMiddleware
from app.core.ratelimit import RateLimiter
from app.core.security import PasswordService
from app.db.session import create_engine, create_session_factory
from app.reports.runtime import report_factory
from app.services.auth import ActorCache, AuthService
from app.services.dashboard import DashboardCache
from app.services.users import UserService


async def _retention_loop(app: FastAPI, cfg: Settings) -> None:
    """Retention (OPS-05): hourly, first run after a minute. See app.services.retention."""
    from app.services.retention import purge

    await asyncio.sleep(60)
    while True:
        try:
            removed = await purge(app.state.session_factory, cfg)
            get_logger("app.retention").info("retention", removed=removed)
        except Exception:
            get_logger("app.retention").error("retention_failed", exc_info=True)
        await asyncio.sleep(3600)


def create_app(
    settings: Settings | None = None, llm_provider: LLMProvider | None = None
) -> FastAPI:
    """Build the app. Tests pass settings (and a provider); production reads the environment."""
    cfg = settings or fail_fast()
    configure_logging(cfg.LOG_LEVEL)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(cfg)
        app.state.engine = engine
        app.state.session_factory = create_session_factory(engine)
        app.state.report_session_factory, report_engine = report_factory(
            cfg, app.state.session_factory
        )
        runtime = await ChatRuntime.start(app, cfg, llm_provider)
        app.state.chat_runtime = runtime
        cleanup = asyncio.create_task(_retention_loop(app, cfg), name="chat-retention")
        get_logger("app.lifespan").info("startup", environment=cfg.ENVIRONMENT)
        try:
            yield
        finally:
            cleanup.cancel()
            await asyncio.gather(cleanup, return_exceptions=True)
            await runtime.stop()
            await engine.dispose()
            if report_engine is not None:
                await report_engine.dispose()
            get_logger("app.lifespan").info("shutdown")

    app = FastAPI(
        title="School Management MCP Chatbot",
        version="0.1.0",
        lifespan=lifespan,
        dependencies=[Depends(enforce_declared_permission)],
        docs_url=None if cfg.ENVIRONMENT == "production" else "/docs",
        redoc_url=None,
        openapi_url=None if cfg.ENVIRONMENT == "production" else "/openapi.json",
    )
    app.state.settings = cfg
    passwords = PasswordService(cfg)
    app.state.passwords = passwords
    app.state.limiter = RateLimiter()
    app.state.dashboard_cache = DashboardCache()
    app.state.actor_cache = ActorCache(cfg.ACTOR_CACHE_SECONDS)
    app.state.auth_service = AuthService(cfg, passwords)
    app.state.user_service = UserService(cfg, passwords, app.state.actor_cache)
    register_error_handlers(app)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID", "Idempotency-Key"],
        expose_headers=["X-Request-ID"],
    )
    # Added last = outermost, so request-id and logging wrap everything including CORS.
    app.add_middleware(RequestContextMiddleware)
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(users_router)
    app.include_router(core_router)
    app.include_router(chat_router)
    app.include_router(reports_router)
    return app
