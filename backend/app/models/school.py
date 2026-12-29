"""School configuration, classes, students, parents."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models._common import (
    GRADES,
    STUDENT_STATUSES,
    created_at_column,
    one_of,
    pk_column,
    updated_at_column,
)


class SchoolSettings(Base):
    """Single-row table (D-02): id is always 1."""

    __tablename__ = "school_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="single_row"),
        CheckConstraint("late_weight >= 0 AND late_weight <= 1", name="late_weight_range"),
        CheckConstraint("teacher_attendance_edit_days >= 0", name="edit_days_nonneg"),
        CheckConstraint("report_max_rows > 0", name="report_rows_positive"),
        CheckConstraint("report_max_date_range_days > 0", name="report_range_positive"),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, server_default=text("1"))
    school_name: Mapped[str] = mapped_column(String(200), nullable=False, server_default="School")
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, server_default="Asia/Kolkata")
    late_weight: Mapped[Decimal] = mapped_column(
        Numeric(4, 3), nullable=False, server_default=text("1.0")
    )
    excused_counts_in_denominator: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    teacher_attendance_edit_days: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("2")
    )
    allow_overpayment: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    report_max_rows: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("200000")
    )
    report_max_date_range_days: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("400")
    )
    updated_at: Mapped[datetime] = updated_at_column()


class SchoolHoliday(Base):
    __tablename__ = "school_holidays"

    id: Mapped[uuid.UUID] = pk_column()
    holiday_date: Mapped[date] = mapped_column("date", Date, nullable=False, unique=True)
    description: Mapped[str] = mapped_column(String(200), nullable=False)
    is_working_override: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )


class AcademicYear(Base):
    __tablename__ = "academic_years"
    __table_args__ = (
        CheckConstraint("start_date < end_date", name="dates_ordered"),
        # At most one current year.
        Index(
            "uq_academic_years_single_current",
            "is_current",
            unique=True,
            postgresql_where=text("is_current"),
        ),
    )

    id: Mapped[uuid.UUID] = pk_column()
    label: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))


class SchoolClass(Base):
    __tablename__ = "classes"
    __table_args__ = (
        one_of("grade", GRADES, "grade_valid"),
        UniqueConstraint(
            "grade", "section", "academic_year_id", name="uq_classes_grade_section_year"
        ),
    )

    id: Mapped[uuid.UUID] = pk_column()
    grade: Mapped[str] = mapped_column(String(10), nullable=False)
    section: Mapped[str] = mapped_column(String(5), nullable=False)
    academic_year_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("academic_years.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    class_teacher_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("staff.id", ondelete="RESTRICT")
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class TeacherClassAssignment(Base):
    __tablename__ = "teacher_class_assignments"
    __table_args__ = (
        UniqueConstraint("teacher_staff_id", "class_id", name="uq_teacher_class_pair"),
        one_of("role", ("CLASS_TEACHER", "SUBJECT"), "role_valid"),
    )

    id: Mapped[uuid.UUID] = pk_column()
    teacher_staff_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("staff.id", ondelete="RESTRICT"), nullable=False
    )
    class_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("classes.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)


class Student(Base):
    __tablename__ = "students"
    __table_args__ = (
        one_of("status", STUDENT_STATUSES, "status_valid"),
        CheckConstraint(
            "admission_number = upper(btrim(admission_number)) AND admission_number <> ''",
            name="admission_normalized",
        ),
        CheckConstraint("btrim(full_name) <> ''", name="name_not_blank"),
        CheckConstraint("char_length(internal_notes) <= 1000", name="notes_length"),
        Index(
            "ix_students_full_name_trgm",
            "full_name",
            postgresql_using="gin",
            postgresql_ops={"full_name": "gin_trgm_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = pk_column()
    admission_number: Mapped[str] = mapped_column(String(30), nullable=False, unique=True)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    date_of_birth: Mapped[date | None] = mapped_column(Date)
    gender: Mapped[str | None] = mapped_column(String(20))
    address: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="ACTIVE")
    admission_date: Mapped[date] = mapped_column(Date, nullable=False)
    internal_notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class Enrollment(Base):
    __tablename__ = "enrollments"
    __table_args__ = (
        UniqueConstraint("student_id", "academic_year_id", name="uq_enrollments_student_year"),
        UniqueConstraint("class_id", "roll_number", name="uq_enrollments_class_roll"),
        Index("ix_enrollments_class_id_academic_year_id", "class_id", "academic_year_id"),
        one_of("status", ("ACTIVE", "TRANSFERRED", "COMPLETED"), "status_valid"),
        CheckConstraint("roll_number > 0", name="roll_positive"),
    )

    id: Mapped[uuid.UUID] = pk_column()
    student_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("students.id", ondelete="RESTRICT"), nullable=False
    )
    class_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("classes.id", ondelete="RESTRICT"), nullable=False
    )
    academic_year_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("academic_years.id", ondelete="RESTRICT"), nullable=False
    )
    roll_number: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="ACTIVE")
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class Parent(Base):
    __tablename__ = "parents"

    id: Mapped[uuid.UUID] = pk_column()
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(20))
    email: Mapped[str | None] = mapped_column(String(200))
    address: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class StudentParent(Base):
    __tablename__ = "student_parents"

    student_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("students.id", ondelete="RESTRICT"), primary_key=True
    )
    parent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("parents.id", ondelete="RESTRICT"), primary_key=True, index=True
    )
    relationship: Mapped[str] = mapped_column(String(30), nullable=False)
    is_primary_contact: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
