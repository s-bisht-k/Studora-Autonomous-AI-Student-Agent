"""Worker entry point (`python -m app.worker`): the report job loop (D-08).

Same image as the API. It polls Postgres for QUEUED report jobs (``FOR UPDATE SKIP LOCKED``), so
any number of workers can run side by side without ever sharing a job. It also reclaims jobs whose
worker died, expires old reports and sweeps orphan files.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal

import structlog

from app.core.config import Settings, fail_fast
from app.core.logging import configure_logging, get_logger
from app.db.session import create_engine, create_session_factory
from app.reports import jobs
from app.reports.runner import process_one
from app.reports.runtime import make_store, report_factory
from app.reports.storage import FileStore
from app.services.retention import purge


async def run(
    stop: asyncio.Event, settings: Settings | None = None, store: FileStore | None = None
) -> None:
    """Poll for jobs until asked to stop. Importable so tests can run several workers."""
    cfg = settings or fail_fast()
    log: structlog.stdlib.BoundLogger = get_logger("app.worker")
    engine = create_engine(cfg)
    factory = create_session_factory(engine)
    rfactory, rengine = report_factory(cfg, factory)
    files = store or make_store(cfg)
    log.info("worker_started")
    last_cleanup = 0.0
    loop = asyncio.get_running_loop()
    try:
        await jobs.expire_due(factory, files)  # startup sweep
        while not stop.is_set():
            did_work = False
            try:
                async with factory() as s:
                    await jobs.reclaim_stale(s, cfg.REPORT_STALE_SECONDS, cfg.REPORT_MAX_ATTEMPTS)
                did_work = await process_one(factory, rfactory, files, cfg)
                if loop.time() - last_cleanup > cfg.REPORT_CLEANUP_MINUTES * 60:
                    await jobs.expire_due(factory, files)
                    await purge(factory, cfg)
                    last_cleanup = loop.time()
            except Exception:
                log.error("worker_iteration_failed", exc_info=True)
                await asyncio.sleep(2)
            if not did_work:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=cfg.REPORT_POLL_SECONDS)
    finally:
        await engine.dispose()
        if rengine is not None:
            await rengine.dispose()
        log.info("worker_stopped")


def main() -> None:
    """Process entry."""
    cfg = fail_fast()
    configure_logging(cfg.LOG_LEVEL)

    async def _main() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):  # Windows has no add_signal_handler
                loop.add_signal_handler(sig, stop.set)
        await run(stop, cfg)

    asyncio.run(_main())


if __name__ == "__main__":
    main()
