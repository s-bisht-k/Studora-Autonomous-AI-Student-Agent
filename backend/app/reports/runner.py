"""Worker-side job execution: claim, authorize, generate, finish. One call = at most one job."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import AppError
from app.reports import jobs
from app.reports import specs as sp
from app.reports.generation import build_file, resolve
from app.reports.storage import FileStore
from app.reports.writer import ReportBuildError
from app.repositories import identity as identity_repo
from app.services import audit
from app.services.auth import build_actor

log = structlog.get_logger("app.reports")
TRANSIENT = ("QUERY_TIMEOUT", "INTERNAL_ERROR")


async def process_one(
    factory: async_sessionmaker[AsyncSession],
    report_factory: async_sessionmaker[AsyncSession],
    store: FileStore,
    settings: Settings,
) -> bool:
    async with factory() as s:
        job = await jobs.claim_next(s)
    if job is None:
        return False
    log.info("report_job_started", job_id=str(job.id), attempt=job.attempts)
    beat = asyncio.create_task(_heartbeats(factory, job.id, settings.REPORT_HEARTBEAT_SECONDS))
    try:
        await _run(factory, report_factory, store, settings, job)
    finally:
        beat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await beat
    return True


async def _heartbeats(factory: async_sessionmaker[AsyncSession], job_id: Any, every: float) -> None:
    while True:
        await asyncio.sleep(every)
        await jobs.heartbeat(factory, job_id)


async def _run(
    factory: async_sessionmaker[AsyncSession],
    report_factory: async_sessionmaker[AsyncSession],
    store: FileStore,
    settings: Settings,
    job: jobs.Claimed,
) -> None:
    code: str | None = None
    retry = False
    try:
        async with factory() as s:
            user = await identity_repo.get_user(s, job.owner_user_id)
            if user is None or not user.is_active:
                raise ReportBuildError("OWNER_UNAVAILABLE", "owner unavailable")
            actor = await build_actor(s, user, settings)  # the role *now*, not at request time
            spec = sp.SPEC_ADAPTER.validate_python(job.spec)
            try:
                resolved = await resolve(s, actor, settings, spec)
            except AppError as exc:
                await audit.log(
                    s, action="REPORT_DENIED", actor=actor, resource_type="report", resource_id=job.id,
                    metadata={"report_type": spec.report_type, "outcome": exc.code},
                )  # fmt: skip
                await s.commit()
                raise ReportBuildError("PERMISSION_REVOKED", exc.message) from None
        school_max = settings.REPORT_MAX_ROWS
        gen = await build_file(
            report_factory, store, actor, settings, resolved,
            still_wanted=lambda: jobs.still_processing(factory, job.id), max_rows=school_max,
        )  # fmt: skip
        async with factory() as s:
            if not await jobs.complete(s, job.id, gen, settings.REPORT_TTL_HOURS):
                await s.rollback()
                store.delete(gen.storage_key)  # cancelled while we were writing
                log.info("report_job_cancelled", job_id=str(job.id))
                return
            await _audit_generated(
                s, actor, job.id, resolved.template.report_type, job.spec_hash, gen
            )
            await s.commit()
        log.info("report_job_completed", job_id=str(job.id), rows=gen.row_count, size=gen.file_size)
        return
    except ReportBuildError as exc:
        code = exc.code
    except Exception:
        log.error("report_job_crashed", job_id=str(job.id), exc_info=True)
        code, retry = "INTERNAL_ERROR", True
    if code == "CANCELLED":
        return  # the cancel endpoint already set the final status
    async with factory() as s:
        state = await jobs.fail(
            s, job.id, code, retry=retry or code in TRANSIENT, attempts=job.attempts, max_attempts=settings.REPORT_MAX_ATTEMPTS
        )  # fmt: skip
        await s.commit()
    log.warning("report_job_failed", job_id=str(job.id), code=code, next=state)


async def _audit_generated(
    session: AsyncSession, actor: Any, job_id: Any, report_type: str, spec_hash: str, gen: Any
) -> None:
    await audit.log(
        session, action="REPORT_GENERATED", actor=actor, resource_type="report", resource_id=job_id,
        metadata={
            "report_type": report_type, "count": gen.row_count, "fields": gen.columns,
            "filters_hash": spec_hash[:16],
        },
    )  # fmt: skip
    if gen.sensitive:
        await audit.log_sensitive_read(
            session, actor, resource_type="report", resource_id=job_id, fields=tuple(gen.sensitive)
        )
