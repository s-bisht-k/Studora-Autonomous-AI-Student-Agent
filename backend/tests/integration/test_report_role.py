"""The reporting database role is read-only and limited to report tables/views."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from tests.conftest import run_module

pytestmark = pytest.mark.integration
REPORT_PASSWORD = "report-ro-test-password"


@pytest.fixture
def report_url(migrated_db_url: str) -> str:
    url = make_url(migrated_db_url).set(username="report_ro", password=REPORT_PASSWORD)
    result = run_module(
        "scripts.setup_roles",
        database_url=migrated_db_url,
        REPORT_DATABASE_URL=url.render_as_string(hide_password=False),
    )
    assert result.returncode == 0, result.stderr
    return url.render_as_string(hide_password=False)


async def _try(url: str, sql: str) -> None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(sql))
    finally:
        await engine.dispose()


async def test_report_role_can_read_report_tables_and_views(report_url: str) -> None:
    for relation in (
        "students",
        "attendance_records",
        "payments",
        "v_invoice_balance",
        "school_settings",
    ):
        await _try(report_url, f"SELECT count(*) FROM {relation}")


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO fee_types (name) VALUES ('X')",
        "UPDATE students SET full_name = 'x'",
        "DELETE FROM payments",
        "TRUNCATE students",
        "DROP TABLE students",
        "CREATE TABLE evil (id int)",
        "SELECT * FROM users",
        "SELECT * FROM refresh_tokens",
        "SELECT * FROM audit_logs",
        "SELECT * FROM chat_messages",
        "SELECT * FROM pending_actions",
    ],
)
async def test_report_role_cannot_write_or_read_sensitive_tables(report_url: str, sql: str) -> None:
    with pytest.raises(ProgrammingError, match="permission denied|must be owner"):
        await _try(report_url, sql)


async def test_setup_roles_is_idempotent(migrated_db_url: str, report_url: str) -> None:
    again = run_module(
        "scripts.setup_roles", database_url=migrated_db_url, REPORT_DATABASE_URL=report_url
    )
    assert again.returncode == 0
    await _try(report_url, "SELECT 1")
