"""PERF-01..04 and PERF-09 on the reference dataset (Part C). Run with `make perf`.

Never part of `make check` (it needs the 660k-row dataset). The thresholds are the budgets from
Part C and are not tuned here; results are printed and written to docs/perf/results.json.
"""

from __future__ import annotations

import json
import math
import os
import statistics
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from app.main import create_app
from fastapi.testclient import TestClient
from sqlalchemy import event

from tests.api_helpers import SEED_USERS, bearer
from tests.conftest import SEED_PASSWORD, make_settings

PERF_URL = os.environ.get("PERF_DATABASE_URL")
pytestmark = [
    pytest.mark.perf,
    pytest.mark.skipif(not PERF_URL, reason="set PERF_DATABASE_URL (see `make perf`)"),
]
SAMPLES = int(os.environ.get("PERF_SAMPLES", "40"))
RESULTS: dict[str, Any] = {}
OUT = Path(__file__).resolve().parents[3] / "docs" / "perf" / "results.json"


def p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def measure(call: Callable[[], Any], n: int = SAMPLES, warmup: int = 3) -> dict[str, float]:
    for _ in range(warmup):
        call()
    times: list[float] = []
    for _ in range(n):
        t0 = time.perf_counter()
        response = call()
        times.append((time.perf_counter() - t0) * 1000)
        assert response.status_code == 200, response.text[:300]
    return {
        "n": n,
        "p50_ms": round(statistics.median(times), 1),
        "p95_ms": round(p95(times), 1),
        "max_ms": round(max(times), 1),
    }


@pytest.fixture(scope="module")
def api() -> Iterator[TestClient]:
    assert PERF_URL
    cfg = make_settings(
        DATABASE_URL=PERF_URL,
        RATE_LIMIT_LOGIN="10000/minute",
        LOGIN_IP_LIMIT_PER_MINUTE=10000,
        SCHOOL_TZ="Asia/Kolkata",
    )  # default pool, default ACTOR_CACHE_SECONDS: production-like
    with TestClient(create_app(cfg), raise_server_exceptions=False) as client:
        yield client


@pytest.fixture(scope="module")
def admin(api: TestClient) -> dict[str, str]:
    r = api.post(
        "/api/v1/auth/login", json={"email": SEED_USERS["SCHOOL_ADMIN"], "password": SEED_PASSWORD}
    )
    assert r.status_code == 200, r.text
    return bearer(r.json()["access_token"])


@pytest.fixture(scope="module", autouse=True)
def _write_results() -> Iterator[None]:
    yield
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(RESULTS, indent=2, sort_keys=True), encoding="utf-8")
    sys.stdout.write("\nPERF RESULTS\n" + json.dumps(RESULTS, indent=2, sort_keys=True) + "\n")


def test_dataset_is_the_reference_size(api: TestClient) -> None:
    import asyncio

    import asyncpg

    async def counts() -> dict[str, int]:
        assert PERF_URL
        conn = await asyncpg.connect(PERF_URL.replace("+asyncpg", ""))
        try:
            out = {}
            for t in ("students", "classes", "attendance_sessions", "attendance_records",
                      "invoices", "payments"):  # fmt: skip
                out[t] = await conn.fetchval(f"SELECT count(*) FROM {t}")  # nosec B608
            return out
        finally:
            await conn.close()

    c = asyncio.run(counts())
    RESULTS["dataset"] = c
    assert c["students"] >= 3000 and c["classes"] >= 60 and c["attendance_records"] >= 600_000, c


def test_perf01_admission_number_lookup_p95_under_100ms(
    api: TestClient, admin: dict[str, str]
) -> None:
    first = api.get("/api/v1/students?limit=50", headers=admin).json()["items"]
    numbers = [i["admission_number"] for i in first]
    it = iter(numbers * 10)
    result = measure(
        lambda: api.get("/api/v1/students", headers=admin, params={"admission_number": next(it)})
    )
    RESULTS["PERF-01"] = {**result, "budget_ms": 100}
    assert result["p95_ms"] < 100, result


def test_perf02_student_list_page_p95_under_250ms(api: TestClient, admin: dict[str, str]) -> None:
    first = api.get("/api/v1/students?limit=50", headers=admin).json()
    cursor = first["page"]["next_cursor"]
    result = measure(
        lambda: api.get("/api/v1/students", headers=admin, params={"limit": 50, "cursor": cursor})
    )
    assert len(api.get("/api/v1/students?limit=50", headers=admin).json()["items"]) == 50
    RESULTS["PERF-02"] = {**result, "budget_ms": 250}
    assert result["p95_ms"] < 250, result


def test_perf03_composite_find_students_p95_under_800ms(
    api: TestClient, admin: dict[str, str]
) -> None:
    params = {"attendance_below": "75", "fee_status": "pending", "limit": 50}
    body = api.get("/api/v1/students/search/advanced", headers=admin, params=params).json()
    RESULTS["PERF-03_rows_matched"] = body["totals"]["matched"]
    result = measure(
        lambda: api.get("/api/v1/students/search/advanced", headers=admin, params=params), n=25
    )
    RESULTS["PERF-03"] = {**result, "budget_ms": 800}
    assert result["p95_ms"] < 800, result


def test_perf04_dashboard_cold_and_cached(api: TestClient, admin: dict[str, str]) -> None:
    cache = api.app.state.dashboard_cache  # type: ignore[attr-defined]

    def cold() -> Any:
        cache.clear()
        return api.get("/api/v1/dashboard/summary", headers=admin)

    cold_r = measure(cold, n=20)
    api.get("/api/v1/dashboard/summary", headers=admin)
    warm_r = measure(lambda: api.get("/api/v1/dashboard/summary", headers=admin), n=60)
    RESULTS["PERF-04_cold"] = {**cold_r, "budget_ms": 500}
    RESULTS["PERF-04_cached"] = {**warm_r, "budget_ms": 50}
    assert cold_r["p95_ms"] < 500, cold_r
    assert warm_r["p95_ms"] < 50, warm_r


def test_perf09_query_counts_on_reference_dataset(api: TestClient, admin: dict[str, str]) -> None:
    engine = api.app.state.engine.sync_engine  # type: ignore[attr-defined]
    sid = api.get("/api/v1/students?limit=1", headers=admin).json()["items"][0]["id"]
    cid = api.get("/api/v1/classes", headers=admin).json()[0]["id"]
    paths = [
        "/api/v1/students?limit=50", f"/api/v1/students/{sid}", f"/api/v1/students/{sid}/attendance",
        f"/api/v1/students/{sid}/fees", "/api/v1/classes", f"/api/v1/classes/{cid}",
        f"/api/v1/classes/{cid}/attendance", "/api/v1/attendance/summary",
        "/api/v1/fees/pending?limit=50", "/api/v1/fees/collection-summary", f"/api/v1/invoices?student_id={sid}&limit=50",
        "/api/v1/payments?limit=50", "/api/v1/dashboard/summary",
        "/api/v1/students/search/advanced?attendance_below=75&fee_status=pending&limit=50",
    ]  # fmt: skip
    worst: dict[str, int] = {}
    for path in paths:
        count = 0

        def hook(*_: Any) -> None:
            nonlocal count
            count += 1

        event.listen(engine, "before_cursor_execute", hook)
        try:
            assert api.get(path, headers=admin).status_code == 200, path
        finally:
            event.remove(engine, "before_cursor_execute", hook)
        worst[path] = count
        assert count <= 10, (path, count)
    RESULTS["PERF-09"] = {"max_queries": max(worst.values()), "per_endpoint": worst}
