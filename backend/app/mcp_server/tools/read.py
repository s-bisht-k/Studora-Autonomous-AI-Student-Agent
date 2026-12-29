"""Read tools (K4). Each is a thin adapter over one backend endpoint plus a compact envelope."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from app.core.classname import parse_class_name
from app.mcp_server import envelope
from app.mcp_server.errors import ToolFailure
from app.mcp_server.tools.base import (
    ADMISSION,
    CLASS_NAME,
    MONEY,
    ToolContext,
    ToolInput,
)

Limit = Annotated[int, Field(ge=1, le=25, description="Max rows to preview (<= 25).")]
Money = Annotated[
    str, Field(pattern=MONEY, description='Rupees as a string, e.g. "10000" or "5000.50".')
]
ClassName = Annotated[
    str,
    Field(
        pattern=CLASS_NAME,
        description='Class such as "8A" or "10-B"; grade only means all sections.',
    ),
]
Admission = Annotated[
    str, Field(pattern=ADMISSION, description='Admission number such as "2024-0153".')
]


class _StudentRef(ToolInput):
    student_id: uuid.UUID | None = None
    admission_number: Admission | None = None

    @model_validator(mode="after")
    def _one(self) -> Self:
        if (self.student_id is None) == (self.admission_number is None):
            raise ValueError("give exactly one of student_id or admission_number")
        return self


class _ClassRef(ToolInput):
    class_id: uuid.UUID | None = None
    class_name: ClassName | None = Field(default=None, alias="class")

    model_config = ToolInput.model_config | {"populate_by_name": True}

    @model_validator(mode="after")
    def _one(self) -> Self:
        if (self.class_id is None) == (self.class_name is None):
            raise ValueError("give exactly one of class_id or class")
        return self


def _rows(items: list[dict[str, Any]], keys: tuple[str, ...]) -> list[dict[str, Any]]:
    return [{k: r[k] for k in keys if k in r} for r in items]


# ------------------------------------------------------------------ list_classes
class ListClassesIn(ToolInput):
    grade: Annotated[str, Field(max_length=10)] | None = None
    section: Annotated[str, Field(max_length=4)] | None = None


async def list_classes(ctx: ToolContext, a: ListClassesIn) -> dict[str, Any]:
    rows = await ctx.get("/classes", grade=a.grade)
    if a.section:
        rows = [r for r in rows if r["section"].upper() == a.section.upper()]
    preview = _rows(rows, ("id", "display_name", "class_teacher_name", "strength"))
    return envelope.build(
        f"{len(rows)} class(es) visible to you.",
        cap=ctx.cap,
        counts={"classes": len(rows)},
        preview=preview,
        definitions_applied={"grade": a.grade, "section": a.section},
    )


# ------------------------------------------------------------------ search_students
class SearchStudentsIn(ToolInput):
    query: (
        Annotated[str, Field(min_length=1, max_length=100, description="Name fragment.")] | None
    ) = None
    admission_number: Admission | None = None
    class_name: ClassName | None = Field(default=None, alias="class")
    status: Literal["ACTIVE", "TRANSFERRED", "ALUMNI", "INACTIVE"] | None = None
    limit: Limit = 10

    model_config = ToolInput.model_config | {"populate_by_name": True}


_STUDENT_KEYS = ("id", "admission_number", "full_name", "class", "section", "status", "roll_number")


async def search_students(ctx: ToolContext, a: SearchStudentsIn) -> dict[str, Any]:
    data = await ctx.get(
        "/students",
        q=a.query,
        admission_number=a.admission_number.upper() if a.admission_number else None,
        **{"class": a.class_name},
        status=a.status,
        limit=min(a.limit, ctx.cap),
    )
    items = data["items"]
    more = bool(data["page"].get("next_cursor"))
    hint = None
    if more:
        hint = "More students match. Narrow the search (class, admission number) instead of paging."
    return envelope.build(
        f"{len(items)} student(s) returned" + (" (more exist)." if more else "."),
        cap=ctx.cap,
        counts={"returned": len(items), "more_available": more},
        preview=_rows(items, _STUDENT_KEYS),
        definitions_applied={
            "query": a.query,
            "class": a.class_name,
            "status": a.status,
            "matching": "name fragment, case-insensitive",
        },
        next_step_hint=hint,
    )


# ------------------------------------------------------------------ get_student_details
async def get_student_details(ctx: ToolContext, a: _StudentRef) -> dict[str, Any]:
    sid = await ctx.student_id(a.student_id, a.admission_number)
    d = await ctx.get(f"/students/{sid}")
    return envelope.build(
        f"{d.get('full_name', 'Student')} ({d.get('admission_number', '?')}), class "
        f"{d.get('class', '?')}{d.get('section', '')}.",
        cap=ctx.cap,
        counts={},
        preview=[d],
        definitions_applied={"fields": "only the fields your role may see"},
    )


# ------------------------------------------------------------------ find_students
class FindStudentsIn(ToolInput):
    class_name: ClassName | None = Field(default=None, alias="class")
    attendance_below: Annotated[float, Field(ge=0, le=100)] | None = None
    attendance_between: (
        Annotated[list[Annotated[float, Field(ge=0, le=100)]], Field(min_length=2, max_length=2)]
        | None
    ) = None
    date_from: date | None = None
    date_to: date | None = None
    fee_status: Literal["any", "pending", "overdue"] = "any"
    outstanding_min: Money | None = None
    outstanding_max: Money | None = None
    limit: Limit = 10

    model_config = ToolInput.model_config | {"populate_by_name": True}

    @model_validator(mode="after")
    def _range(self) -> Self:
        if self.attendance_between and self.attendance_between[0] > self.attendance_between[1]:
            raise ValueError("attendance_between must be [low, high]")
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from is after date_to")
        return self


def _pct(v: float | None) -> str | None:
    return None if v is None else f"{v:g}"


async def find_students(ctx: ToolContext, a: FindStudentsIn) -> dict[str, Any]:
    lo, hi = a.attendance_between or (None, None)
    data = await ctx.get(
        "/students/search/advanced",
        **{"class": a.class_name},
        attendance_below=_pct(a.attendance_below),
        attendance_min=_pct(lo),
        attendance_max=_pct(hi),
        date_from=a.date_from.isoformat() if a.date_from else None,
        date_to=a.date_to.isoformat() if a.date_to else None,
        fee_status=a.fee_status,
        outstanding_min=a.outstanding_min,
        outstanding_max=a.outstanding_max,
        limit=min(a.limit, ctx.cap),
    )
    totals = data.get("totals") or {}
    matched = totals.get("matched", len(data["items"]))
    warnings: list[str] = []
    no_data = totals.get("no_attendance_data")
    if no_data:
        warnings.append(
            f"{no_data} student(s) have no attendance data in this range; they are not counted as 0%."
        )
    keys = (
        *_STUDENT_KEYS,
        "attendance_pct", "present_days", "absent_days", "eligible_days", "outstanding",
        "overdue_outstanding", "pending_invoices",
    )  # fmt: skip
    return envelope.build(
        f"{matched} student(s) match.",
        cap=ctx.cap,
        counts={
            "matched": matched,
            "no_attendance_data": no_data,
            "considered": totals.get("considered"),
        },
        preview=_rows(data["items"], keys),
        result_set_id=data.get("result_set_id"),
        definitions_applied={
            "range": data.get("range"),
            "attendance_formula": data.get("definition"),
            "filters": data.get("filters"),
        },
        warnings=warnings,
        next_step_hint="Use result_set_id with get_result_page or create_report; do not ask for all rows.",
    )


# ------------------------------------------------------------------ get_attendance
class GetAttendanceIn(ToolInput):
    student_id: uuid.UUID | None = None
    admission_number: Admission | None = None
    class_id: uuid.UUID | None = None
    class_name: ClassName | None = Field(default=None, alias="class")
    date_from: date | None = None
    date_to: date | None = None

    model_config = ToolInput.model_config | {"populate_by_name": True}

    @model_validator(mode="after")
    def _one_subject(self) -> Self:
        student = (self.student_id is not None) + (self.admission_number is not None)
        klass = (self.class_id is not None) + (self.class_name is not None)
        if student + klass != 1:
            raise ValueError("give exactly one of student_id, admission_number, class_id or class")
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from is after date_to")
        return self


async def get_attendance(ctx: ToolContext, a: GetAttendanceIn) -> dict[str, Any]:
    dates = {
        "date_from": a.date_from.isoformat() if a.date_from else None,
        "date_to": a.date_to.isoformat() if a.date_to else None,
    }
    if a.student_id or a.admission_number:
        sid = await ctx.student_id(a.student_id, a.admission_number)
        d = await ctx.get(f"/students/{sid}/attendance", **dates)
        days = d.get("days", [])
        absent = [x for x in days if x["status"] == "ABSENT"]
        pct = d.get("attendance_pct")
        text = "No attendance data in this range." if d.get("no_data") else f"Attendance {pct}%."
        return envelope.build(
            text,
            cap=ctx.cap,
            counts=d.get("counts", {}),
            preview=absent[-ctx.cap :],
            definitions_applied={"range": d.get("range"), "formula": d.get("definition")},
            extra={"attendance_pct": pct, "student_id": sid},
            warnings=["preview lists the most recent absent days only"] if absent else [],
        )
    row = await ctx.class_row(a.class_id, a.class_name)
    d = await ctx.get(f"/classes/{row['id']}/attendance", view="summary", **dates)
    students = [s for s in d.get("students", []) if s.get("attendance_pct") is not None]
    students.sort(key=lambda s: float(s["attendance_pct"]))
    pcts = [float(s["attendance_pct"]) for s in students]
    avg = f"{sum(pcts) / len(pcts):.2f}" if pcts else None
    return envelope.build(
        f"Class {row['display_name']}: {len(students)} student(s) with data, average {avg}%."
        if pcts
        else f"Class {row['display_name']}: no attendance data in this range.",
        cap=ctx.cap,
        counts={
            "students_with_data": len(students),
            "no_data_students": d.get("no_data_students", 0),
        },
        preview=students,
        definitions_applied={
            "range": d.get("range"),
            "formula": d.get("definition"),
            "ordered_by": "lowest attendance first",
        },
        extra={"class": row["display_name"], "average_attendance_pct": avg},
    )


# ------------------------------------------------------------------ get_attendance_summary
class AttendanceSummaryIn(ToolInput):
    class_name: ClassName | None = Field(default=None, alias="class")
    date_from: date | None = None
    date_to: date | None = None

    model_config = ToolInput.model_config | {"populate_by_name": True}


async def get_attendance_summary(ctx: ToolContext, a: AttendanceSummaryIn) -> dict[str, Any]:
    grade = section = None
    if a.class_name:
        try:
            grade, section = parse_class_name(a.class_name)
        except ValueError:
            raise ToolFailure("INVALID_CLASS", "That is not a class like 8A or 10-B.") from None
    d = await ctx.get(
        "/attendance/summary",
        grade=grade,
        date_from=a.date_from.isoformat() if a.date_from else None,
        date_to=a.date_to.isoformat() if a.date_to else None,
    )
    items = d["items"]
    if section:
        items = [i for i in items if str(i["class"]).upper().endswith(section)]
    items = sorted(
        items,
        key=lambda i: float(i["attendance_pct"]) if i["attendance_pct"] is not None else 101.0,
    )
    return envelope.build(
        f"Attendance for {len(items)} class(es), lowest first.",
        cap=ctx.cap,
        counts={"classes": len(items)},
        preview=items,
        definitions_applied={"range": d.get("range"), "formula": d.get("definition")},
    )


# ------------------------------------------------------------------ get_fee_details
async def get_fee_details(ctx: ToolContext, a: _StudentRef) -> dict[str, Any]:
    sid = await ctx.student_id(a.student_id, a.admission_number)
    d = await ctx.get(f"/students/{sid}/fees")
    s = d["summary"]
    open_invoices = [i for i in d["invoices"] if i.get("outstanding") not in (None, "0.00")]
    return envelope.build(
        f"Outstanding ₹{s['outstanding']} across {s['pending_invoices']} pending invoice(s).",
        cap=ctx.cap,
        counts={
            "invoices": len(d["invoices"]),
            "payments": len(d["payments"]),
            "pending_invoices": s["pending_invoices"],
        },
        preview=open_invoices or d["invoices"],
        definitions_applied={
            "outstanding": "net amount - successful payments + completed refunds",
            "money": "INR strings",
        },
        extra={"totals": s, "recent_payments": d["payments"][:5]},
    )


# ------------------------------------------------------------------ get_pending_fees
class PendingFeesIn(ToolInput):
    class_name: ClassName | None = Field(default=None, alias="class")
    outstanding_min: Money | None = None
    outstanding_max: Money | None = None
    overdue_only: bool = False
    due_from: date | None = None
    due_to: date | None = None
    limit: Limit = 10

    model_config = ToolInput.model_config | {"populate_by_name": True}


async def get_pending_fees(ctx: ToolContext, a: PendingFeesIn) -> dict[str, Any]:
    d = await ctx.get(
        "/fees/pending",
        **{"class": a.class_name},
        min_outstanding=a.outstanding_min,
        max_outstanding=a.outstanding_max,
        overdue_only=a.overdue_only or None,
        due_from=a.due_from.isoformat() if a.due_from else None,
        due_to=a.due_to.isoformat() if a.due_to else None,
        sort="outstanding",
        order="desc",
        limit=min(a.limit, ctx.cap),
    )
    t = d.get("totals", {})
    keys = (
        "invoice_number",
        "admission_number",
        "full_name",
        "class",
        "section",
        "due_date",
        "outstanding",
        "is_overdue",
    )
    return envelope.build(
        f"{t.get('invoices', len(d['items']))} pending invoice(s), ₹{t.get('outstanding', '?')} outstanding.",
        cap=ctx.cap,
        counts={"invoices": t.get("invoices"), "outstanding": t.get("outstanding")},
        preview=_rows(d["items"], keys),
        definitions_applied={
            "definition": d.get("definition"),
            "as_of": d.get("as_of"),
            "ordered_by": "largest outstanding first",
        },
        next_step_hint="For the full list use find_students (fee_status) then create_report.",
    )


# ------------------------------------------------------------------ get_collection_summary
class CollectionIn(ToolInput):
    date_from: date
    date_to: date
    group_by: Literal["none", "month", "class", "method"] = "none"

    @model_validator(mode="after")
    def _order(self) -> Self:
        if self.date_from > self.date_to:
            raise ValueError("date_from is after date_to")
        return self


async def get_collection_summary(ctx: ToolContext, a: CollectionIn) -> dict[str, Any]:
    d = await ctx.get(
        "/fees/collection-summary",
        date_from=a.date_from.isoformat(),
        date_to=a.date_to.isoformat(),
        group_by=a.group_by,
    )
    return envelope.build(
        f"Net collection ₹{d.get('net_total')} from {a.date_from:%d/%m/%Y} to {a.date_to:%d/%m/%Y}.",
        cap=ctx.cap,
        counts={"groups": len(d["items"])},
        preview=d["items"],
        definitions_applied={
            "range": d.get("range"),
            "definition": d.get("definition"),
            "group_by": a.group_by,
        },
        extra={"net_total": d.get("net_total")},
    )


# ------------------------------------------------------------------ get_parent_details
async def get_parent_details(ctx: ToolContext, a: _StudentRef) -> dict[str, Any]:
    sid = await ctx.student_id(a.student_id, a.admission_number)
    rows = await ctx.get(f"/students/{sid}/parents")
    return envelope.build(
        f"{len(rows)} parent/guardian record(s). This read was audited.",
        cap=ctx.cap,
        counts={"parents": len(rows)},
        preview=rows,
        definitions_applied={"sensitive": True},
    )


# ------------------------------------------------------------------ get_school_summary
class NoInput(ToolInput):
    pass


async def get_school_summary(ctx: ToolContext, _a: NoInput) -> dict[str, Any]:
    d = await ctx.get("/dashboard/summary")
    return envelope.build(
        f"School summary for {d.get('date')} (as of {d.get('as_of')}).",
        cap=ctx.cap,
        counts={},
        preview=[d],
        definitions_applied={
            "shape": f"role-specific for {d.get('role')}",
            "cached": d.get("cached"),
        },
    )


# ------------------------------------------------------------------ get_class_summary
async def get_class_summary(ctx: ToolContext, a: _ClassRef) -> dict[str, Any]:
    row = await ctx.class_row(a.class_id, a.class_name)
    info = await ctx.get(f"/classes/{row['id']}")
    parts: dict[str, Any] = {"class": info}
    warnings: list[str] = []
    definitions: dict[str, Any] = {}
    if ctx.has("ATTENDANCE_READ"):
        att = await ctx.get(f"/classes/{row['id']}/attendance", view="summary")
        pcts = [
            float(s["attendance_pct"]) for s in att["students"] if s["attendance_pct"] is not None
        ]
        parts["attendance"] = {
            "students_with_data": len(pcts),
            "average_pct": f"{sum(pcts) / len(pcts):.2f}" if pcts else None,
            "lowest_pct": f"{min(pcts):.2f}" if pcts else None,
            "no_data_students": att.get("no_data_students", 0),
        }
        definitions.update(range=att.get("range"), formula=att.get("definition"))
    if ctx.has("INVOICE_READ"):
        fees = await ctx.get("/fees/pending", **{"class": info["display_name"]}, limit=1)
        parts["fees"] = fees.get("totals")
        definitions["fees"] = fees.get("definition")
    if len(parts) == 1:
        warnings.append("Your role may only see basic class information.")
    return envelope.build(
        f"Class {info.get('display_name')}: strength {info.get('strength')}.",
        cap=ctx.cap,
        counts={"strength": info.get("strength")},
        preview=[parts],
        definitions_applied=definitions,
        warnings=warnings,
    )


# ------------------------------------------------------------------ get_result_page
class ResultPageIn(ToolInput):
    result_set_id: uuid.UUID
    cursor: Annotated[str, Field(max_length=200)] | None = None
    limit: Limit = 10


async def get_result_page(ctx: ToolContext, a: ResultPageIn) -> dict[str, Any]:
    d = await ctx.get(
        f"/result-sets/{a.result_set_id}/page", cursor=a.cursor, limit=min(a.limit, ctx.cap)
    )
    nxt = (d.get("page") or {}).get("next_cursor")
    return envelope.build(
        f"{len(d['items'])} row(s) on this page.",
        cap=ctx.cap,
        counts={"returned": len(d["items"]), "matched": (d.get("totals") or {}).get("matched")},
        preview=d["items"],
        result_set_id=str(a.result_set_id),
        definitions_applied={"range": d.get("range"), "formula": d.get("definition")},
        extra={"next_cursor": nxt},
        next_step_hint="Pass next_cursor to see the next page." if nxt else None,
    )
