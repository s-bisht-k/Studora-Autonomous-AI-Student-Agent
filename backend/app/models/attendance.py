"""Attendance register: one session per (class, date), one record per student."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models._common import (
    ATTENDANCE_STATUSES,
    created_at_column,
    one_of,
    pk_column,
)


class AttendanceSession(Base):
    __tablename__ = "attendance_sessions"
    __table_args__ = (
        UniqueConstraint("class_id", "attendance_date", name="uq_attendance_sessions_class_date"),
        Index("ix_attendance_sessions_attendance_date", "attendance_date"),
    )

    id: Mapped[uuid.UUID] = pk_column()
    class_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("classes.id", ondelete="RESTRICT"), nullable=False
    )
    attendance_date: Mapped[date] = mapped_column(Date, nullable=False)
    marked_by_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_column()


class AttendanceRecord(Base):
    __tablename__ = "attendance_records"
    __table_args__ = (
        UniqueConstraint("session_id", "student_id", name="uq_attendance_records_session_student"),
        # Student-centric lookups (percentage per student) read this index only.
        Index("ix_attendance_records_student_id_session_id", "student_id", "session_id"),
        one_of("status", ATTENDANCE_STATUSES, "status_valid"),
    )

    id: Mapped[uuid.UUID] = pk_column()
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("attendance_sessions.id", ondelete="RESTRICT"), nullable=False
    )
    student_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("students.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    remark: Mapped[str | None] = mapped_column(Text)


class AttendanceEdit(Base):
    """Old -> new value of every change to a record (audit trail)."""

    __tablename__ = "attendance_edits"
    __table_args__ = (
        one_of("old_status", ATTENDANCE_STATUSES, "old_status_valid"),
        one_of("new_status", ATTENDANCE_STATUSES, "new_status_valid"),
    )

    id: Mapped[uuid.UUID] = pk_column()
    record_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("attendance_records.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    old_status: Mapped[str] = mapped_column(String(10), nullable=False)
    new_status: Mapped[str] = mapped_column(String(10), nullable=False)
    edited_by: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    reason: Mapped[str | None] = mapped_column(Text)
    edited_at: Mapped[datetime] = created_at_column()
