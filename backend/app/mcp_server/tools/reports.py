"""Report tools (K4): request an Excel export and check its status.

The model only ever receives a small status envelope. The file is downloaded by the human through
the authenticated download endpoint; report rows never pass through the LLM (RPT-13, INV-6).
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from app.mcp_server import envelope
from app.mcp_server.tools.base import CLASS_NAME, MONEY, ToolContext, ToolInput

ReportType = Literal[
    "STUDENT_LIST", "ATTENDANCE_STUDENT", "ATTENDANCE_CLASSWISE", "PENDING_FEES",
    "FEE_COLLECTION", "STUDENT_ATTENDANCE_AND_FEES", "CLASS_SUMMARY",
]  # fmt: skip
Pct = Annotated[float, Field(ge=0, le=100)]


class CreateReportIn(ToolInput):
    report_type: ReportType | None = None
    result_set_id: uuid.UUID | None = Field(
        default=None, description="Export the rows of an earlier find_students result."
    )
    class_name: Annotated[str, Field(pattern=CLASS_NAME)] | None = Field(
        default=None, alias="class"
    )
    date_from: date | None = None
    date_to: date | None = None
    status: Literal["ACTIVE", "INACTIVE", "TRANSFERRED", "GRADUATED"] | None = None
    below: Pct | None = None
    above: Pct | None = None
    threshold: Pct | None = None
    attendance_below: Pct | None = None
    fee_status: Literal["any", "pending", "overdue"] | None = None
    outstanding_min: Annotated[str, Field(pattern=MONEY)] | None = None
    outstanding_max: Annotated[str, Field(pattern=MONEY)] | None = None
    overdue_only: bool | None = None
    due_from: date | None = None
    due_to: date | None = None
    group_by: Literal["day", "month", "class", "fee_type", "method"] | None = None
    columns: Annotated[list[Annotated[str, Field(max_length=40)]], Field(max_length=20)] | None = (
        None
    )
    sort: Annotated[str, Field(max_length=40)] | None = None

    model_config = ToolInput.model_config | {"populate_by_name": True}

    @model_validator(mode="after")
    def _shape(self) -> Self:
        if (self.report_type is None) == (self.result_set_id is None):
            raise ValueError("give exactly one of report_type or result_set_id")
        if self.result_set_id is not None:
            extra = [k for k in self.model_fields_set if k not in {"result_set_id", "columns"}]
            if extra:
                raise ValueError("with result_set_id only columns may be given")
        return self


async def create_report(ctx: ToolContext, a: CreateReportIn) -> dict[str, Any]:
    if a.result_set_id is not None:
        body: dict[str, Any] = {"result_set_id": str(a.result_set_id)}
        if a.columns:
            body["columns"] = a.columns
    else:
        spec = a.model_dump(mode="json", by_alias=True, exclude_none=True)
        spec.pop("result_set_id", None)
        body = {"spec": spec}
    out = await ctx.post("/reports", body)
    return _status_envelope(ctx, out)


class ReportStatusIn(ToolInput):
    report_id: uuid.UUID


async def get_report_status(ctx: ToolContext, a: ReportStatusIn) -> dict[str, Any]:
    out = await ctx.get(f"/reports/{a.report_id}/status")
    return _status_envelope(ctx, out)


def _status_envelope(ctx: ToolContext, out: dict[str, Any]) -> dict[str, Any]:
    ready = out["status"] == "COMPLETED"
    warnings = [out["error_message"]] if out.get("error_message") else []
    if out.get("deduplicated"):
        warnings.append("An identical report was requested recently; the existing one is shown.")
    return envelope.build(
        out["summary"],
        cap=ctx.cap,
        counts={"rows": out["row_count"]} if out.get("row_count") is not None else {},
        definitions_applied={"report_type": out["report_type"], "format": "xlsx"},
        warnings=warnings,
        next_step_hint=(
            "Tell the user the report is ready and they can download it from the report card. "
            "Never describe or guess the contents."
            if ready
            else "Tell the user the status. For queued/processing reports, offer to check again."
        ),
        extra={
            "report_id": out["report_id"],
            "status": out["status"],
            "report_type": out["report_type"],
            "row_count": out.get("row_count"),
            "expires_at": out.get("expires_at"),
        },
    )
