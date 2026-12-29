"""Retention (OPS-05): delete data that has outlived its purpose. Hourly; steps are independent.

* chat sessions older than CHAT_RETENTION_DAYS (messages cascade)
* pending actions: PENDING past expiry become EXPIRED; finished ones older than 30 days are deleted
  (the write itself stays in the audit log, which this module never touches)
* result sets past their TTL (plus a day of grace)
* refresh tokens expired more than 7 days ago (kept briefly for reuse detection)
* report files/rows: handled by app.reports.jobs.expire_due (also run by the worker)
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.metrics import METRICS
from app.services.chat import cleanup_expired

PENDING_ACTION_KEEP_DAYS = 30
REFRESH_TOKEN_KEEP_DAYS = 7


async def purge(factory: async_sessionmaker[AsyncSession], settings: Settings) -> dict[str, int]:
    out: dict[str, int] = {
        "chat_sessions": await cleanup_expired(factory, settings.CHAT_RETENTION_DAYS)
    }
    async with factory() as s:
        out["pending_actions_expired"] = await _run(
            s,
            "UPDATE pending_actions SET status = 'EXPIRED' "
            "WHERE status = 'PENDING' AND expires_at < now()",
        )
        out["pending_actions_deleted"] = await _run(
            s,
            "DELETE FROM pending_actions WHERE status <> 'PENDING' "
            "AND created_at < now() - make_interval(days => :d)",
            d=PENDING_ACTION_KEEP_DAYS,
        )
        out["result_sets"] = await _run(
            s, "DELETE FROM result_sets WHERE expires_at < now() - interval '1 day'"
        )
        out["refresh_tokens"] = await _run(
            s,
            "DELETE FROM refresh_tokens WHERE expires_at < now() - make_interval(days => :d)",
            d=REFRESH_TOKEN_KEEP_DAYS,
        )
        await s.commit()
    for kind, n in out.items():
        if n:
            METRICS.inc("retention_removed_total", float(n), kind=kind)
    return out


async def _run(session: AsyncSession, sql: str, **params: int) -> int:
    res = await session.execute(text(sql), params)
    return int(getattr(res, "rowcount", 0) or 0)
