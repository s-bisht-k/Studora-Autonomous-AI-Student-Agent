"""RBAC-04/05/06/07/08 (unit part): the K2 matrix typed out independently of the code under test."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from app.core.permissions import (
    AUDITED_PERMISSIONS,
    FIELD_RULES,
    Actor,
    ForbiddenError,
    Permission,
    Role,
    permissions_for_role,
    project_fields,
)

ALL = {"SUPER_ADMIN", "SCHOOL_ADMIN", "ACCOUNTANT", "TEACHER"}
SA, AD, AC, TE = "SUPER_ADMIN", "SCHOOL_ADMIN", "ACCOUNTANT", "TEACHER"

# K2 table, one row per capability: which roles hold it (teacher "S" rows still count as held;
# scoping is tested separately).
K2: dict[str, set[str]] = {
    "USER_MANAGE": {SA},
    "AUDIT_READ": {SA},
    "STAFF_DIRECTORY_READ": {SA, AD},
    "STAFF_OWN_READ": {TE},
    "CLASS_READ": {SA, AD, TE},
    "CLASS_READ_BASIC": {AC},
    "STUDENT_READ": {SA, AD, TE},
    "STUDENT_READ_BILLING": {AC},
    "STUDENT_WRITE": {SA, AD},
    "STUDENT_SENSITIVE_READ": {SA, AD},
    "PARENT_READ": {SA, AD},
    "ATTENDANCE_READ": {SA, AD, TE},
    "ATTENDANCE_WRITE": {SA, AD, TE},
    "ATTENDANCE_EDIT_BEYOND_WINDOW": {SA, AD},
    "FEE_STRUCTURE_READ": {SA, AD, AC},
    "FEE_STRUCTURE_WRITE": {SA, AC},
    "INVOICE_READ": {SA, AD, AC},
    "INVOICE_WRITE": {SA, AC},
    "PAYMENT_READ": {SA, AD, AC},
    "PAYMENT_RECORD": {SA, AC},
    "PAYMENT_REVERSE": {SA, AC},
    "DASHBOARD_READ": ALL,
    "FIND_STUDENTS_ATTENDANCE": {SA, AD, TE},
    "FIND_STUDENTS_FEES": {SA, AD, AC},
    "FIND_STUDENTS_COMBINED": {SA, AD},
    "REPORT_STUDENT_LIST": ALL,
    "REPORT_ATTENDANCE": {SA, AD, TE},
    "REPORT_FEES": {SA, AD, AC},
    "REPORT_COMBINED": {SA, AD},
    "REPORT_CLASS_SUMMARY": ALL,
    "CHAT_USE": ALL,
    "OWN_RESOURCES_USE": ALL,
}


def test_every_permission_is_in_the_k2_table_and_vice_versa() -> None:
    assert {p.value for p in Permission} == set(K2)


@pytest.mark.parametrize("name", sorted(K2))
@pytest.mark.parametrize("role", sorted(ALL))
def test_role_permission_matrix_matches_k2(name: str, role: str) -> None:
    held = Permission(name) in permissions_for_role(Role(role))
    assert held == (role in K2[name]), f"{role} / {name}"


def test_school_admin_can_record_payment_only_when_configured() -> None:
    assert Permission.PAYMENT_RECORD not in permissions_for_role(Role.SCHOOL_ADMIN)
    on = permissions_for_role(Role.SCHOOL_ADMIN, school_admin_can_record_payment=True)
    assert Permission.PAYMENT_RECORD in on
    # the flag must not widen any other role
    assert permissions_for_role(
        Role.TEACHER, school_admin_can_record_payment=True
    ) == permissions_for_role(Role.TEACHER)


def test_audited_permissions_match_k2_A_rows() -> None:
    assert {p.value for p in AUDITED_PERMISSIONS} == {
        "USER_MANAGE", "AUDIT_READ", "STUDENT_SENSITIVE_READ", "PARENT_READ",
        "ATTENDANCE_EDIT_BEYOND_WINDOW", "PAYMENT_RECORD", "PAYMENT_REVERSE",
    }  # fmt: skip


# ----------------------------------------------------------------------------- fields
def _actor(role: Role) -> Actor:
    return Actor(uuid.uuid4(), role, "x@school.test", permissions_for_role(role))


STUDENT: dict[str, Any] = {
    "id": "1", "admission_number": "A1", "full_name": "Fake Name", "class": "8", "section": "A",
    "roll_number": 3, "status": "ACTIVE", "admission_date": "2024-04-01", "gender": "F",
    "date_of_birth": "2015-01-01", "address": "1 Test Road", "internal_notes": "note",
    "attendance_pct": "80.00", "eligible_days": 10, "present_days": 8, "absent_days": 2,
    "late_days": 0, "excused_days": 0, "total_invoiced": "100.00", "total_paid": "50.00",
    "total_refunded": "0.00", "outstanding": "50.00", "overdue_outstanding": "0.00",
    "pending_invoices": 1, "secret_unlisted": "boom",
}  # fmt: skip
BASIC = {"id", "admission_number", "full_name", "class", "section", "status"}
ATT = {
    "attendance_pct",
    "eligible_days",
    "present_days",
    "absent_days",
    "late_days",
    "excused_days",
}
BILL = {
    "total_invoiced",
    "total_paid",
    "total_refunded",
    "outstanding",
    "overdue_outstanding",
    "pending_invoices",
}
SENS = {"date_of_birth", "address", "internal_notes"}
EXPECTED_STUDENT: dict[str, set[str]] = {
    SA: BASIC | {"roll_number", "admission_date", "gender"} | SENS | ATT | BILL,
    AD: BASIC | {"roll_number", "admission_date", "gender"} | SENS | ATT | BILL,
    AC: BASIC | BILL,
    TE: BASIC | {"roll_number"} | ATT,
}


@pytest.mark.parametrize("role", sorted(ALL))
def test_student_field_matrix(role: str) -> None:
    projected = project_fields(_actor(Role(role)), "student", STUDENT)
    assert set(projected.data) == EXPECTED_STUDENT[role]
    assert "secret_unlisted" not in projected.data  # unknown fields are dropped, not passed through


def test_accountant_cannot_see_attendance_or_sensitive_fields() -> None:
    data = project_fields(_actor(Role.ACCOUNTANT), "student", STUDENT).data
    assert not (set(data) & (ATT | SENS))


def test_teacher_cannot_see_fees_or_sensitive_fields() -> None:
    data = project_fields(_actor(Role.TEACHER), "student", STUDENT).data
    assert not (set(data) & (BILL | SENS | {"admission_date"}))


def test_sensitive_fields_are_reported_for_auditing() -> None:
    admin = project_fields(_actor(Role.SCHOOL_ADMIN), "student", STUDENT)
    assert admin.audited_fields == ("address", "date_of_birth", "internal_notes")
    assert project_fields(_actor(Role.TEACHER), "student", STUDENT).audited_fields == ()
    no_notes = project_fields(
        _actor(Role.SCHOOL_ADMIN), "student", {**STUDENT, "internal_notes": None}
    )
    assert "internal_notes" not in no_notes.audited_fields  # nothing revealed, nothing to audit


@pytest.mark.parametrize("role", [AC, TE])
def test_parent_contact_denied_to_non_admins(role: str) -> None:
    parent = {"full_name": "P", "phone": "9000000001", "email": "p@school.test"}
    assert project_fields(_actor(Role(role)), "parent", parent).data == {}
    admin = project_fields(_actor(Role.SCHOOL_ADMIN), "parent", parent)
    assert set(admin.data) == set(parent) and set(admin.audited_fields) == set(parent)


def test_class_fields_for_accountant_are_basic_only() -> None:
    cls = {
        "id": "1",
        "display_name": "8A",
        "grade": "8",
        "section": "A",
        "strength": 30,
        "class_teacher_name": "T",
    }
    assert set(project_fields(_actor(Role.ACCOUNTANT), "class", cls).data) == {
        "id",
        "display_name",
        "grade",
        "section",
        "strength",
    }
    assert "class_teacher_name" in project_fields(_actor(Role.SCHOOL_ADMIN), "class", cls).data


def test_unknown_resource_is_denied() -> None:
    with pytest.raises(ForbiddenError):
        project_fields(_actor(Role.SUPER_ADMIN), "payroll", {"salary": 1})


def test_every_field_rule_names_only_real_roles() -> None:
    for resource, rules in FIELD_RULES.items():
        for name, rule in rules.items():
            assert rule.roles <= set(Role), (resource, name)
