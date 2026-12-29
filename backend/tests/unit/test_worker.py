from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from app.core.logging import configure_logging
from app.worker import run

from tests.conftest import make_settings, parse_log_lines


async def test_worker_starts_and_stops_cleanly(
    capsys: pytest.CaptureFixture[str], mutable_db_url: str, tmp_path: Path
) -> None:
    configure_logging("INFO")
    cfg = make_settings(
        DATABASE_URL=mutable_db_url,
        REPORT_STORAGE_DIR=str(tmp_path / "store"),
        REPORT_POLL_SECONDS=0.1,
    )
    stop = asyncio.Event()
    task = asyncio.create_task(run(stop, cfg))
    await asyncio.sleep(0.5)
    stop.set()
    await asyncio.wait_for(task, timeout=10)
    events = [line["event"] for line in parse_log_lines(capsys.readouterr().out)]
    assert events == ["worker_started", "worker_stopped"]
