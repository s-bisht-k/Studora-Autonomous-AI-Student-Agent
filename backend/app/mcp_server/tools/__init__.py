"""The tool catalog (K4). One entry per tool; visibility comes from the backend permission matrix."""

from __future__ import annotations

from app.mcp_server.tools import read, reports, write
from app.mcp_server.tools.base import ToolSpec

__all__ = ["BY_NAME", "TOOLS", "ToolSpec"]

R, W = "read", "prepare_write"
_ANY = ("STUDENT_READ", "STUDENT_READ_BILLING")
_REPORTS = (
    "REPORT_STUDENT_LIST",
    "REPORT_ATTENDANCE",
    "REPORT_FEES",
    "REPORT_COMBINED",
    "REPORT_CLASS_SUMMARY",
)

TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec("list_classes", "Use when the user asks which classes/sections exist or needs a class id. Do not use for student lists.", read.ListClassesIn, read.list_classes, ("CLASS_READ", "CLASS_READ_BASIC")),
    ToolSpec("search_students", "Use when looking up students by name fragment, admission number or class. Do not use for attendance or fee filters (use find_students).", read.SearchStudentsIn, read.search_students, _ANY),
    ToolSpec("get_student_details", "Use for one student's profile (give student_id OR admission_number). Do not use to search.", read._StudentRef, read.get_student_details, _ANY),
    ToolSpec("find_students", "Use for lists such as 'attendance below 75%' and/or 'pending fees above X'; one call does the join and returns counts, a small preview and a result_set_id. Do not use it to page through all rows.", read.FindStudentsIn, read.find_students, ("FIND_STUDENTS_ATTENDANCE", "FIND_STUDENTS_FEES")),
    ToolSpec("get_attendance", "Use for the attendance percentage/days of ONE student or ONE class. Do not use for school-wide comparisons (use get_attendance_summary).", read.GetAttendanceIn, read.get_attendance, ("ATTENDANCE_READ",)),
    ToolSpec("get_attendance_summary", "Use for class-wise attendance percentages over a date range. Do not use for one student.", read.AttendanceSummaryIn, read.get_attendance_summary, ("ATTENDANCE_READ",)),
    ToolSpec("get_fee_details", "Use for one student's invoices, payments and outstanding balance. Do not use for class-wide lists.", read._StudentRef, read.get_fee_details, ("INVOICE_READ",)),
    ToolSpec("get_pending_fees", "Use for the largest pending/overdue invoices, optionally per class or amount. Do not use to combine with attendance (use find_students).", read.PendingFeesIn, read.get_pending_fees, ("INVOICE_READ",)),
    ToolSpec("get_collection_summary", "Use for fee collection totals in a date range (optionally grouped). Do not use for individual invoices.", read.CollectionIn, read.get_collection_summary, ("PAYMENT_READ",)),
    ToolSpec("get_parent_details", "Use ONLY when the user explicitly needs a student's parent/guardian contact. The read is audited. Do not use otherwise.", read._StudentRef, read.get_parent_details, ("PARENT_READ",)),
    ToolSpec("get_school_summary", "Use for the dashboard-style overview (registers marked today, fees this month). Takes no input. Do not use for lists of students or invoices.", read.NoInput, read.get_school_summary, ("DASHBOARD_READ",)),
    ToolSpec("get_class_summary", "Use for one class's strength, attendance and fee totals (give class_id OR class). Do not use for students lists.", read._ClassRef, read.get_class_summary, ("CLASS_READ", "CLASS_READ_BASIC")),
    ToolSpec("get_result_page", "Use to read the next page of a previous find_students result via its result_set_id. Do not use without one.", read.ResultPageIn, read.get_result_page, ("FIND_STUDENTS_ATTENDANCE", "FIND_STUDENTS_FEES")),
    ToolSpec("create_report", "Use when the user asks for an Excel/.xlsx export or a downloadable report (give report_type with its filters, or result_set_id to export an earlier find_students list). It returns only a status; never paste or guess report contents. Do not use to read data into the chat.", reports.CreateReportIn, reports.create_report, _REPORTS),
    ToolSpec("get_report_status", "Use when the user asks whether a report they requested is ready (give its report_id). Do not use to create a report.", reports.ReportStatusIn, reports.get_report_status, _REPORTS),
    ToolSpec("prepare_mark_attendance", "Use to PREPARE marking a class register (default status plus exceptions by admission number). It does not save anything: the user must confirm. Do not use to read attendance.", write.PrepareMarkAttendanceIn, write.prepare_mark_attendance, ("ATTENDANCE_WRITE",), W),
    ToolSpec("prepare_record_payment", "Use to PREPARE recording a fee payment for one invoice. It does not save anything: the user must confirm. Amount is a string in rupees. Do not use to look up invoices.", write.PrepareRecordPaymentIn, write.prepare_record_payment, ("PAYMENT_RECORD",), W),
)  # fmt: skip

BY_NAME: dict[str, ToolSpec] = {t.name: t for t in TOOLS}
