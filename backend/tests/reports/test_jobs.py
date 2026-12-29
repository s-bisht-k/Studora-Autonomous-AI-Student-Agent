"""RPT-05/07/08/11/13 + read-only + result-set export + MCP boundary."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
from typing import Any

import httpx
import pytest
from app.reports import jobs
from app.reports.generation import read_only_session
from app.reports.runner import process_one
from app.reports.runtime import make_store
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.api_helpers import sql
from tests.reports.conftest import RepEnv


def tick(env: RepEnv) -> Any:
    """Run one worker iteration against the env's database and private store."""
    store = make_store(env.settings)

    async def go() -> bool:
        return await process_one(
            env.app.state.session_factory, env.app.state.report_session_factory, store, env.settings
        )

    return go()


async def drain(env: RepEnv) -> None:
    while await tick(env):
        pass


def status_of(env: RepEnv, rid: str) -> Any:
    return sql(
        env.db_url,
        "SELECT status, attempts, error_code, storage_key FROM report_jobs WHERE id=$1",
        rid,
    )[0]


async def queued(
    env: RepEnv, role: str = "SCHOOL_ADMIN", spec: dict[str, Any] | None = None
) -> str:
    out = await env.make(role, spec or {"report_type": "STUDENT_LIST"})
    assert out["status"] == "QUEUED", out
    return str(out["report_id"])


async def test_queued_job_is_completed_by_the_worker_and_downloadable(
    make_renv: Any,
) -> None:  # RPT-07
    env: RepEnv = await make_renv(REPORT_SYNC_MAX_ROWS=1)
    rid = await queued(env)
    assert status_of(env, rid)["status"] == "QUEUED"
    await drain(env)
    row = status_of(env, rid)
    assert row["status"] == "COMPLETED" and row["attempts"] == 1
    st = (await env.call("SCHOOL_ADMIN", "GET", f"/reports/{rid}/status")).json()
    assert (
        st["status"] == "COMPLETED"
        and st["row_count"] > 1
        and st["download_url"].endswith(f"/{rid}/download")
    )
    assert (await env.call("SCHOOL_ADMIN", "GET", f"/reports/{rid}/download")).content[:2] == b"PK"


async def test_too_many_rows_fails_cleanly_without_retry(make_renv: Any) -> None:
    env: RepEnv = await make_renv(REPORT_SYNC_MAX_ROWS=1, REPORT_MAX_ROWS=3)
    rid = await queued(env)
    await drain(env)
    row = status_of(env, rid)
    assert (
        row["status"] == "FAILED"
        and row["error_code"] == "TOO_MANY_ROWS"
        and row["storage_key"] is None
    )
    st = (await env.call("SCHOOL_ADMIN", "GET", f"/reports/{rid}/status")).json()
    assert (
        st["status"] == "FAILED"
        and "Traceback" not in json.dumps(st)
        and "SELECT" not in json.dumps(st)
    )
    assert (await env.call("SCHOOL_ADMIN", "GET", f"/reports/{rid}/download")).status_code == 409


async def test_cancel_queued_job_is_never_processed(make_renv: Any) -> None:
    env: RepEnv = await make_renv(REPORT_SYNC_MAX_ROWS=1)
    rid = await queued(env)
    r = await env.call("SCHOOL_ADMIN", "POST", f"/reports/{rid}/cancel")
    assert r.status_code == 200 and status_of(env, rid)["status"] == "CANCELLED"
    await drain(env)
    assert status_of(env, rid)["status"] == "CANCELLED"
    assert (await env.call("SCHOOL_ADMIN", "POST", f"/reports/{rid}/cancel")).status_code == 409


async def test_stale_processing_jobs_are_requeued_then_failed(make_renv: Any) -> None:
    env: RepEnv = await make_renv(REPORT_SYNC_MAX_ROWS=1, REPORT_MAX_ATTEMPTS=2)
    rid = await queued(env)
    sql(
        env.db_url,
        "UPDATE report_jobs SET status='PROCESSING', attempts=1, heartbeat_at=now()-interval '10 minutes' WHERE id=$1",
        rid,
    )
    async with env.app.state.session_factory() as s:
        assert await jobs.reclaim_stale(s, 90, 2) >= 1
    assert status_of(env, rid)["status"] == "QUEUED"
    sql(
        env.db_url,
        "UPDATE report_jobs SET status='PROCESSING', attempts=2, heartbeat_at=now()-interval '10 minutes' WHERE id=$1",
        rid,
    )
    async with env.app.state.session_factory() as s:
        await jobs.reclaim_stale(s, 90, 2)
    row = status_of(env, rid)
    assert row["status"] == "FAILED" and row["error_code"] == "WORKER_LOST"


async def test_fresh_heartbeat_is_not_reclaimed(make_renv: Any) -> None:
    env: RepEnv = await make_renv(REPORT_SYNC_MAX_ROWS=1)
    rid = await queued(env)
    sql(
        env.db_url,
        "UPDATE report_jobs SET status='PROCESSING', attempts=1, heartbeat_at=now() WHERE id=$1",
        rid,
    )
    async with env.app.state.session_factory() as s:
        await jobs.reclaim_stale(s, 90, 3)
    assert status_of(env, rid)["status"] == "PROCESSING"
    sql(env.db_url, "UPDATE report_jobs SET status='CANCELLED' WHERE id=$1", rid)


async def test_two_workers_never_share_a_job(make_renv: Any) -> None:  # RPT-08
    env: RepEnv = await make_renv(REPORT_SYNC_MAX_ROWS=1)
    ids = [
        await queued(env, spec={"report_type": "STUDENT_LIST", "sort": s})
        for s in ("admission_number",) * 12
    ]
    await asyncio.gather(drain(env), drain(env))
    for rid in ids:
        assert status_of(env, rid)["status"] == "COMPLETED" and status_of(env, rid)["attempts"] == 1
        n = sql(
            env.db_url,
            "SELECT count(*) c FROM audit_logs WHERE action='REPORT_GENERATED' AND resource_id=$1",
            rid,
        )[0]["c"]
        assert n == 1, "exactly one generation per job"


# ----------------------------------------------------------------------------- RPT-11 expiry
async def test_expired_reports_return_410_and_files_are_deleted(make_renv: Any) -> None:
    env: RepEnv = await make_renv()
    out = await env.make("SCHOOL_ADMIN", {"report_type": "CLASS_SUMMARY"})
    rid = out["report_id"]
    key = status_of(env, rid)["storage_key"]
    store = make_store(env.settings)
    assert store.exists(key)
    sql(
        env.db_url,
        "UPDATE report_jobs SET expires_at = now() - interval '1 minute' WHERE id=$1",
        rid,
    )
    r = await env.call("SCHOOL_ADMIN", "GET", f"/reports/{rid}/download")
    assert r.status_code == 410 and r.json()["error"]["code"] == "REPORT_EXPIRED"
    await jobs.expire_due(env.app.state.session_factory, store)
    assert not store.exists(key) and status_of(env, rid)["status"] == "EXPIRED"
    assert (await env.call("SCHOOL_ADMIN", "GET", f"/reports/{rid}/download")).status_code == 410


async def test_orphan_files_are_swept_but_recent_ones_are_kept(make_renv: Any) -> None:
    import os
    import time

    env: RepEnv = await make_renv()
    store = make_store(env.settings)
    old_key, old_path = store.allocate()
    new_key, _ = store.allocate()
    os.utime(old_path, (time.time() - 7200, time.time() - 7200))
    store.commit(old_key)
    store.commit(new_key)
    await jobs.expire_due(env.app.state.session_factory, store)
    assert not store.exists(old_key), "old orphan removed"
    assert store.exists(new_key), "recent file kept (may belong to an in-flight job)"


# ----------------------------------------------------------------------------- read-only + timeout
async def test_report_session_is_read_only(make_renv: Any) -> None:
    env: RepEnv = await make_renv()
    async with read_only_session(env.app.state.report_session_factory, 30) as s:
        assert (await s.execute(text("SELECT 1"))).scalar_one() == 1
        with pytest.raises(DBAPIError):
            await s.execute(text("UPDATE students SET status = status"))


# ----------------------------------------------------------------------------- result-set export
async def test_export_those_uses_the_stored_result_set(make_renv: Any) -> None:
    env: RepEnv = await make_renv()
    rs = await env.call(
        "SCHOOL_ADMIN",
        "POST",
        "/result-sets",
        json={"spec": {"attendance_below": "100", "fee_status": "pending"}},
    )
    assert rs.status_code == 201, rs.text
    rsid = rs.json()["result_set_id"]
    r = await env.call("SCHOOL_ADMIN", "POST", "/reports", json={"result_set_id": rsid})
    assert r.status_code in (200, 202), r.text
    assert r.json()["report_type"] == "STUDENT_ATTENDANCE_AND_FEES"
    other = await env.call("TEACHER", "POST", "/reports", json={"result_set_id": rsid})
    assert other.status_code == 404, "someone else's handle behaves like a missing one"


# ----------------------------------------------------------------------------- MCP boundary (RPT-13)
async def test_mcp_tools_return_status_only_never_rows(make_renv: Any) -> None:
    from app.mcp_server.backend_client import BackendClient
    from app.mcp_server.gateway import McpGateway

    env: RepEnv = await make_renv()
    backend = BackendClient(transport=httpx.ASGITransport(app=env.app), timeout_seconds=15.0)
    gw = McpGateway(backend, max_rows=env.settings.MCP_MAX_ROWS_TO_LLM)
    await gw.start()
    try:
        tok = await env.token("SCHOOL_ADMIN")
        r = await gw.call_tool("create_report", {"report_type": "STUDENT_LIST", "class": "8A"}, tok)
        assert r["ok"] and r["status"] == "COMPLETED" and r["report_id"] and r["preview"] == []
        blob = json.dumps(r)
        for banned in ("/download", "storage", "\\\\", "http"):
            assert banned not in blob.lower(), banned
        names = [
            x["full_name"] for x in sql(env.db_url, "SELECT full_name FROM students LIMIT 200")
        ]
        assert not any(n in blob for n in names)
        st = await gw.call_tool("get_report_status", {"report_id": r["report_id"]}, tok)
        assert st["ok"] and st["status"] == "COMPLETED"
        bad = await gw.call_tool(
            "create_report", {"report_type": "STUDENT_LIST", "user_id": "x"}, tok
        )
        assert bad["ok"] is False
        both = await gw.call_tool(
            "create_report",
            {
                "report_type": "STUDENT_LIST",
                "result_set_id": "00000000-0000-0000-0000-000000000000",
            },
            tok,
        )
        assert both["ok"] is False
        denied = await gw.call_tool(
            "create_report", {"report_type": "PENDING_FEES"}, await env.token("TEACHER")
        )
        assert denied["ok"] is False
    finally:
        await gw.stop()
        await backend.aclose()


def test_dt_import_used() -> None:  # keep import honest for the module-level type hints above
    assert dt.UTC
