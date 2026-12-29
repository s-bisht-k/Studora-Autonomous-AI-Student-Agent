"""Render the real find_students SQL with literal values and print EXPLAIN (ANALYZE, BUFFERS).

Usage: python docs/perf/explain_find_students.py   (needs PERF_DATABASE_URL; run from backend/)
"""

from __future__ import annotations

import asyncio
import os
import re
import uuid
from datetime import date
from decimal import Decimal

import asyncpg
from app.repositories.find_students import FindParams, _sql

URL = os.environ["PERF_DATABASE_URL"].replace("+asyncpg", "")


async def main() -> None:
    conn = await asyncpg.connect(URL)
    yid = await conn.fetchval("SELECT id FROM academic_years WHERE is_current")
    p = FindParams(
        year_id=uuid.UUID(str(yid)), grade=None, section=None, status="ACTIVE", scope_class_ids=None,
        date_from=date(2026, 4, 1), date_to=date(2026, 12, 19), late_weight=Decimal("1.000"),
        excused_in_den=False, attendance_below=Decimal("75"), attendance_min=None,
        attendance_max=None, fee_status=os.environ.get("FEE", "pending"), outstanding_min=None,
        outstanding_max=None, after_admission=None, limit=51,
    )  # fmt: skip
    lit = {
        "yid": f"'{yid}'::uuid", "gr": "NULL", "sec": "NULL", "status": "'ACTIVE'", "scope": "NULL",
        "df": "'2026-04-01'::date", "dt": "'2026-12-19'::date", "exc": "false", "lw": "1.000",
        "below": "75", "amin": "NULL", "amax": "NULL", "omin": "NULL", "omax": "NULL",
        "after": "NULL", "lim": "51",
    }  # fmt: skip
    sql = _sql(p)
    sql = re.sub(r":(\w+)", lambda m: lit.get(m.group(1), m.group(0)), sql)
    rows = await conn.fetch("EXPLAIN (ANALYZE, BUFFERS) " + sql)
    print("\n".join(r[0] for r in rows))
    await conn.close()


asyncio.run(main())
