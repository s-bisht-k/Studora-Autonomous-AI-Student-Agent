"""XLSX writing (XlsxWriter, constant memory) and post-generation verification (openpyxl).

Safety: every text cell is written with ``write_string`` (never interpreted as a formula) and
strings that start with ``= + - @ TAB CR`` are additionally prefixed with an apostrophe so even a
tool that re-imports the sheet cannot execute them (RPT-04).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import xlsxwriter
from openpyxl import load_workbook

from app.reports.specs import Col, Template

DANGEROUS = ("=", "+", "-", "@", "\t", "\r", "\n")
INR_FORMAT = '[>=10000000]"₹"##\\,##\\,##\\,##0.00;[>=100000]"₹"##\\,##\\,##0.00;"₹"##,##0.00'
DATE_FORMAT = "dd-mmm-yyyy"
PCT_FORMAT = "0.00%"


class ReportBuildError(Exception):
    """Generation or verification failed; ``code`` is safe to store and show."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class SummaryMeta:
    template: Template
    generated_at: dt.datetime
    generated_by_role: str
    tz: str
    filters: list[tuple[str, str]] = field(default_factory=list)
    date_range: str | None = None
    definitions: list[str] = field(default_factory=list)


@dataclass
class WriteResult:
    row_count: int
    totals: dict[str, Decimal]


def neutralize(value: str) -> str:
    """Prefix an apostrophe when a string could be read as a formula by a spreadsheet."""
    return "'" + value if value.startswith(DANGEROUS) else value


class WorkbookBuilder:
    """Incremental writer: ``add_rows`` any number of times, then ``close`` (writes the Summary last)."""

    def __init__(self, path: Path, cols: Sequence[Col], meta: SummaryMeta) -> None:
        self._cols, self._meta = list(cols), meta
        self._wb = xlsxwriter.Workbook(
            str(path),
            {
                "constant_memory": True,
                "strings_to_formulas": False,
                "strings_to_urls": False,
                "strings_to_numbers": False,
                "remove_timezone": True,
            },
        )
        self._wb.set_properties(
            {
                "title": meta.template.title,
                "author": "School Management System",
                "comments": "Generated report",
            }
        )
        self._summary = self._wb.add_worksheet("Summary")
        self._details = self._wb.add_worksheet("Details")
        head = self._wb.add_format(
            {
                "bold": True,
                "bg_color": "#DDE6F3",
                "border": 1,
                "text_wrap": True,
                "valign": "vcenter",
            }
        )
        self._fmt = {
            "money": self._wb.add_format({"num_format": INR_FORMAT}),
            "date": self._wb.add_format({"num_format": DATE_FORMAT, "align": "left"}),
            "pct": self._wb.add_format({"num_format": PCT_FORMAT}),
            "int": self._wb.add_format({"num_format": "0"}),
        }
        for i, col in enumerate(self._cols):
            self._details.write_string(0, i, col.header, head)
            self._details.set_column(i, i, col.width)
        self._details.freeze_panes(1, 0)
        self._totals = {
            c.key: Decimal(0) for c in self._cols if c.key in meta.template.money_totals
        }
        self.count = 0

    def add_rows(self, rows: Iterable[Sequence[Any]]) -> None:
        for row in rows:
            self.count += 1
            for i, (col, value) in enumerate(zip(self._cols, row, strict=True)):
                _cell(self._details, self.count, i, col, value, self._fmt)
                if col.key in self._totals and value is not None:
                    self._totals[col.key] += Decimal(value)

    def close(self) -> WriteResult:
        self._details.autofilter(0, 0, self.count, len(self._cols) - 1)
        bold = self._wb.add_format({"bold": True})
        _summary(self._summary, self._wb, bold, self._meta, self._cols, self.count, self._totals)
        self._wb.close()
        return WriteResult(self.count, self._totals)

    def abort(self) -> None:
        """Close without caring about the output (the caller deletes the file)."""
        try:
            self._wb.close()
        except Exception:
            return


def write_workbook(
    path: Path, *, cols: Sequence[Col], rows: Iterable[Sequence[Any]], meta: SummaryMeta
) -> WriteResult:
    builder = WorkbookBuilder(path, cols, meta)
    builder.add_rows(rows)
    return builder.close()


def _cell(ws: Any, r: int, c: int, col: Col, value: Any, fmt: dict[str, Any]) -> None:
    if value is None:
        ws.write_blank(r, c, None)
    elif col.kind == "money":
        ws.write_number(r, c, float(Decimal(value)), fmt["money"])
    elif col.kind == "pct":
        ws.write_number(r, c, float(Decimal(value)) / 100, fmt["pct"])
    elif col.kind == "int":
        ws.write_number(r, c, int(value), fmt["int"])
    elif col.kind == "date" and isinstance(value, dt.date):
        ws.write_datetime(r, c, dt.datetime.combine(value, dt.time()), fmt["date"])
    else:
        ws.write_string(r, c, neutralize(str(value)))


def _summary(
    ws: Any,
    wb: Any,
    bold: Any,
    meta: SummaryMeta,
    cols: Sequence[Col],
    count: int,
    totals: dict[str, Decimal],
) -> None:
    ws.set_column(0, 0, 26)
    ws.set_column(1, 1, 70)
    title = wb.add_format({"bold": True, "font_size": 14})
    money = wb.add_format({"num_format": INR_FORMAT, "align": "left"})
    ws.write_string(0, 0, meta.template.title, title)
    local = meta.generated_at.astimezone(ZoneInfo(meta.tz))
    lines: list[tuple[str, Any, str]] = [
        ("Report type", meta.template.report_type, "s"),
        ("Generated at", local.strftime("%d-%b-%Y %H:%M ") + "IST", "s"),
        ("Generated by role", meta.generated_by_role, "s"),
        ("Date range", meta.date_range or "not applicable", "s"),
        ("Row count", count, "n"),
    ]
    lines += [(f"Filter: {k}", v, "s") for k, v in meta.filters] or [("Filters", "none", "s")]
    lines += [(f"Total {c.header}", totals[c.key], "m") for c in cols if c.key in totals]
    r = 2
    for label, value, kind in lines:
        ws.write_string(r, 0, label, bold)
        if kind == "n":
            ws.write_number(r, 1, int(value))
        elif kind == "m":
            ws.write_number(r, 1, float(value), money)
        else:
            ws.write_string(r, 1, neutralize(str(value)))
        r += 1
    if count == 0:
        ws.write_string(r + 1, 0, "No matching records", bold)
        ws.write_string(
            r + 1, 1, "The filters matched no rows; the Details sheet has headers only."
        )
        r += 2
    r += 1
    ws.write_string(r, 0, "Definitions", bold)
    for text in meta.definitions:
        r += 1
        ws.write_string(r, 1, neutralize(text))


def verify_workbook(
    path: Path, *, cols: Sequence[Col], expected_rows: int, max_file_mb: int
) -> None:
    """Reopen the finished file and check structure, row count and formula safety."""
    size = path.stat().st_size
    if size > max_file_mb * 1024 * 1024:
        raise ReportBuildError(
            "FILE_TOO_LARGE", f"The report exceeds {max_file_mb} MB. Narrow the filters."
        )
    wb = load_workbook(path, read_only=True)
    try:
        if wb.sheetnames != ["Summary", "Details"]:
            raise ReportBuildError("VERIFY_FAILED", "Unexpected sheets in the workbook.")
        ws = wb["Details"]
        rows = ws.iter_rows(values_only=False)
        header = [c.value for c in next(rows)]
        if header != [c.header for c in cols]:
            raise ReportBuildError(
                "VERIFY_FAILED", "Header row does not match the selected columns."
            )
        text_cols = {i for i, c in enumerate(cols) if c.kind == "text"}
        n = 0
        for n, row in enumerate(rows, start=1):  # noqa: B007
            for i, cell in enumerate(row):
                if cell.data_type == "f":
                    raise ReportBuildError("VERIFY_FAILED", "A formula cell was found.")
                if (
                    i in text_cols
                    and isinstance(cell.value, str)
                    and cell.value.startswith(DANGEROUS)
                ):
                    raise ReportBuildError(
                        "VERIFY_FAILED", "A text cell could be read as a formula."
                    )
        if n != expected_rows:
            raise ReportBuildError(
                "VERIFY_FAILED", f"Row count {n} differs from expected {expected_rows}."
            )
    finally:
        wb.close()
