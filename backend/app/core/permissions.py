"""Central authorization (docs/REFERENCE.md K2). Every later phase must use this module.

Three layers, all deny-by-default:
  1. capability  - does the role hold the Permission at all?          (ROLE_PERMISSIONS)
  2. record      - is *this* record in the actor's scope? (teachers)  (scope_*, assert_can_*)
  3. field       - which columns may the role see?                     (project_fields)
Out-of-scope records answer 404 (never reveal existence); known-but-forbidden capabilities 403.
"""

from __future__ import annotations

import enum
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.school import Enrollment


class Role(enum.StrEnum):
    SUPER_ADMIN = "SUPER_ADMIN"
    SCHOOL_ADMIN = "SCHOOL_ADMIN"
    ACCOUNTANT = "ACCOUNTANT"
    TEACHER = "TEACHER"


class Permission(enum.StrEnum):
    USER_MANAGE = "USER_MANAGE"
    AUDIT_READ = "AUDIT_READ"
    STAFF_DIRECTORY_READ = "STAFF_DIRECTORY_READ"
    STAFF_OWN_READ = "STAFF_OWN_READ"
    CLASS_READ = "CLASS_READ"
    CLASS_READ_BASIC = "CLASS_READ_BASIC"
    STUDENT_READ = "STUDENT_READ"
    STUDENT_READ_BILLING = "STUDENT_READ_BILLING"
    STUDENT_WRITE = "STUDENT_WRITE"
    STUDENT_SENSITIVE_READ = "STUDENT_SENSITIVE_READ"
    PARENT_READ = "PARENT_READ"
    ATTENDANCE_READ = "ATTENDANCE_READ"
    ATTENDANCE_WRITE = "ATTENDANCE_WRITE"
    ATTENDANCE_EDIT_BEYOND_WINDOW = "ATTENDANCE_EDIT_BEYOND_WINDOW"
    FEE_STRUCTURE_READ = "FEE_STRUCTURE_READ"
    FEE_STRUCTURE_WRITE = "FEE_STRUCTURE_WRITE"
    INVOICE_READ = "INVOICE_READ"
    INVOICE_WRITE = "INVOICE_WRITE"
    PAYMENT_READ = "PAYMENT_READ"
    PAYMENT_RECORD = "PAYMENT_RECORD"
    PAYMENT_REVERSE = "PAYMENT_REVERSE"
    DASHBOARD_READ = "DASHBOARD_READ"
    FIND_STUDENTS_ATTENDANCE = "FIND_STUDENTS_ATTENDANCE"
    FIND_STUDENTS_FEES = "FIND_STUDENTS_FEES"
    FIND_STUDENTS_COMBINED = "FIND_STUDENTS_COMBINED"
    REPORT_STUDENT_LIST = "REPORT_STUDENT_LIST"
    REPORT_ATTENDANCE = "REPORT_ATTENDANCE"
    REPORT_FEES = "REPORT_FEES"
    REPORT_COMBINED = "REPORT_COMBINED"
    REPORT_CLASS_SUMMARY = "REPORT_CLASS_SUMMARY"
    CHAT_USE = "CHAT_USE"
    OWN_RESOURCES_USE = "OWN_RESOURCES_USE"


P = Permission
_ALL = frozenset(Role)
_ADMINS = frozenset({Role.SUPER_ADMIN, Role.SCHOOL_ADMIN})
_SA, _AD, _AC, _TE = Role.SUPER_ADMIN, Role.SCHOOL_ADMIN, Role.ACCOUNTANT, Role.TEACHER

# Which roles hold each capability (K2). Teacher rows are further limited to assigned classes.
_GRANTS: dict[Permission, frozenset[Role]] = {
    P.USER_MANAGE: frozenset({_SA}),
    P.AUDIT_READ: frozenset({_SA}),
    P.STAFF_DIRECTORY_READ: _ADMINS,
    P.STAFF_OWN_READ: frozenset({_TE}),
    P.CLASS_READ: frozenset({_SA, _AD, _TE}),
    P.CLASS_READ_BASIC: frozenset({_AC}),
    P.STUDENT_READ: frozenset({_SA, _AD, _TE}),
    P.STUDENT_READ_BILLING: frozenset({_AC}),
    P.STUDENT_WRITE: _ADMINS,
    P.STUDENT_SENSITIVE_READ: _ADMINS,
    P.PARENT_READ: _ADMINS,
    P.ATTENDANCE_READ: frozenset({_SA, _AD, _TE}),
    P.ATTENDANCE_WRITE: frozenset({_SA, _AD, _TE}),
    P.ATTENDANCE_EDIT_BEYOND_WINDOW: _ADMINS,
    P.FEE_STRUCTURE_READ: frozenset({_SA, _AD, _AC}),
    P.FEE_STRUCTURE_WRITE: frozenset({_SA, _AC}),
    P.INVOICE_READ: frozenset({_SA, _AD, _AC}),
    P.INVOICE_WRITE: frozenset({_SA, _AC}),
    P.PAYMENT_READ: frozenset({_SA, _AD, _AC}),
    P.PAYMENT_RECORD: frozenset({_SA, _AC}),  # SCHOOL_ADMIN only via config, see below
    P.PAYMENT_REVERSE: frozenset({_SA, _AC}),
    P.DASHBOARD_READ: _ALL,
    P.FIND_STUDENTS_ATTENDANCE: frozenset({_SA, _AD, _TE}),
    P.FIND_STUDENTS_FEES: frozenset({_SA, _AD, _AC}),
    P.FIND_STUDENTS_COMBINED: _ADMINS,
    P.REPORT_STUDENT_LIST: _ALL,
    P.REPORT_ATTENDANCE: frozenset({_SA, _AD, _TE}),
    P.REPORT_FEES: frozenset({_SA, _AD, _AC}),
    P.REPORT_COMBINED: _ADMINS,
    P.REPORT_CLASS_SUMMARY: _ALL,
    P.CHAT_USE: _ALL,
    P.OWN_RESOURCES_USE: _ALL,
}
if set(_GRANTS) != set(Permission):  # import-time guard: a new Permission must get a grant row
    raise RuntimeError("every Permission needs a grant row in _GRANTS")

ROLE_PERMISSIONS: Mapping[Role, frozenset[Permission]] = {
    role: frozenset(p for p, roles in _GRANTS.items() if role in roles) for role in Role
}

# Reads/actions that must always leave an audit row (K2 "A").
AUDITED_PERMISSIONS = frozenset(
    {
        P.USER_MANAGE,
        P.AUDIT_READ,
        P.STUDENT_SENSITIVE_READ,
        P.PARENT_READ,
        P.ATTENDANCE_EDIT_BEYOND_WINDOW,
        P.PAYMENT_RECORD,
        P.PAYMENT_REVERSE,
    }
)


def permissions_for_role(
    role: Role, *, school_admin_can_record_payment: bool = False
) -> frozenset[Permission]:
    """Capabilities of a role, including the one configuration-controlled exception."""
    perms = ROLE_PERMISSIONS[role]
    if role is Role.SCHOOL_ADMIN and school_admin_can_record_payment:
        perms = perms | {P.PAYMENT_RECORD}
    return perms


@dataclass(frozen=True)
class Actor:
    """The authenticated caller. Built only from a verified token + the database."""

    user_id: uuid.UUID
    role: Role
    email: str
    permissions: frozenset[Permission]
    assigned_class_ids: frozenset[uuid.UUID] = field(default_factory=frozenset)
    mfa_pending: bool = False

    def has(self, permission: Permission) -> bool:
        return permission in self.permissions

    @property
    def is_scoped(self) -> bool:
        """Teachers only see their assigned classes."""
        return self.role is Role.TEACHER


class NotFoundError(AppError):
    """Record absent OR outside the actor's scope: deliberately indistinguishable."""

    def __init__(self, message: str = "Resource not found.") -> None:
        super().__init__("NOT_FOUND", message, 404)


class ForbiddenError(AppError):
    """The capability exists but this role does not hold it."""

    def __init__(self, message: str = "You do not have permission to do this.") -> None:
        super().__init__("FORBIDDEN", message, 403)


def ensure(actor: Actor, permission: Permission) -> None:
    """Raise 403 unless the actor holds the capability (use inside services)."""
    if not actor.has(permission):
        raise ForbiddenError


# ---------------------------------------------------------------- record-level scope


def scope_students(actor: Actor, stmt: Select[Any], student_id_column: Any) -> Select[Any]:
    """Restrict a statement to students the actor may see.

    Teachers: only students currently enrolled in an assigned class. A teacher with no
    assignments sees nothing. Other roles are unrestricted here (capability is checked first).
    """
    if not actor.is_scoped:
        return stmt
    visible = select(Enrollment.student_id).where(Enrollment.class_id.in_(actor.assigned_class_ids))
    return stmt.where(student_id_column.in_(visible))


def scope_classes(actor: Actor, stmt: Select[Any], class_id_column: Any) -> Select[Any]:
    """Restrict a statement to classes the actor may see."""
    if not actor.is_scoped:
        return stmt
    return stmt.where(class_id_column.in_(actor.assigned_class_ids))


def assert_can_access_class(actor: Actor, class_id: uuid.UUID) -> None:
    """404 when a scoped actor asks for a class that is not theirs."""
    if actor.is_scoped and class_id not in actor.assigned_class_ids:
        raise NotFoundError("Class not found.")


async def assert_can_access_student(
    actor: Actor, session: AsyncSession, student_id: uuid.UUID
) -> None:
    """404 when a scoped actor asks for a student outside their classes."""
    if not actor.is_scoped:
        return
    found = await session.scalar(
        select(Enrollment.id)
        .where(
            Enrollment.student_id == student_id, Enrollment.class_id.in_(actor.assigned_class_ids)
        )
        .limit(1)
    )
    if found is None:
        raise NotFoundError("Student not found.")


# ---------------------------------------------------------------- field-level projection


@dataclass(frozen=True)
class FieldRule:
    roles: frozenset[Role]
    audited: bool = False


def _rule(roles: Iterable[Role], audited: bool = False) -> FieldRule:
    return FieldRule(frozenset(roles), audited)


_STUDENT_FIELDS: dict[str, FieldRule] = {
    **{
        f: _rule(Role)
        for f in ("id", "admission_number", "full_name", "class", "section", "status")
    },
    "roll_number": _rule({_SA, _AD, _TE}),
    "admission_date": _rule({_SA, _AD}),
    "gender": _rule({_SA, _AD}),  # not listed in K2: kept admin-only (deny by default)
    **{f: _rule({_SA, _AD}, audited=True) for f in ("date_of_birth", "address", "internal_notes")},
    **{
        f: _rule({_SA, _AD, _TE})
        for f in (
            "attendance_pct", "eligible_days", "present_days",
            "absent_days", "late_days", "excused_days",
        )
    },
    **{
        f: _rule({_SA, _AD, _AC})
        for f in (
            "total_invoiced", "total_paid", "total_refunded", "outstanding",
            "overdue_outstanding", "pending_invoices",
        )
    },
}  # fmt: skip
_PARENT_FIELDS: dict[str, FieldRule] = {
    f: _rule({_SA, _AD}, audited=True)
    for f in ("full_name", "phone", "email", "address", "relationship", "is_primary_contact")
}
_CLASS_FIELDS: dict[str, FieldRule] = {
    **{f: _rule(Role) for f in ("id", "grade", "section", "display_name", "strength")},
    **{f: _rule({_SA, _AD}) for f in ("class_teacher_name", "is_active")},
}
FIELD_RULES: Mapping[str, Mapping[str, FieldRule]] = {
    "student": _STUDENT_FIELDS,
    "parent": _PARENT_FIELDS,
    "class": _CLASS_FIELDS,
}


@dataclass(frozen=True)
class Projected:
    """Allowed fields plus the audited ones that were actually returned."""

    data: dict[str, Any]
    audited_fields: tuple[str, ...]


def project_fields(actor: Actor, resource: str, obj: Mapping[str, Any]) -> Projected:
    """Keep only fields this role may see. Unknown resource: denied; unknown field: dropped."""
    rules = FIELD_RULES.get(resource)
    if rules is None:
        raise ForbiddenError
    data: dict[str, Any] = {}
    audited: list[str] = []
    for name, value in obj.items():
        rule = rules.get(name)
        if rule is None or actor.role not in rule.roles:
            continue
        data[name] = value
        if rule.audited and value is not None:
            audited.append(name)
    return Projected(data=data, audited_fields=tuple(sorted(audited)))


# ---------------------------------------------------------------- route registry (deny by default)


@dataclass(frozen=True)
class PermissionMarker:
    """Attached to a dependency by ``require`` so routes can be inspected for a declaration."""

    permissions: tuple[Permission, ...]
    any_of: bool = False
    allow_mfa_pending: bool = False


MARKER_ATTR = "__permission_marker__"

# Routes that are intentionally reachable without a bearer token. Everything else must declare
# a permission via ``require(...)``; an undeclared route is rejected at request time (INV-8).
PUBLIC_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/healthz"),
        ("GET", "/readyz"),
        ("GET", "/metrics"),  # guarded by METRICS_TOKEN inside the handler; 404 when unset
        ("POST", "/api/v1/auth/login"),
        ("POST", "/api/v1/auth/refresh"),  # authenticated by the refresh cookie instead
    }
)


def find_marker(route: Any) -> PermissionMarker | None:
    """Return the permission declaration of a FastAPI route, searching its dependency tree."""
    dependant = getattr(route, "dependant", None)
    if dependant is None:
        return None
    stack = list(dependant.dependencies)
    while stack:
        dep = stack.pop()
        marker = getattr(dep.call, MARKER_ATTR, None)
        if isinstance(marker, PermissionMarker):
            return marker
        stack.extend(dep.dependencies)
    return None


def route_is_declared(route: Any, method: str) -> bool:
    """True when the route is public by design or declares a permission."""
    return (method, route.path) in PUBLIC_ROUTES or find_marker(route) is not None


def iter_api_routes(app: Any) -> list[Any]:
    """Flatten the app's routes, including routers added with ``include_router``.

    Newer FastAPI keeps included routers lazily; their "effective" routes carry the full path,
    methods and dependency tree that this module inspects.
    """
    found: list[Any] = []

    def walk(routes: Iterable[Any]) -> None:
        for route in routes:
            children = getattr(route, "effective_candidates", None)
            if callable(children):
                walk(children())
            elif getattr(route, "dependant", None) is not None and getattr(route, "methods", None):
                found.append(route)

    walk(app.router.routes)
    return found
