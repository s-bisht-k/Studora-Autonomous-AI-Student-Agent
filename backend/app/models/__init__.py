"""ORM models. Importing this package registers every table on Base.metadata."""

from app.models.attendance import AttendanceEdit, AttendanceRecord, AttendanceSession
from app.models.fees import FeeStructure, FeeType, Invoice, InvoiceLine, Payment, Refund
from app.models.identity import RefreshToken, Staff, User
from app.models.platform import (
    AuditLog,
    ChatMessage,
    ChatSession,
    PendingAction,
    ReportJob,
    ResultSet,
)
from app.models.school import (
    AcademicYear,
    Enrollment,
    Parent,
    SchoolClass,
    SchoolHoliday,
    SchoolSettings,
    Student,
    StudentParent,
    TeacherClassAssignment,
)

__all__ = [
    "AcademicYear",
    "AttendanceEdit",
    "AttendanceRecord",
    "AttendanceSession",
    "AuditLog",
    "ChatMessage",
    "ChatSession",
    "Enrollment",
    "FeeStructure",
    "FeeType",
    "Invoice",
    "InvoiceLine",
    "Parent",
    "Payment",
    "PendingAction",
    "RefreshToken",
    "Refund",
    "ReportJob",
    "ResultSet",
    "SchoolClass",
    "SchoolHoliday",
    "SchoolSettings",
    "Staff",
    "Student",
    "StudentParent",
    "TeacherClassAssignment",
    "User",
]
