"""Create/refresh the read-only reporting role (REPORT_DATABASE_URL). Idempotent.

Run after migrations (``make migrate`` does). The role can SELECT only the tables and views
that report templates need: never users, refresh tokens, audit logs, chat or pending actions.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

REPORT_TABLES = (
    "school_settings",
    "school_holidays",
    "academic_years",
    "classes",
    "students",
    "enrollments",
    "parents",
    "student_parents",
    "attendance_sessions",
    "attendance_records",
    "fee_types",
    "fee_structures",
    "invoices",
    "invoice_lines",
    "payments",
    "refunds",
    "v_invoice_balance",
    "v_student_fee_summary",
)
_ROLE_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


async def setup(database_url: str, report_url: str) -> str:
    """Create the role and grants. Returns the role name."""
    report = make_url(report_url)
    role, password = report.username, report.password
    if not role or not password or not _ROLE_NAME.match(role):
        raise SystemExit("REPORT_DATABASE_URL needs a lowercase user name and a password.")
    db_name = make_url(database_url).database
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            # format(%I / %L) quotes the identifier and literal on the server side.
            exists = await conn.scalar(
                text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}
            )
            verb = "ALTER" if exists else "CREATE"
            stmt = await conn.scalar(
                text("SELECT format(:tpl, CAST(:r AS text), CAST(:p AS text))"),
                {
                    "tpl": f"{verb} ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD %L",
                    "r": role,
                    "p": password,
                },
            )
            await conn.execute(text(str(stmt)))
            grants = [
                f'GRANT CONNECT ON DATABASE "{db_name}" TO "{role}"',
                f'GRANT USAGE ON SCHEMA public TO "{role}"',
                f'REVOKE ALL ON ALL TABLES IN SCHEMA public FROM "{role}"',
                *(f'GRANT SELECT ON "{t}" TO "{role}"' for t in REPORT_TABLES),
            ]
            for g in grants:
                await conn.execute(text(g))
    finally:
        await engine.dispose()
    return role


def main() -> None:
    """CLI entry: reads DATABASE_URL and REPORT_DATABASE_URL from the environment."""
    database_url = os.environ.get("DATABASE_URL", "")
    report_url = os.environ.get("REPORT_DATABASE_URL", "")
    if not database_url or not report_url:
        sys.stderr.write("DATABASE_URL and REPORT_DATABASE_URL must be set.\n")
        raise SystemExit(2)
    role = asyncio.run(setup(database_url, report_url))
    sys.stdout.write(f"read-only role ready: {role}\n")


if __name__ == "__main__":
    main()
