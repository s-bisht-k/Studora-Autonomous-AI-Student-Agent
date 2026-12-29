"""Async engine and session factory. The engine is created lazily: no connection at import."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi import Request
from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings
from app.core.metrics import METRICS


def create_engine(settings: Settings) -> AsyncEngine:
    """Create the pooled async engine with a per-connection statement timeout."""
    engine = create_async_engine(
        settings.DATABASE_URL,
        pool_size=settings.DB_POOL_SIZE,
        max_overflow=settings.DB_MAX_OVERFLOW,
        pool_timeout=settings.DB_POOL_TIMEOUT_SECONDS,
        pool_pre_ping=True,
        connect_args={
            "server_settings": {
                "statement_timeout": str(settings.DB_STATEMENT_TIMEOUT_MS),
                # Phase 5 (D-44): JIT spent ~700 ms compiling a 1.3 s query; OLTP queries do not
                # benefit. A generic plan for the NULL-tolerant filters took > 8 s after the 5th
                # execution of the same prepared statement, so always plan with the real values.
                "jit": "off",
                "plan_cache_mode": "force_custom_plan",
            },
            "timeout": settings.DB_POOL_TIMEOUT_SECONDS,
        },
    )
    _instrument(engine)
    return engine


def _instrument(engine: AsyncEngine) -> None:
    """Per-statement count and duration (no statement text or parameters are ever recorded)."""

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _before(
        conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, many: bool
    ) -> None:
        conn.info["_q_start"] = time.perf_counter()

    @event.listens_for(engine.sync_engine, "after_cursor_execute")
    def _after(
        conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, many: bool
    ) -> None:
        start = conn.info.pop("_q_start", None)
        METRICS.inc("db_queries_total")
        if start is not None:
            METRICS.observe("db_query_duration_seconds", time.perf_counter() - start)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Session factory bound to the engine."""
    return async_sessionmaker(engine, expire_on_commit=False)


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding one session per request."""
    factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    async with factory() as session:
        yield session
