"""Spec -> validated file. Shared by the synchronous API path and the background worker."""

from __future__ import annotations

import asyncio
import datetime as dt
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import AppError
from app.core.metrics import METRICS
from app.core.permissions import Actor
from app.reports import queries
from app.reports import specs as sp
from app.reports.storage import FileStore
from app.reports.writer import ReportBuildError, SummaryMeta, WorkbookBuilder, verify_workbook
from app.repositories import attendance as att_repo
from app.repositories import school as school_repo
from app.services.attendance import default_range, formula
from app.services.common import actor_scope, check_range, today

DEFINITIONS = {
    "attendance": "Attendance % = (PRESENT + LATE x late_weight) / (PRESENT + LATE + ABSENT [+ EXCUSED if excused counts]). Students with no eligible days show blank (no data), never 0%.",
    "pending": "Pending = ISSUED invoices with outstanding > 0. Outstanding = net - paid (SUCCESS payments) + refunded (COMPLETED refunds). Overdue = pending and due date before today.",
    "collection": "Collected = SUCCESS payments by payment date; Refunded = COMPLETED refunds by refund date (IST); Net = Collected - Refunded. Invoiced/Outstanding cover ISSUED invoices due in the range (outstanding as of today). Blank = not applicable for this grouping (payments are not allocated to fee types; invoices have no payment method).",
    "money": "Amounts are in INR (Indian digit grouping) and are numeric cells.",
}


@dataclass
class Generated:
    row_count: int
    file_size: int
    storage_key: str
    columns: list[str]
    sensitive: list[str]


@dataclass
class Resolved:
    """A request made explicit: every default filled in, ready to hash, store and run."""

    spec: Any
    template: sp.Template
    cols: list[sp.Col]
    sort: str
    date_from: dt.date | None
    date_to: dt.date | None
    defaulted_range: bool

    def normalized(self) -> dict[str, Any]:
        body: dict[str, Any] = self.spec.model_dump(mode="json", by_alias=True, exclude_none=True)
        body["columns"] = [c.key for c in self.cols]
        body["sort"] = self.sort
        if self.date_from is not None:
            body["date_from"], body["date_to"] = (
                self.date_from.isoformat(),
                (self.date_to or self.date_from).isoformat(),
            )
        return body


async def resolve(session: AsyncSession, actor: Actor, settings: Settings, spec: Any) -> Resolved:
    """Authorize and normalise a spec. Raises AppError; never touches report data."""
    template = sp.TEMPLATES[spec.report_type]
    if not actor.has(template.permission):
        raise AppError(
            "REPORT_NOT_ALLOWED",
            f"Your role may not run the {template.title} report.",
            403,
        )
    cols = sp.resolve_columns(template, actor, spec.columns)
    sort = sp.resolve_sort(template, spec.sort, cols)
    d_from = d_to = None
    defaulted = False
    if spec.report_type in queries.DATE_RANGE_TYPES:
        year = await school_repo.current_year(session)
        if year is None:
            raise AppError("NO_ACADEMIC_YEAR", "No current academic year is configured.", 409)
        school = await school_repo.get_settings(session)
        if spec.report_type == "FEE_COLLECTION" and spec.date_from is None and spec.date_to is None:
            now = today(settings)
            d_from, d_to, defaulted = (
                now.replace(day=1),
                now,
                True,
            )  # collection defaults to this month
        else:
            d_from, d_to, defaulted = default_range(
                year.start_date, today(settings), spec.date_from, spec.date_to
            )
        check_range(d_from, d_to, min(school.report_max_date_range_days, 4000))
    return Resolved(spec, template, cols, sort, d_from, d_to, defaulted)


async def make_ctx(
    session: AsyncSession, actor: Actor, settings: Settings, r: Resolved
) -> queries.QueryCtx:
    year = await school_repo.current_year(session)
    if year is None:
        raise AppError("NO_ACADEMIC_YEAR", "No current academic year is configured.", 409)
    spec_year = getattr(r.spec, "academic_year", None)
    if spec_year:
        found = (
            await session.execute(
                text("SELECT id FROM academic_years WHERE label = :l"), {"l": spec_year}
            )
        ).scalar_one_or_none()
        if found is None:
            raise AppError(
                "UNKNOWN_ACADEMIC_YEAR", f"Academic year {spec_year!r} does not exist.", 422
            )
        year_id = found
    else:
        year_id = year.id
    policy = await att_repo.get_policy(session)
    return queries.QueryCtx(
        year_id=year_id,
        tz=settings.SCHOOL_TZ,
        late_weight=policy.late_weight,
        excused_in_den=policy.excused_counts_in_denominator,
        scope=actor_scope(actor),
        date_from=r.date_from,
        date_to=r.date_to,
    )


@asynccontextmanager
async def read_only_session(
    factory: async_sessionmaker[AsyncSession], timeout_seconds: int
) -> AsyncIterator[AsyncSession]:
    """A READ ONLY transaction with its own statement timeout (reports can never write)."""
    async with factory() as session:
        await session.execute(text("SET TRANSACTION READ ONLY"))
        await session.execute(text(f"SET LOCAL statement_timeout = {int(timeout_seconds) * 1000}"))
        try:
            yield session
        finally:
            await session.rollback()


def summary_meta(
    r: Resolved, actor_role: str, settings: Settings, now: dt.datetime, extra_defs: list[str]
) -> SummaryMeta:
    filters: list[tuple[str, str]] = []
    skip = {"report_type", "columns", "sort", "format", "date_from", "date_to", "descending"}
    for key, value in r.spec.model_dump(mode="json", by_alias=True, exclude_none=True).items():
        if key not in skip and value not in (False, ""):
            filters.append((key, str(value)))
    filters.append(("sort", f"{r.sort}{' (descending)' if r.spec.descending else ''}"))
    date_range = None
    if r.date_from is not None:
        date_range = f"{r.date_from.strftime('%d-%b-%Y')} to {(r.date_to or r.date_from).strftime('%d-%b-%Y')}"
        if r.defaulted_range:
            date_range += " (default)"
    return SummaryMeta(
        r.template, now, actor_role, settings.SCHOOL_TZ, filters, date_range, extra_defs
    )


def definitions_for(r: Resolved, ctx: queries.QueryCtx) -> list[str]:
    out = [DEFINITIONS["money"]] if any(c.kind == "money" for c in r.cols) else []
    if (
        any(c.kind == "pct" for c in r.cols)
        or r.template.report_type == "STUDENT_ATTENDANCE_AND_FEES"
    ):
        out.append(
            DEFINITIONS["attendance"]
            + f" Formula in force: {formula(ctx.late_weight, ctx.excused_in_den)}"
        )
    if r.template.report_type in {"PENDING_FEES", "STUDENT_ATTENDANCE_AND_FEES", "CLASS_SUMMARY"}:
        out.append(DEFINITIONS["pending"])
    if r.template.report_type == "FEE_COLLECTION":
        out.append(DEFINITIONS["collection"])
    if r.template.report_type == "ATTENDANCE_CLASSWISE":
        out.append(
            "Avg Attendance % pools all records of the class in the range; students below threshold use each student's own % in that class (no-data students are not counted)."
        )
    return out


async def probe(
    factory: async_sessionmaker[AsyncSession],
    actor: Actor,
    settings: Settings,
    r: Resolved,
    limit: int,
) -> tuple[list[tuple[Any, ...]], queries.QueryCtx]:
    """Run the query with LIMIT ``limit`` in a read-only transaction; used for the sync/async decision."""
    async with read_only_session(factory, settings.REPORT_SYNC_TIMEOUT_SECONDS) as s:
        ctx = await make_ctx(s, actor, settings, r)
        built = queries.build(r.spec, r.cols, r.sort, ctx, limit=limit)
        rows = [tuple(row) for row in (await s.execute(built.statement, built.params)).all()]
    return rows, ctx


async def build_file(
    factory: async_sessionmaker[AsyncSession],
    store: FileStore,
    actor: Actor,
    settings: Settings,
    r: Resolved,
    *,
    prefetched: tuple[list[tuple[Any, ...]], queries.QueryCtx] | None = None,
    still_wanted: Callable[[], Awaitable[bool]] | None = None,
    max_rows: int,
) -> Generated:
    """Stream rows into the workbook, verify it, and commit it to private storage."""
    key, path = store.allocate()
    builder: WorkbookBuilder | None = None
    started = time.perf_counter()
    template = str(r.spec.report_type)
    try:
        async with read_only_session(factory, settings.REPORT_QUERY_TIMEOUT_SECONDS) as s:
            ctx = prefetched[1] if prefetched else await make_ctx(s, actor, settings, r)
            meta = summary_meta(
                r, actor.role.value, settings, dt.datetime.now(dt.UTC), definitions_for(r, ctx)
            )
            builder = WorkbookBuilder(path, r.cols, meta)
            if prefetched:
                builder.add_rows(prefetched[0])
            else:
                built = queries.build(r.spec, r.cols, r.sort, ctx, limit=max_rows + 1)
                stream = await s.stream(
                    built.statement,
                    built.params,
                    execution_options={"yield_per": settings.REPORT_CHUNK_ROWS},
                )
                try:
                    async for chunk in stream.partitions(settings.REPORT_CHUNK_ROWS):
                        builder.add_rows(tuple(x) for x in chunk)
                        if builder.count > max_rows:
                            raise ReportBuildError(
                                "TOO_MANY_ROWS",
                                f"The report has more than {max_rows:,} rows. Narrow the filters.",
                            )
                        if still_wanted is not None and not await still_wanted():
                            raise ReportBuildError("CANCELLED", "The report was cancelled.")
                        await asyncio.sleep(
                            0
                        )  # let heartbeats and other requests run between chunks
                finally:
                    await stream.close()
        result = builder.close()
        builder = None
        await asyncio.to_thread(
            verify_workbook,
            path,
            cols=r.cols,
            expected_rows=result.row_count,
            max_file_mb=settings.REPORT_MAX_FILE_MB,
        )
        size = store.commit(key)
    except DBAPIError as exc:
        METRICS.inc("report_builds_total", template=template, outcome="error")
        _cleanup(store, key, builder)
        if getattr(exc.orig, "sqlstate", None) == "57014":  # query_canceled: statement_timeout
            raise ReportBuildError(
                "QUERY_TIMEOUT", "The report query took too long. Narrow the filters."
            ) from None
        raise
    except BaseException:
        METRICS.inc("report_builds_total", template=template, outcome="error")
        _cleanup(store, key, builder)
        raise
    METRICS.inc("report_builds_total", template=template, outcome="ok")
    METRICS.observe("report_build_seconds", time.perf_counter() - started, template=template)
    METRICS.inc("report_rows_total", float(result.row_count), template=template)
    return Generated(
        result.row_count, size, key, [c.key for c in r.cols], [c.key for c in r.cols if c.sensitive]
    )


def _cleanup(store: FileStore, key: str, builder: WorkbookBuilder | None) -> None:
    if builder is not None:
        builder.abort()
    store.discard(key)
