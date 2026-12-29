"""Wiring shared by the API process and the worker: the read-only engine and the file store."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings
from app.reports.storage import FileStore, LocalFileStore


def report_factory(
    settings: Settings, main_factory: async_sessionmaker[AsyncSession]
) -> tuple[async_sessionmaker[AsyncSession], AsyncEngine | None]:
    """Sessions for report queries.

    With ``REPORT_DATABASE_URL`` the queries run as the dedicated read-only database role (a second
    pool). Without it (development, tests) the main pool is reused, and ``read_only_session`` still
    makes every report transaction READ ONLY, so a bug cannot write.
    """
    if not settings.REPORT_DATABASE_URL:
        return main_factory, None
    engine = create_async_engine(
        settings.REPORT_DATABASE_URL,
        pool_size=max(2, settings.DB_POOL_SIZE // 2),
        pool_pre_ping=True,
        connect_args={
            "server_settings": {
                "jit": "off",
                "plan_cache_mode": "force_custom_plan",
                "default_transaction_read_only": "on",
            },
            "timeout": settings.DB_POOL_TIMEOUT_SECONDS,
        },
    )
    return async_sessionmaker(engine, expire_on_commit=False), engine


def make_store(settings: Settings) -> FileStore:
    return LocalFileStore(settings.REPORT_STORAGE_DIR)
