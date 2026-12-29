"""OPS-03: a report query that runs too long is cancelled by the database, and writes are impossible."""

from __future__ import annotations

import time

import pytest
from app.db.session import create_engine
from app.reports.generation import read_only_session
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

from tests.conftest import make_settings


async def test_report_session_cancels_a_slow_query_and_cannot_write(seeded_db_url: str) -> None:
    engine = create_engine(make_settings(DATABASE_URL=seeded_db_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        started = time.perf_counter()
        async with read_only_session(factory, timeout_seconds=1) as session:
            with pytest.raises(DBAPIError) as exc:
                await session.execute(text("SELECT pg_sleep(5)"))
        assert getattr(exc.value.orig, "sqlstate", None) == "57014", (
            "query_canceled (statement_timeout)"
        )
        assert time.perf_counter() - started < 4, "cancelled near the 1 s limit, not after 5 s"
        async with read_only_session(factory, timeout_seconds=5) as session:
            with pytest.raises(DBAPIError):
                await session.execute(text("CREATE TEMP TABLE t_should_fail (x int)"))
    finally:
        await engine.dispose()
