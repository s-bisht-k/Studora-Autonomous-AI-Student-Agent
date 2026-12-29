"""Migration status check for /readyz."""

from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

ALEMBIC_DIR = Path(__file__).resolve().parents[2] / "alembic"


def script_heads() -> set[str]:
    """Revision ids at the head of the migration scripts shipped with this build."""
    cfg = Config()
    cfg.set_main_option("script_location", str(ALEMBIC_DIR))
    return set(ScriptDirectory.from_config(cfg).get_heads())


async def migrations_at_head(conn: AsyncConnection) -> str:
    """Return ``ok`` when the database is at head, otherwise ``behind``.

    A database that was never migrated (no alembic_version table) is ``behind``.
    """
    has_table = await conn.scalar(text("SELECT to_regclass('alembic_version') IS NOT NULL"))
    if not has_table:
        return "behind"
    result = await conn.execute(text("SELECT version_num FROM alembic_version"))
    current = {row[0] for row in result}
    return "ok" if current == script_heads() else "behind"
