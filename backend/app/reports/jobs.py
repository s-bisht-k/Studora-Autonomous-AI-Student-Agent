"""The report job queue in Postgres (D-08): claim with FOR UPDATE SKIP LOCKED, heartbeat, reclaim.

Status flow: QUEUED -> PROCESSING -> COMPLETED | FAILED | EXPIRED, plus CANCELLED from QUEUED or
PROCESSING. A PROCESSING job whose heartbeat is older than ``stale_seconds`` is handed back to the
queue (or failed once its attempts are used up), so a crashed worker never strands a job.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.reports.generation import Generated
from app.reports.storage import FileStore

ERROR_TEXT = {
    "TOO_MANY_ROWS": "The report has too many rows. Narrow the filters and try again.",
    "FILE_TOO_LARGE": "The report file is too large. Narrow the filters and try again.",
    "QUERY_TIMEOUT": "The report query took too long. Narrow the filters and try again.",
    "PERMISSION_REVOKED": "Your access changed, so this report can no longer be produced.",
    "OWNER_UNAVAILABLE": "The requesting account is no longer active.",
    "VERIFY_FAILED": "The generated file failed its safety check and was discarded.",
    "WORKER_LOST": "The report could not be completed. Please request it again.",
    "INTERNAL_ERROR": "The report could not be generated. Please try again.",
}


@dataclass
class Claimed:
    id: uuid.UUID
    owner_user_id: uuid.UUID
    spec: dict[str, Any]
    spec_hash: str
    attempts: int


async def claim_next(session: AsyncSession) -> Claimed | None:
    """Atomically take the oldest QUEUED job. Two workers can never receive the same row."""
    row = (
        await session.execute(
            text(
                """
                UPDATE report_jobs SET status = 'PROCESSING', started_at = now(),
                       heartbeat_at = now(), attempts = attempts + 1
                WHERE id = (SELECT id FROM report_jobs WHERE status = 'QUEUED'
                            ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1)
                RETURNING id, owner_user_id, spec, spec_hash, attempts
                """
            )
        )
    ).one_or_none()
    await session.commit()
    return (
        None
        if row is None
        else Claimed(row.id, row.owner_user_id, row.spec, row.spec_hash, row.attempts)
    )


async def reclaim_stale(session: AsyncSession, stale_seconds: int, max_attempts: int) -> int:
    """Return abandoned PROCESSING jobs to the queue, or fail them when attempts are exhausted."""
    res = await session.execute(
        text(
            """
            UPDATE report_jobs
            SET status = CASE WHEN attempts >= :m THEN 'FAILED' ELSE 'QUEUED' END,
                error_code = CASE WHEN attempts >= :m THEN 'WORKER_LOST' ELSE error_code END,
                completed_at = CASE WHEN attempts >= :m THEN now() ELSE completed_at END
            WHERE status = 'PROCESSING' AND heartbeat_at < now() - make_interval(secs => :s)
            """
        ),
        {"m": max_attempts, "s": stale_seconds},
    )
    await session.commit()
    return int(getattr(res, "rowcount", 0) or 0)


async def heartbeat(factory: async_sessionmaker[AsyncSession], job_id: uuid.UUID) -> None:
    async with factory() as s:
        await s.execute(
            text(
                "UPDATE report_jobs SET heartbeat_at = now() WHERE id = :i AND status = 'PROCESSING'"
            ),
            {"i": job_id},
        )
        await s.commit()


async def still_processing(factory: async_sessionmaker[AsyncSession], job_id: uuid.UUID) -> bool:
    async with factory() as s:
        status = (
            await s.execute(text("SELECT status FROM report_jobs WHERE id = :i"), {"i": job_id})
        ).scalar_one_or_none()
    return status == "PROCESSING"


async def complete(
    session: AsyncSession, job_id: uuid.UUID, gen: Generated, ttl_hours: int
) -> bool:
    """Mark COMPLETED unless the job was cancelled meanwhile (returns False then; caller deletes the file)."""
    res = await session.execute(
        text(
            """
            UPDATE report_jobs SET status = 'COMPLETED', row_count = :n, storage_key = :k,
                   file_size = :sz, error_code = NULL, completed_at = now(),
                   expires_at = now() + make_interval(hours => :ttl), heartbeat_at = now()
            WHERE id = :i AND status IN ('PROCESSING', 'QUEUED')
            """
        ),
        {
            "n": gen.row_count,
            "k": gen.storage_key,
            "sz": gen.file_size,
            "ttl": ttl_hours,
            "i": job_id,
        },
    )
    return bool(getattr(res, "rowcount", 0))


async def fail(
    session: AsyncSession,
    job_id: uuid.UUID,
    code: str,
    *,
    retry: bool,
    attempts: int,
    max_attempts: int,
) -> str:
    """Retry (back to QUEUED) while attempts remain and the failure may be transient; else FAILED."""
    again = retry and attempts < max_attempts
    await session.execute(
        text(
            """
            UPDATE report_jobs SET status = :st, error_code = :c,
                   completed_at = CASE WHEN :fin THEN now() ELSE NULL END
            WHERE id = :i AND status = 'PROCESSING'
            """
        ),
        {"st": "QUEUED" if again else "FAILED", "fin": not again, "c": code, "i": job_id},
    )
    return "QUEUED" if again else "FAILED"


async def cancel(session: AsyncSession, job_id: uuid.UUID, owner: uuid.UUID) -> bool:
    res = await session.execute(
        text(
            """
            UPDATE report_jobs SET status = 'CANCELLED', completed_at = now()
            WHERE id = :i AND owner_user_id = :o AND status IN ('QUEUED', 'PROCESSING')
            """
        ),
        {"i": job_id, "o": owner},
    )
    return bool(getattr(res, "rowcount", 0))


async def expire_due(factory: async_sessionmaker[AsyncSession], store: FileStore) -> int:
    """Delete files of expired reports and mark them EXPIRED; then drop orphan files (RPT-11)."""
    async with factory() as s:
        rows = (
            await s.execute(
                text(
                    """
                    SELECT id, storage_key FROM report_jobs
                    WHERE status = 'COMPLETED' AND expires_at <= now()
                    FOR UPDATE SKIP LOCKED
                    """
                )
            )
        ).all()
        for row in rows:
            if row.storage_key:
                store.delete(row.storage_key)
            await s.execute(
                text("UPDATE report_jobs SET status = 'EXPIRED', storage_key = NULL WHERE id = :i"),
                {"i": row.id},
            )
        await s.commit()
    async with factory() as s:
        known = {
            r[0]
            for r in (
                await s.execute(
                    text("SELECT storage_key FROM report_jobs WHERE storage_key IS NOT NULL")
                )
            ).all()
        }
    sweep = getattr(store, "sweep_orphans", None)
    if sweep is not None:
        sweep(known)
    return len(rows)


def now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)
