"""Report endpoints (K3 row 26): create, history, status, download, cancel. Owner-only access."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Self

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import Field, model_validator

from app.api.deps import SessionDep, get_settings_dep, per_user_limit, require
from app.core.config import Settings
from app.core.errors import AppError
from app.core.permissions import Actor
from app.reports.runtime import make_store
from app.reports.specs import ReportSpec
from app.schemas.auth import StrictModel
from app.services import reports as report_service

router = APIRouter(prefix="/api/v1/reports", tags=["reports"])
AnyReport = Depends(require(*report_service.ANY_REPORT, any_of=True))


class ReportCreate(StrictModel):
    """Either a full spec, or ``result_set_id`` ("export those") with optional columns."""

    spec: ReportSpec | None = None
    result_set_id: uuid.UUID | None = None
    columns: list[str] | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.spec is None) == (self.result_set_id is None):
            raise ValueError("send exactly one of spec or result_set_id")
        if self.spec is not None and self.columns is not None:
            raise ValueError("put columns inside spec")
        return self


def _store(request: Request) -> Any:
    store = getattr(request.app.state, "report_store", None)
    if store is None:
        try:
            store = make_store(request.app.state.settings)
        except OSError:
            raise AppError("REPORTS_UNAVAILABLE", "Report storage is not available.", 503) from None
        request.app.state.report_store = store
    return store


@router.post("", dependencies=[Depends(per_user_limit())])
async def create_report(
    body: ReportCreate,
    request: Request,
    response: Response,
    session: SessionDep,
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = AnyReport,
) -> dict[str, Any]:
    state = request.app.state
    args = (
        session,
        state.session_factory,
        state.report_session_factory,
        _store(request),
        actor,
        settings,
    )
    if body.result_set_id is not None:
        out = await report_service.create_from_result_set(*args, body.result_set_id, body.columns)
    else:
        out = await report_service.create_report(*args, body.spec)
    response.status_code = 200 if out["status"] == "COMPLETED" else 202
    return out


@router.get("")
async def list_reports(
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=300)] = None,
    actor: Actor = AnyReport,
) -> dict[str, Any]:
    return await report_service.list_reports(session, actor, limit=limit, cursor=cursor)


@router.get("/{report_id}/status")
async def report_status(
    report_id: uuid.UUID, session: SessionDep, actor: Actor = AnyReport
) -> dict[str, Any]:
    return await report_service.get_status(session, actor, report_id)


@router.get("/{report_id}/download")
async def download_report(
    report_id: uuid.UUID, request: Request, session: SessionDep, actor: Actor = AnyReport
) -> StreamingResponse:
    stream, filename, size = await report_service.prepare_download(
        session, request.app.state.session_factory, _store(request), actor, report_id
    )
    return StreamingResponse(
        stream,
        media_type=report_service.XLSX,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(size),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/{report_id}/cancel")
async def cancel_report(
    report_id: uuid.UUID, session: SessionDep, actor: Actor = AnyReport
) -> dict[str, Any]:
    return await report_service.cancel_report(session, actor, report_id)
