"""Liveness and readiness probes. Public, no sensitive details."""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.logging import get_logger
from app.core.metrics import METRICS
from app.db.migrations import migrations_at_head

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    """Process is alive. Does not touch the database."""
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(request: Request) -> JSONResponse:
    """Ready only if the database answers and migrations are at head."""
    engine: AsyncEngine = request.app.state.engine
    checks = {"database": "fail", "migrations": "fail"}
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
            checks["database"] = "ok"
            checks["migrations"] = await migrations_at_head(conn)
    except Exception:
        # Details go to logs only; the probe body stays generic.
        get_logger("app.health").warning("readiness_check_failed", exc_info=True)
    ready = checks["database"] == "ok" and checks["migrations"] == "ok"
    return JSONResponse(
        {"status": "ready" if ready else "not_ready", "checks": checks},
        status_code=200 if ready else 503,
    )


@router.get("/metrics", include_in_schema=False)
async def metrics(request: Request) -> PlainTextResponse:
    """Prometheus text format. Restricted: needs ``Authorization: Bearer <METRICS_TOKEN>``.

    Disabled (404) when METRICS_TOKEN is not configured, so it is never open by accident.
    """
    expected = request.app.state.settings.METRICS_TOKEN
    if not expected:
        return PlainTextResponse("not found", status_code=404)
    sent = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(sent.encode(), expected.encode()):
        return PlainTextResponse(
            "unauthorized", status_code=401, headers={"WWW-Authenticate": "Bearer"}
        )
    return PlainTextResponse(
        METRICS.render(),
        headers={"Cache-Control": "no-store"},
        media_type="text/plain; version=0.0.4",
    )
