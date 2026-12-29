from __future__ import annotations

import app.models  # noqa: F401
from app.db.base import Base
from sqlalchemy import Float, Numeric

EXPECTED_TABLES = {
    "users", "refresh_tokens", "staff", "academic_years", "classes", "teacher_class_assignments",
    "students", "enrollments", "parents", "student_parents", "school_settings", "school_holidays",
    "attendance_sessions", "attendance_records", "attendance_edits", "fee_types", "fee_structures",
    "invoices", "invoice_lines", "payments", "refunds", "audit_logs", "pending_actions",
    "result_sets", "report_jobs", "chat_sessions", "chat_messages",
}  # fmt: skip
MONEY_COLUMNS = {
    ("fee_structures", "amount"), ("invoices", "discount_amount"), ("invoice_lines", "amount"),
    ("payments", "amount"), ("refunds", "amount"),
}  # fmt: skip


def test_every_k1_table_is_modelled() -> None:
    assert set(Base.metadata.tables) == EXPECTED_TABLES


def test_money_is_numeric_12_2_and_no_float_anywhere() -> None:
    for table in Base.metadata.tables.values():
        for column in table.columns:
            assert not isinstance(column.type, Float), f"{table.name}.{column.name} is a float"
    for table, column in MONEY_COLUMNS:
        col_type = Base.metadata.tables[table].c[column].type
        assert isinstance(col_type, Numeric)
        assert (col_type.precision, col_type.scale) == (12, 2)


def test_no_cascading_deletes_on_financial_attendance_or_audit_data() -> None:
    allowed = {  # (table, referred table) -> rule, documented in the models
        ("chat_messages", "chat_sessions"): "CASCADE",
        ("pending_actions", "chat_sessions"): "SET NULL",
    }
    for table in Base.metadata.tables.values():
        for fk in table.foreign_key_constraints:
            referred = next(iter(fk.elements)).column.table.name
            expected = allowed.get((table.name, referred), "RESTRICT")
            assert fk.ondelete == expected, f"{table.name} -> {referred}: {fk.ondelete}"
