"""Report service: authorise, normalise, dedupe, run (sync) or queue (async), download, cancel."""

from __future__ import annotations

import asyncio
import datetime as dt
import uuid
from collections.abc import Iterator
from typing import Any

import structlog
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import AppError
from app.core.permissions import Actor, NotFoundError, Permission
from app.models.platform import ReportJob, ResultSet
from app.reports import jobs
from app.reports import specs as sp
from app.reports.generation import Generated, Resolved, build_file, probe, resolve
from app.reports.jobs import ERROR_TEXT
from app.reports.storage import FileStore
from app.reports.writer import ReportBuildError
from app.schemas.api import FindSpec
from app.services import audit
from app.services.common import decode_key, encode_key

log = structlog.get_logger("app.reports")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ANY_REPORT = (
    Permission.REPORT_STUDENT_LIST, Permission.REPORT_ATTENDANCE, Permission.REPORT_FEES,
    Permission.REPORT_COMBINED, Permission.REPORT_CLASS_SUMMARY,
)  # fmt: skip


def _status(job: ReportJob, settings: Settings | None = None) -> dict[str, Any]:
    """Public view of a job: never a path or storage key."""
    spec = job.spec or {}
    out: dict[str, Any] = {
        "report_id": str(job.id),
        "status": job.status,
        "report_type": spec.get("report_type"),
        "row_count": job.row_count,
        "created_at": job.created_at.isoformat(),
        "completed_at": job.completed_at.isoformat() if job.completed_at else None,
        "expires_at": job.expires_at.isoformat() if job.expires_at else None,
        "attempts": job.attempts,
    }
    if job.status == "COMPLETED":
        out["download_url"] = f"/api/v1/reports/{job.id}/download"
    if job.error_code:
        out["error_code"] = job.error_code
        out["error_message"] = ERROR_TEXT.get(job.error_code, ERROR_TEXT["INTERNAL_ERROR"])
    out["summary"] = _summary_text(out)
    return out


def _summary_text(s: dict[str, Any]) -> str:
    kind = str(s["report_type"]).replace("_", " ").lower()
    return {
        "COMPLETED": f"Your {kind} report is ready ({s['row_count']} rows). Download it from the reports list.",
        "QUEUED": f"Your {kind} report is queued and will be generated in the background.",
        "PROCESSING": f"Your {kind} report is being generated.",
        "FAILED": f"Your {kind} report could not be generated.",
        "CANCELLED": f"Your {kind} report was cancelled.",
        "EXPIRED": f"Your {kind} report has expired. Request it again.",
    }[s["status"]]


async def _denied(
    factory: async_sessionmaker[AsyncSession],
    actor: Actor,
    report_type: str,
    code: str,
    rid: uuid.UUID | None = None,
) -> None:
    """Denials are audited in their own transaction so the row survives the error response."""
    async with factory() as s:
        await audit.log(
            s, action="REPORT_DENIED", actor=actor, resource_type="report", resource_id=rid,
            metadata={"report_type": report_type, "outcome": code},
        )  # fmt: skip
        await s.commit()


# ------------------------------------------------------------------ create
async def create_report(
    session: AsyncSession,
    factory: async_sessionmaker[AsyncSession],
    report_factory: async_sessionmaker[AsyncSession],
    store: FileStore,
    actor: Actor,
    settings: Settings,
    spec: Any,
) -> dict[str, Any]:
    if not any(actor.has(p) for p in ANY_REPORT):
        from app.core.permissions import ForbiddenError

        raise ForbiddenError
    try:
        resolved = await resolve(session, actor, settings, spec)
    except AppError as exc:
        if exc.status_code == 403:
            await _denied(factory, actor, spec.report_type, exc.code)
        raise
    return await _create_resolved(
        session, factory, report_factory, store, actor, settings, resolved
    )


async def _create_resolved(
    session: AsyncSession, factory: async_sessionmaker[AsyncSession],
    report_factory: async_sessionmaker[AsyncSession], store: FileStore, actor: Actor,
    settings: Settings, resolved: Resolved,
) -> dict[str, Any]:  # fmt: skip
    normalized = resolved.normalized()
    h = sp.spec_hash(normalized, str(actor.user_id))
    existing = await _find_duplicate(session, actor, h, settings.REPORT_DEDUPE_MINUTES, store)
    if existing is not None:
        out = _status(existing)
        out["deduplicated"] = True
        return out
    now = dt.datetime.now(dt.UTC)
    # Born PROCESSING: this request is the one trying the inline path, so no worker may claim it.
    job = ReportJob(
        owner_user_id=actor.user_id, spec=normalized, spec_hash=h, status="PROCESSING",
        attempts=1, started_at=now, heartbeat_at=now,
    )  # fmt: skip
    session.add(job)
    await session.flush()
    await audit.log(
        session, action="REPORT_REQUESTED", actor=actor, resource_type="report", resource_id=job.id,
        metadata={"report_type": resolved.template.report_type, "filters_hash": h[:16]},
    )  # fmt: skip
    await session.commit()
    gen: Generated | None = None
    try:
        async with asyncio.timeout(settings.REPORT_SYNC_TIMEOUT_SECONDS):
            rows, ctx = await probe(
                report_factory, actor, settings, resolved, settings.REPORT_SYNC_MAX_ROWS + 1
            )
            if len(rows) <= settings.REPORT_SYNC_MAX_ROWS:
                gen = await build_file(
                    report_factory, store, actor, settings, resolved,
                    prefetched=(rows, ctx), max_rows=settings.REPORT_SYNC_MAX_ROWS,
                )  # fmt: skip
    except (TimeoutError, ReportBuildError):
        gen = None  # too big or too slow for inline: hand it to the worker
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != "57014":
            raise
    if gen is not None and await jobs.complete(session, job.id, gen, settings.REPORT_TTL_HOURS):
        from app.reports.runner import _audit_generated

        await _audit_generated(session, actor, job.id, resolved.template.report_type, h, gen)
        await session.commit()
    else:
        if gen is not None:  # cancelled while we were writing
            store.delete(gen.storage_key)
        await session.rollback()
        await session.execute(
            text(
                "UPDATE report_jobs SET status = 'QUEUED', attempts = 0, started_at = NULL "
                "WHERE id = :i AND status = 'PROCESSING'"
            ),
            {"i": job.id},
        )
        await session.commit()
    await session.refresh(job)
    return _status(job)


async def _find_duplicate(
    session: AsyncSession, actor: Actor, spec_hash: str, minutes: int, store: FileStore
) -> ReportJob | None:
    if minutes <= 0:
        return None
    since = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=minutes)
    stmt = (
        select(ReportJob)
        .where(
            ReportJob.owner_user_id == actor.user_id,
            ReportJob.spec_hash == spec_hash,
            ReportJob.created_at >= since,
            ReportJob.status.in_(("QUEUED", "PROCESSING", "COMPLETED")),
        )
        .order_by(ReportJob.created_at.desc())
        .limit(1)
    )
    job = (await session.execute(stmt)).scalar_one_or_none()
    if job is not None and job.status == "COMPLETED":
        gone = job.expires_at is None or job.expires_at <= dt.datetime.now(dt.UTC)
        if gone or not job.storage_key or not store.exists(job.storage_key):
            return None  # an expired or vanished file is never handed out again
    return job


async def create_from_result_set(
    session: AsyncSession, factory: async_sessionmaker[AsyncSession],
    report_factory: async_sessionmaker[AsyncSession], store: FileStore, actor: Actor,
    settings: Settings, result_set_id: uuid.UUID, columns: list[str] | None,
) -> dict[str, Any]:  # fmt: skip
    """'Export those': turn a stored find_students spec into a report spec (re-authorised on use)."""
    row = await session.get(ResultSet, result_set_id)
    if row is None or row.owner_user_id != actor.user_id:
        raise NotFoundError("Result set not found.")
    if row.expires_at <= dt.datetime.now(dt.UTC):
        raise AppError(
            "RESULT_SET_EXPIRED", "This result set has expired. Run the search again.", 410
        )
    f = FindSpec.model_validate(row.query_spec)
    if f.attendance_min or f.attendance_max or f.outstanding_max:
        raise AppError(
            "REPORT_SPEC_UNSUPPORTED",
            "That filter range cannot be exported yet. Use a lower-bound threshold.",
            422,
        )
    fees_used = f.fee_status != "any" or f.outstanding_min is not None
    body: dict[str, Any] = {"columns": columns}
    if fees_used:
        body |= {
            "report_type": "STUDENT_ATTENDANCE_AND_FEES", "date_from": f.date_from, "date_to": f.date_to,
            "attendance_below": float(f.attendance_below) if f.attendance_below else None,
            "fee_status": f.fee_status, "outstanding_min": f.outstanding_min, "class": f.class_name,
        }  # fmt: skip
    else:
        body |= {
            "report_type": "ATTENDANCE_STUDENT", "date_from": f.date_from, "date_to": f.date_to,
            "below": float(f.attendance_below) if f.attendance_below else None, "class": f.class_name,
        }  # fmt: skip
    spec = sp.SPEC_ADAPTER.validate_python({k: v for k, v in body.items() if v is not None})
    return await create_report(session, factory, report_factory, store, actor, settings, spec)


# ------------------------------------------------------------------ read
async def _own(session: AsyncSession, actor: Actor, report_id: uuid.UUID) -> ReportJob:
    job = await session.get(ReportJob, report_id)
    if (
        job is None or job.owner_user_id != actor.user_id
    ):  # no admin override in v1; never reveal existence
        raise NotFoundError("Report not found.")
    return job


async def get_status(session: AsyncSession, actor: Actor, report_id: uuid.UUID) -> dict[str, Any]:
    job = await _own(session, actor, report_id)
    if job.status == "COMPLETED" and job.expires_at and job.expires_at <= dt.datetime.now(dt.UTC):
        out = _status(job)
        out.update(
            status="EXPIRED", summary=_summary_text({**out, "status": "EXPIRED"}), expired=True
        )
        out.pop("download_url", None)
        return out
    return _status(job)


async def list_reports(
    session: AsyncSession, actor: Actor, *, limit: int, cursor: str | None
) -> dict[str, Any]:
    stmt = select(ReportJob).where(ReportJob.owner_user_id == actor.user_id)
    if cursor:
        created, rid = decode_key(cursor, 2)
        stmt = stmt.where(
            (ReportJob.created_at < dt.datetime.fromisoformat(created))
            | (
                (ReportJob.created_at == dt.datetime.fromisoformat(created))
                & (ReportJob.id < uuid.UUID(rid))
            )
        )
    rows = list(
        (
            await session.execute(
                stmt.order_by(ReportJob.created_at.desc(), ReportJob.id.desc()).limit(limit + 1)
            )
        ).scalars()
    )
    page = rows[:limit]
    nxt = (
        encode_key(page[-1].created_at.isoformat(), str(page[-1].id)) if len(rows) > limit else None
    )
    return {"items": [_status(j) for j in page], "next_cursor": nxt}


async def prepare_download(
    session: AsyncSession,
    factory: async_sessionmaker[AsyncSession],
    store: FileStore,
    actor: Actor,
    report_id: uuid.UUID,
) -> tuple[Iterator[bytes], str, int]:
    job = await _own(session, actor, report_id)
    spec_type = (job.spec or {}).get("report_type", "report")
    now = dt.datetime.now(dt.UTC)
    if job.status == "EXPIRED" or (
        job.status == "COMPLETED" and job.expires_at and job.expires_at <= now
    ):
        raise AppError("REPORT_EXPIRED", "This report has expired. Please request it again.", 410)
    if job.status != "COMPLETED" or not job.storage_key:
        raise AppError(
            "REPORT_NOT_READY", f"The report is {job.status.lower()}, not ready to download.", 409
        )
    template = sp.TEMPLATES.get(spec_type)
    try:  # a role change after creation revokes access (re-checked on every download)
        if template is None or not actor.has(template.permission):
            raise AppError(
                "REPORT_NOT_ALLOWED", "Your role may no longer download this report.", 403
            )
        sp.resolve_columns(template, actor, list(job.spec.get("columns") or []))
    except AppError as exc:
        await _denied(factory, actor, spec_type, exc.code, job.id)
        raise
    if not store.exists(job.storage_key):  # file vanished: treat as expired rather than erroring
        raise AppError(
            "REPORT_EXPIRED", "This report is no longer available. Please request it again.", 410
        )
    await audit.log(
        session, action="REPORT_DOWNLOADED", actor=actor, resource_type="report", resource_id=job.id,
        metadata={"report_type": spec_type, "count": job.row_count or 0},
    )  # fmt: skip
    await session.commit()
    stamp = (job.completed_at or now).strftime("%Y%m%d-%H%M")
    return (
        store.open_stream(job.storage_key),
        f"{spec_type.lower()}-{stamp}.xlsx",
        job.file_size or store.size(job.storage_key),
    )


async def cancel_report(
    session: AsyncSession, actor: Actor, report_id: uuid.UUID
) -> dict[str, Any]:
    job = await _own(session, actor, report_id)
    if not await jobs.cancel(session, job.id, actor.user_id):
        raise AppError(
            "REPORT_NOT_CANCELLABLE", f"A {job.status.lower()} report cannot be cancelled.", 409
        )
    await session.commit()
    await session.refresh(job)
    return _status(job)
