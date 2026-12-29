"""PERF-07, PERF-08, RPT-15: report generation budgets on the reference dataset. Run with `make perf`.

No K5 template yields 50,000 rows on the reference data (the largest, per-student reports, give ~3,000), so the
50k/5k cases swap ONLY the SELECT of PENDING_FEES for a generate_series query with the same 12 columns and types.
Everything else is the real pipeline: API request, probe, queue, worker claim, read-only streaming, XlsxWriter
constant_memory, openpyxl verification, storage commit, audit.  The real PENDING_FEES template is timed too.
Memory is Python-heap peak (tracemalloc), measured in a SEPARATE run from the timing run (tracemalloc slows code).
"""

from __future__ import annotations

import json
import os
import time
import tracemalloc
from pathlib import Path
from typing import Any

import httpx
import pytest
from app.main import create_app
from app.reports import queries
from app.reports.runner import process_one
from app.reports.runtime import make_store
from sqlalchemy import text

from tests.api_helpers import SEED_USERS
from tests.conftest import SEED_PASSWORD, make_settings

PERF_URL = os.environ.get("PERF_DATABASE_URL")
pytestmark = [
    pytest.mark.perf,
    pytest.mark.skipif(not PERF_URL, reason="set PERF_DATABASE_URL (see `make perf`)"),
]
OUT = Path(__file__).resolve().parents[3] / "docs" / "perf" / "results-reports.json"
RESULTS: dict[str, Any] = {}


def synthetic(n: int) -> Any:
    def build(spec: Any, cols: Any, sort: str, ctx: Any, limit: int | None = None) -> queries.Built:
        sel = {
            "admission_number": "'ADM' || lpad(g::text, 7, '0')", "full_name": "'Student ' || g::text",
            "class": "(1 + g % 12)::text", "section": "chr(65 + g % 3)", "invoice_number": "'INV-' || g::text",
            "fee_period": "'2026-' || (1 + g % 12)::text", "due_date": "date '2026-04-10' + (g % 200)",
            "net_amount": "(5000 + g % 100)::numeric(12,2)", "paid_amount": "(g % 50)::numeric(12,2)",
            "outstanding": "(5000 + g % 100 - g % 50)::numeric(12,2)", "days_overdue": "g % 90", "status": "'UNPAID'",
        }  # fmt: skip
        select = ", ".join(f"{sel[c.key]} AS {c.key}" for c in cols)
        lim = n if limit is None else min(n, limit)
        return queries.Built(
            text(f"SELECT {select} FROM generate_series(1, {lim}) AS g ORDER BY g"), {}
        )

    return build


async def _env(tmp: Path, **kw: Any) -> tuple[Any, httpx.AsyncClient, Any]:
    cfg = make_settings(
        DATABASE_URL=PERF_URL, LLM_PROVIDER="fake", REPORT_STORAGE_DIR=str(tmp),
        RATE_LIMIT_LOGIN="10000/minute", LOGIN_IP_LIMIT_PER_MINUTE=10000, RATE_LIMIT_EXPENSIVE="10000/minute",
        REPORT_DEDUPE_MINUTES=0, **kw,
    )  # fmt: skip
    app = create_app(cfg)
    cm = app.router.lifespan_context(app)
    await cm.__aenter__()
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    r = await http.post(
        "/api/v1/auth/login", json={"email": SEED_USERS["ACCOUNTANT"], "password": SEED_PASSWORD}
    )
    assert r.status_code == 200, r.text
    http.headers.update(
        {"Authorization": f"Bearer {r.json()['access_token']}", "X-CSRF-Protection": "1"}
    )
    return app, http, cm


async def _run_async(app: Any, http: httpx.AsyncClient) -> tuple[dict[str, Any], float]:
    t0 = time.perf_counter()
    r = await http.post("/api/v1/reports", json={"spec": {"report_type": "PENDING_FEES"}})
    assert r.status_code == 202, r.text
    store = make_store(app.state.settings)
    while await process_one(
        app.state.session_factory, app.state.report_session_factory, store, app.state.settings
    ):
        pass
    elapsed = time.perf_counter() - t0
    st = (await http.get(f"/api/v1/reports/{r.json()['report_id']}/status")).json()
    assert st["status"] == "COMPLETED", st
    return st, elapsed


async def test_perf_07_sync_5000_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _app, http, cm = await _env(tmp_path / "s", REPORT_SYNC_MAX_ROWS=5000)
    try:
        monkeypatch.setitem(queries._BUILDERS, "PENDING_FEES", synthetic(5000))
        times = []
        for _ in range(5):
            t0 = time.perf_counter()
            r = await http.post("/api/v1/reports", json={"spec": {"report_type": "PENDING_FEES"}})
            times.append(time.perf_counter() - t0)
            assert r.status_code == 200 and r.json()["row_count"] == 5000, r.text
        RESULTS["PERF-07"] = {
            "rows": 5000,
            "runs_s": [round(t, 2) for t in times],
            "target_s": 10,
            "worst_s": round(max(times), 2),
        }
        assert max(times) < 10
    finally:
        await http.aclose()
        await cm.__aexit__(None, None, None)


async def test_perf_08_async_50k_rows_time_and_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, http, cm = await _env(tmp_path / "a", REPORT_SYNC_MAX_ROWS=5000)
    try:
        monkeypatch.setitem(queries._BUILDERS, "PENDING_FEES", synthetic(50_000))
        st, elapsed = await _run_async(app, http)  # timing run, no tracemalloc
        assert st["row_count"] == 50_000
        tracemalloc.start()
        base = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        st2, traced_elapsed = await _run_async(app, http)
        peak = tracemalloc.get_traced_memory()[1] - base
        tracemalloc.stop()
        assert st2["row_count"] == 50_000
        RESULTS["PERF-08"] = {
            "rows": 50_000, "seconds_end_to_end": round(elapsed, 1), "target_s": 90,
            "seconds_with_tracemalloc_on": round(traced_elapsed, 1),
            "python_heap_peak_extra_mb": round(peak / 1e6, 1), "target_mb": 300,
            "note": "synthetic SELECT for the 50k rows; real worker pipeline; heap peak is tracemalloc (Python allocations only)",
        }  # fmt: skip
        assert elapsed < 90 and peak < 300e6
    finally:
        await http.aclose()
        await cm.__aexit__(None, None, None)


async def test_real_pending_fees_template_on_reference_data(tmp_path: Path) -> None:
    app, http, cm = await _env(tmp_path / "r", REPORT_SYNC_MAX_ROWS=5000)
    try:
        times, rows = [], 0
        for _ in range(3):
            t0 = time.perf_counter()
            r = await http.post("/api/v1/reports", json={"spec": {"report_type": "PENDING_FEES"}})
            times.append(time.perf_counter() - t0)
            assert r.status_code in (200, 202), r.text
            if r.status_code == 202:
                st, el = await _run_async(app, http)
                times[-1], rows = el, st["row_count"]
            else:
                rows = r.json()["row_count"]
        RESULTS["PENDING_FEES_real"] = {"rows": rows, "runs_s": [round(t, 2) for t in times]}
        OUT.write_text(json.dumps(RESULTS, indent=2) + "\n", encoding="utf-8")
    finally:
        await http.aclose()
        await cm.__aexit__(None, None, None)
