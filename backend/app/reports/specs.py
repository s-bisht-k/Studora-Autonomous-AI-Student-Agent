"""Report templates (K5): typed specs, column catalogue, role policy.

A request is a ``ReportSpec`` (discriminated by ``report_type``). Every spec forbids unknown fields
(INV-3: no ``user_id``/``role``), and ``columns``/``sort`` are allow-listed per template and per
role. Disallowed columns are *rejected with a message*, never silently dropped or included.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.core.errors import AppError
from app.core.permissions import Actor, Permission, Role

SUPER, ADMIN, ACC, TEACHER = Role.SUPER_ADMIN, Role.SCHOOL_ADMIN, Role.ACCOUNTANT, Role.TEACHER
ADMINS = frozenset({SUPER, ADMIN})
CLASS_RE = r"^[A-Za-z0-9 \-]{1,20}$"
MONEY_RE = r"^[0-9]{1,12}(\.[0-9]{1,2})?$"
PCT = Annotated[float, Field(ge=0, le=100)]


@dataclass(frozen=True)
class Col:
    key: str
    header: str
    kind: str  # text | int | date | money | pct
    width: int = 16
    roles: frozenset[Role] | None = None  # None = every role that may run the template
    sensitive: bool = False  # admin-only and audited
    default: bool = True


@dataclass(frozen=True)
class Template:
    report_type: str
    title: str
    permission: Permission
    columns: tuple[Col, ...]
    sorts: tuple[str, ...]
    default_sort: str
    money_totals: tuple[str, ...] = ()  # summed into the Summary sheet (computed in Python)

    def col(self, key: str) -> Col:
        return next(c for c in self.columns if c.key == key)


def _c(key: str, header: str, kind: str, width: int = 16, **kw: Any) -> Col:
    return Col(key, header, kind, width, **kw)


TEMPLATES: dict[str, Template] = {
    t.report_type: t
    for t in (
        Template(
            "STUDENT_LIST", "Student list", Permission.REPORT_STUDENT_LIST,
            (
                _c("admission_number", "Admission No", "text", 16),
                _c("full_name", "Student Name", "text", 28),
                _c("class", "Class", "text", 8),
                _c("section", "Section", "text", 9),
                _c("roll_number", "Roll No", "int", 9, roles=frozenset({SUPER, ADMIN, TEACHER})),
                _c("status", "Status", "text", 12),
                _c("admission_date", "Admission Date", "date", 16, roles=ADMINS, default=False),
                _c("date_of_birth", "Date of Birth", "date", 16, roles=ADMINS, sensitive=True, default=False),
                _c("parent_name", "Parent Name", "text", 26, roles=ADMINS, sensitive=True, default=False),
                _c("parent_phone", "Parent Phone", "text", 16, roles=ADMINS, sensitive=True, default=False),
            ),
            ("class", "admission_number", "full_name"), "class",
        ),
        Template(
            "ATTENDANCE_STUDENT", "Student attendance", Permission.REPORT_ATTENDANCE,
            (
                _c("admission_number", "Admission No", "text", 16),
                _c("full_name", "Student Name", "text", 28),
                _c("class", "Class", "text", 8),
                _c("section", "Section", "text", 9),
                _c("eligible_days", "Eligible Days", "int", 14),
                _c("present_days", "Present Days", "int", 13),
                _c("absent_days", "Absent Days", "int", 13),
                _c("late_days", "Late Days", "int", 11),
                _c("excused_days", "Excused Days", "int", 13),
                _c("attendance_pct", "Attendance %", "pct", 13),
            ),
            ("class", "admission_number", "full_name", "attendance_pct"), "class",
        ),
        Template(
            "ATTENDANCE_CLASSWISE", "Class-wise attendance", Permission.REPORT_ATTENDANCE,
            (
                _c("class", "Class", "text", 8),
                _c("section", "Section", "text", 9),
                _c("students", "Students", "int", 10),
                _c("sessions_marked", "Registers Marked", "int", 17),
                _c("avg_attendance_pct", "Avg Attendance %", "pct", 17),
                _c("students_below_threshold", "Students Below Threshold", "int", 25),
            ),
            ("class", "avg_attendance_pct"), "class",
        ),
        Template(
            "PENDING_FEES", "Pending fees", Permission.REPORT_FEES,
            (
                _c("admission_number", "Admission No", "text", 16),
                _c("full_name", "Student Name", "text", 28),
                _c("class", "Class", "text", 8),
                _c("section", "Section", "text", 9),
                _c("invoice_number", "Invoice No", "text", 18),
                _c("fee_period", "Fee Period", "text", 16),
                _c("due_date", "Due Date", "date", 14),
                _c("net_amount", "Net Amount (INR)", "money", 18),
                _c("paid_amount", "Paid (INR)", "money", 16),
                _c("outstanding", "Outstanding (INR)", "money", 18),
                _c("days_overdue", "Days Overdue", "int", 13),
                _c("status", "Status", "text", 16),
            ),
            ("due_date", "outstanding", "admission_number", "class"), "due_date",
            money_totals=("net_amount", "paid_amount", "outstanding"),
        ),
        Template(
            "FEE_COLLECTION", "Fee collection", Permission.REPORT_FEES,
            (
                _c("group", "Group", "text", 20),
                _c("invoiced", "Invoiced (INR)", "money", 18),
                _c("collected", "Collected (INR)", "money", 18),
                _c("refunded", "Refunded (INR)", "money", 16),
                _c("net_collected", "Net Collected (INR)", "money", 20),
                _c("outstanding", "Outstanding (INR)", "money", 18),
            ),
            ("group", "collected"), "group",
            money_totals=("invoiced", "collected", "refunded", "net_collected", "outstanding"),
        ),
        Template(
            "STUDENT_ATTENDANCE_AND_FEES", "Attendance and fees", Permission.REPORT_COMBINED,
            (
                _c("admission_number", "Admission No", "text", 16),
                _c("full_name", "Student Name", "text", 28),
                _c("class", "Class", "text", 8),
                _c("section", "Section", "text", 9),
                _c("attendance_pct", "Attendance %", "pct", 13),
                _c("eligible_days", "Eligible Days", "int", 14),
                _c("total_invoiced", "Invoiced (INR)", "money", 16),
                _c("total_paid", "Paid (INR)", "money", 16),
                _c("outstanding", "Outstanding (INR)", "money", 18),
            ),
            ("class", "admission_number", "full_name", "attendance_pct", "outstanding"), "class",
            money_totals=("total_invoiced", "total_paid", "outstanding"),
        ),
        Template(
            "CLASS_SUMMARY", "Class summary", Permission.REPORT_CLASS_SUMMARY,
            (
                _c("class", "Class", "text", 8),
                _c("section", "Section", "text", 9),
                _c("strength", "Strength", "int", 10),
                _c("avg_attendance_pct", "Avg Attendance %", "pct", 17, roles=frozenset({SUPER, ADMIN, TEACHER})),
                _c("pending_invoices", "Pending Invoices", "int", 17, roles=frozenset({SUPER, ADMIN, ACC})),
                _c("pending_amount", "Pending Amount (INR)", "money", 21, roles=frozenset({SUPER, ADMIN, ACC})),
            ),
            ("class", "avg_attendance_pct", "pending_amount"), "class",
            money_totals=("pending_amount",),
        ),
    )
}  # fmt: skip


# ------------------------------------------------------------------ specs
class _Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, populate_by_name=True)
    columns: list[str] | None = Field(default=None, max_length=20)
    sort: str | None = Field(default=None, max_length=40)
    descending: bool = False
    format: Literal["xlsx"] = "xlsx"


class StudentListSpec(_Spec):
    report_type: Literal["STUDENT_LIST"]
    class_name: str | None = Field(default=None, alias="class", pattern=CLASS_RE)
    status: Literal["ACTIVE", "INACTIVE", "TRANSFERRED", "GRADUATED"] | None = None
    academic_year: str | None = Field(default=None, max_length=20)


class AttendanceStudentSpec(_Spec):
    report_type: Literal["ATTENDANCE_STUDENT"]
    date_from: date | None = None
    date_to: date | None = None
    class_name: str | None = Field(default=None, alias="class", pattern=CLASS_RE)
    below: PCT | None = None
    above: PCT | None = None


class AttendanceClasswiseSpec(_Spec):
    report_type: Literal["ATTENDANCE_CLASSWISE"]
    date_from: date | None = None
    date_to: date | None = None
    threshold: PCT = 75.0


class PendingFeesSpec(_Spec):
    report_type: Literal["PENDING_FEES"]
    class_name: str | None = Field(default=None, alias="class", pattern=CLASS_RE)
    outstanding_min: str | None = Field(default=None, pattern=MONEY_RE)
    outstanding_max: str | None = Field(default=None, pattern=MONEY_RE)
    overdue_only: bool = False
    due_from: date | None = None
    due_to: date | None = None


class FeeCollectionSpec(_Spec):
    report_type: Literal["FEE_COLLECTION"]
    date_from: date | None = None
    date_to: date | None = None
    group_by: Literal["day", "month", "class", "fee_type", "method"] = "month"


class AttendanceAndFeesSpec(_Spec):
    report_type: Literal["STUDENT_ATTENDANCE_AND_FEES"]
    date_from: date | None = None
    date_to: date | None = None
    attendance_below: PCT | None = None
    fee_status: Literal["any", "pending", "overdue"] = "any"
    outstanding_min: str | None = Field(default=None, pattern=MONEY_RE)
    class_name: str | None = Field(default=None, alias="class", pattern=CLASS_RE)


class ClassSummarySpec(_Spec):
    report_type: Literal["CLASS_SUMMARY"]
    class_name: str | None = Field(default=None, alias="class", pattern=CLASS_RE)
    date_from: date | None = None
    date_to: date | None = None


ReportSpec = Annotated[
    StudentListSpec
    | AttendanceStudentSpec
    | AttendanceClasswiseSpec
    | PendingFeesSpec
    | FeeCollectionSpec
    | AttendanceAndFeesSpec
    | ClassSummarySpec,
    Field(discriminator="report_type"),
]
SPEC_ADAPTER: TypeAdapter[Any] = TypeAdapter(ReportSpec)


# ------------------------------------------------------------------ role policy
def allowed_columns(template: Template, actor: Actor) -> list[Col]:
    return [c for c in template.columns if c.roles is None or actor.role in c.roles]


def default_columns(template: Template, actor: Actor) -> list[Col]:
    return [c for c in allowed_columns(template, actor) if c.default]


def resolve_columns(template: Template, actor: Actor, requested: list[str] | None) -> list[Col]:
    """Requested columns, or the role's defaults. Anything not allowed is rejected with the allowed set."""
    allowed = allowed_columns(template, actor)
    if not requested:
        return [c for c in allowed if c.default]
    known = {c.key for c in template.columns}
    allowed_keys = [c.key for c in allowed]
    unknown = [k for k in requested if k not in known]
    if unknown:
        raise AppError(
            "UNKNOWN_COLUMN",
            f"Unknown column(s): {', '.join(unknown)}. Choose from: {', '.join(allowed_keys)}.",
            422,
        )
    denied = [k for k in requested if k not in allowed_keys]
    if denied:
        raise AppError(
            "COLUMN_NOT_ALLOWED",
            f"Your role may not export: {', '.join(denied)}. Allowed columns: {', '.join(allowed_keys)}.",
            403,
        )
    if len(set(requested)) != len(requested):
        raise AppError("DUPLICATE_COLUMN", "A column was listed twice.", 422)
    return [template.col(k) for k in requested]


def resolve_sort(template: Template, sort: str | None, columns: list[Col]) -> str:
    key = sort or template.default_sort
    if key not in template.sorts:
        raise AppError("INVALID_SORT", f"Sort by one of: {', '.join(template.sorts)}.", 422)
    return key


def spec_hash(normalized: dict[str, Any], owner_id: str) -> str:
    """Stable hash of the *resolved* request (defaults filled in) plus the owner, for dedupe."""
    blob = json.dumps({"owner": owner_id, "spec": normalized}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()
