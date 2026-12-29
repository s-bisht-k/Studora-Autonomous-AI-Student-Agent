from __future__ import annotations

import pytest
from app.db.base import Base
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from tests.conftest import alembic

pytestmark = pytest.mark.integration

VIEWS = {"v_invoice_balance", "v_student_fee_summary"}


async def _names(url: str, sql: str) -> set[str]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as c:
            return {row[0] for row in await c.execute(text(sql))}
    finally:
        await engine.dispose()


async def _tables(url: str) -> set[str]:
    return await _names(url, "SELECT tablename FROM pg_tables WHERE schemaname='public'")


async def test_upgrade_from_empty_database_creates_everything(empty_db_url: str) -> None:
    result = alembic("upgrade", "head", database_url=empty_db_url)
    assert result.returncode == 0, result.stderr
    tables = await _tables(empty_db_url)
    assert set(Base.metadata.tables) <= tables
    assert len(Base.metadata.tables) == 27
    assert VIEWS <= await _names(
        empty_db_url, "SELECT viewname FROM pg_views WHERE schemaname='public'"
    )
    assert {"citext", "pg_trgm"} <= await _names(empty_db_url, "SELECT extname FROM pg_extension")
    assert "school_today" in await _names(empty_db_url, "SELECT proname FROM pg_proc")


async def _columns(url: str, table: str) -> set[str]:
    return await _names(
        url,
        f"SELECT column_name FROM information_schema.columns WHERE table_name='{table}'",
    )


async def test_latest_revision_downgrades_and_upgrades_cleanly(empty_db_url: str) -> None:
    """0004 adds chat_sessions.state; undoing only it must keep everything else."""
    assert alembic("upgrade", "head", database_url=empty_db_url).returncode == 0
    assert "state" in await _columns(empty_db_url, "chat_sessions")
    down = alembic("downgrade", "-1", database_url=empty_db_url)
    assert down.returncode == 0, down.stderr
    assert "state" not in await _columns(empty_db_url, "chat_sessions")
    assert "mfa_recovery_hashes" in await _columns(empty_db_url, "users")  # 0003 untouched
    up = alembic("upgrade", "head", database_url=empty_db_url)
    assert up.returncode == 0, up.stderr
    assert "state" in await _columns(empty_db_url, "chat_sessions")


async def test_mfa_revision_downgrades_and_upgrades_cleanly(empty_db_url: str) -> None:
    """0003 adds users.mfa_recovery_hashes."""
    assert alembic("upgrade", "head", database_url=empty_db_url).returncode == 0
    down = alembic("downgrade", "0002", database_url=empty_db_url)
    assert down.returncode == 0, down.stderr
    assert "mfa_recovery_hashes" not in await _columns(empty_db_url, "users")
    assert VIEWS <= await _names(empty_db_url, "SELECT viewname FROM pg_views")  # 0002 untouched
    up = alembic("upgrade", "head", database_url=empty_db_url)
    assert up.returncode == 0, up.stderr
    assert "mfa_recovery_hashes" in await _columns(empty_db_url, "users")


async def test_views_revision_downgrades_and_upgrades_cleanly(empty_db_url: str) -> None:
    assert alembic("upgrade", "head", database_url=empty_db_url).returncode == 0
    down = alembic("downgrade", "0001", database_url=empty_db_url)
    assert down.returncode == 0, down.stderr
    assert not VIEWS & await _names(empty_db_url, "SELECT viewname FROM pg_views")
    assert "students" in await _tables(empty_db_url)  # only 0002+0003 were undone
    up = alembic("upgrade", "head", database_url=empty_db_url)
    assert up.returncode == 0, up.stderr
    assert VIEWS <= await _names(empty_db_url, "SELECT viewname FROM pg_views")


async def test_full_downgrade_leaves_no_application_tables_then_upgrades_again(
    empty_db_url: str,
) -> None:
    assert alembic("upgrade", "head", database_url=empty_db_url).returncode == 0
    assert alembic("downgrade", "base", database_url=empty_db_url).returncode == 0
    assert await _tables(empty_db_url) <= {"alembic_version"}
    assert alembic("upgrade", "head", database_url=empty_db_url).returncode == 0
    assert set(Base.metadata.tables) <= await _tables(empty_db_url)


def test_no_drift_between_models_and_migrations(migrated_db_url: str) -> None:
    result = alembic("check", database_url=migrated_db_url)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "No new upgrade operations detected" in result.stdout + result.stderr


async def test_single_default_settings_row_exists(migrated_db_url: str) -> None:
    engine = create_async_engine(migrated_db_url, poolclass=NullPool)
    try:
        async with engine.connect() as c:
            row = (await c.execute(text("SELECT * FROM school_settings"))).one()
    finally:
        await engine.dispose()
    assert row.id == 1
    assert str(row.late_weight) == "1.000"
    assert row.excused_counts_in_denominator is False
    assert row.teacher_attendance_edit_days == 2
    assert row.timezone == "Asia/Kolkata"
