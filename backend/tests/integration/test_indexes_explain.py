"""DB-08: the hot queries can use the intended indexes.

On a tiny table the planner may rightly prefer a sequential scan, so each test turns
sequential scans off *for that transaction* and asserts the plan uses the named index. That
proves the index exists and matches the query shape. Whether the planner prefers it at the
reference size is measured on the perf dataset in Phase 5.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

pytestmark = pytest.mark.integration

U = "'00000000-0000-0000-0000-000000000001'"
CASES = [
    (
        "admission lookup",
        "SELECT id FROM students WHERE admission_number = '2024-0153'",
        "uq_students_admission_number",
    ),
    (
        "name fragment search",
        "SELECT id FROM students WHERE full_name ILIKE '%ahul%'",
        "ix_students_full_name_trgm",
    ),
    (
        "class roster",
        f"SELECT student_id FROM enrollments WHERE class_id = {U} AND academic_year_id = {U}",
        "ix_enrollments_class_id_academic_year_id",
    ),
    (
        "student's enrolment per year",
        f"SELECT id FROM enrollments WHERE student_id = {U} AND academic_year_id = {U}",
        "uq_enrollments_student_year",
    ),
    (
        "class register for a date",
        f"SELECT id FROM attendance_sessions WHERE class_id = {U} AND attendance_date = '2026-12-01'",
        "uq_attendance_sessions_class_date|ix_attendance_sessions_attendance_date",  # empty table: either is fine
    ),
    (
        "sessions in a date range",
        "SELECT id FROM attendance_sessions WHERE attendance_date BETWEEN '2026-12-01' AND '2026-12-10'",
        "ix_attendance_sessions_attendance_date",
    ),
    (
        "student's attendance history",
        f"SELECT status FROM attendance_records WHERE student_id = {U}",
        "ix_attendance_records_student_id_session_id",
    ),
    (
        "roster of one session",
        f"SELECT student_id FROM attendance_records WHERE session_id = {U}",
        "uq_attendance_records_session_student",
    ),
    (
        "student's invoices",
        f"SELECT id FROM invoices WHERE student_id = {U}",
        "ix_invoices_student_id",
    ),
    (
        "pending invoices by due date",
        "SELECT id FROM invoices WHERE status = 'ISSUED' AND due_date < '2026-12-19'",
        "ix_invoices_due_date_issued",
    ),
    (
        "invoice by number",
        "SELECT id FROM invoices WHERE invoice_number = 'INV-2026-0042'",
        "uq_invoices_invoice_number",
    ),
    (
        "successful payments of an invoice",
        f"SELECT amount FROM payments WHERE invoice_id = {U} AND status = 'SUCCESS'",
        "ix_payments_invoice_id_status",
    ),
    (
        "idempotent replay",
        "SELECT id FROM payments WHERE idempotency_key = 'abc'",
        "uq_payments_idempotency_key",
    ),
    (
        "collection by date",
        "SELECT amount FROM payments WHERE payment_date BETWEEN '2026-12-01' AND '2026-12-31'",
        "ix_payments_payment_date",
    ),
    (
        "audit by actor and time",
        f"SELECT id FROM audit_logs WHERE actor_user_id = {U} ORDER BY created_at DESC",
        "ix_audit_logs_actor_user_id_created_at",
    ),
    (
        "audit by resource",
        "SELECT id FROM audit_logs WHERE resource_type = 'student' AND resource_id = 'x'",
        "ix_audit_logs_resource_type_resource_id",
    ),
    (
        "a user's pending actions",
        f"SELECT id FROM pending_actions WHERE user_id = {U} AND status = 'PENDING'",
        "ix_pending_actions_user_id_status_expires_at",
    ),
    (
        "worker claims queued jobs",
        "SELECT id FROM report_jobs WHERE status = 'QUEUED' ORDER BY created_at",
        "ix_report_jobs_status_created_at",
    ),
    (
        "a user's result sets",
        f"SELECT id FROM result_sets WHERE owner_user_id = {U} AND expires_at > now()",
        "ix_result_sets_owner_user_id_expires_at",
    ),
]


@pytest.mark.parametrize(("label", "sql", "index"), CASES, ids=[c[0] for c in CASES])
async def test_hot_query_can_use_its_index(
    conn: AsyncConnection, label: str, sql: str, index: str
) -> None:
    await conn.execute(text("SET LOCAL enable_seqscan = off"))
    plan = "\n".join(row[0] for row in await conn.execute(text("EXPLAIN " + sql)))
    assert any(name in plan for name in index.split("|")), (
        f"{label}: expected {index} in plan:\n{plan}"
    )
