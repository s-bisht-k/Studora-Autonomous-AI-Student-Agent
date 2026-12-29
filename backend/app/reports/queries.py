"""One reviewed, parameterised query per template (K5). No SQL is ever built from user text.

Safety model:
* Only column *keys* from the template allow-list (validated against the actor's role before we get
  here) are interpolated into the statement; every user-supplied *value* is a bound parameter.
* The select list contains only the requested columns, and joins to sensitive tables (parents,
  invoices, payments) are added only when a requested column needs them, so data a role may not
  export is never read (not fetched-then-discarded).
* Teacher record scope (assigned classes) is part of the WHERE clause.
* The caller runs the statement in a READ ONLY transaction with a statement timeout.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import ARRAY, Boolean, Date, Integer, Numeric, String, Uuid, bindparam, text
from sqlalchemy.sql.elements import TextClause

from app.core.classname import parse_class_name
from app.core.errors import AppError
from app.reports import specs as sp

GRADE_ORD = (
    "CASE WHEN c.grade ~ '^[0-9]+$' THEN 3 + CAST(c.grade AS integer) "
    "WHEN c.grade = 'Nursery' THEN 0 WHEN c.grade = 'LKG' THEN 1 WHEN c.grade = 'UKG' THEN 2 "
    "ELSE 99 END"
)
_TYPES: dict[str, Any] = {
    "yid": Uuid(), "gr": String(), "sec": String(), "status": String(), "scope": ARRAY(Uuid()),
    "df": Date(), "dt": Date(), "due_from": Date(), "due_to": Date(), "exc": Boolean(),
    "lw": Numeric(4, 3), "tz": String(), "lim": Integer(), "fstat": String(),
    "below": Numeric(14, 4), "above": Numeric(14, 4), "omin": Numeric(14, 2),
    "omax": Numeric(14, 2), "thr": Numeric(14, 4), "abelow": Numeric(14, 4),
}  # fmt: skip


@dataclass(frozen=True)
class QueryCtx:
    year_id: uuid.UUID
    tz: str
    late_weight: Decimal
    excused_in_den: bool
    scope: list[uuid.UUID] | None  # None = unrestricted; [] = sees nothing
    date_from: date | None = None
    date_to: date | None = None


@dataclass
class Built:
    statement: TextClause
    params: dict[str, Any]
    sql: str = field(repr=False, default="")


def _q(key: str) -> str:
    """Quote a column key. Keys are validated against the template allow-list first."""
    if not key.replace("_", "").isalnum():
        raise ValueError(key)
    return f'"{key}"'


def _class_where(ctx: QueryCtx, spec_class: str | None, params: dict[str, Any]) -> list[str]:
    """Class/section filter plus the teacher's assigned-class scope, over alias ``c``/``e``."""
    where: list[str] = []
    if spec_class:
        grade, section = parse_class_name(spec_class)
        params["gr"], params["sec"] = grade, section
        where.append("c.grade = :gr")
        if section:
            where.append("c.section = :sec")
    if ctx.scope is not None:
        params["scope"] = ctx.scope
        where.append("c.id = ANY(CAST(:scope AS uuid[]))")
    return where


def _money(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


def _att_counts(student_filter_sql: str) -> str:
    """CTEs: per-student attendance in [df, dt] and the E3 percentage (NULL = no data)."""
    return f"""
    agg AS (
        SELECT r.student_id,
               COUNT(*) FILTER (WHERE r.status = 'PRESENT') AS present,
               COUNT(*) FILTER (WHERE r.status = 'LATE')    AS late,
               COUNT(*) FILTER (WHERE r.status = 'ABSENT')  AS absent,
               COUNT(*) FILTER (WHERE r.status = 'EXCUSED') AS excused
        FROM attendance_records r
        JOIN attendance_sessions a ON a.id = r.session_id
        WHERE a.attendance_date BETWEEN :df AND :dt
          AND r.student_id IN ({student_filter_sql})
        GROUP BY r.student_id
    ), att AS (
        SELECT student_id, present, late, absent, excused,
               present + late + absent + CASE WHEN :exc THEN excused ELSE 0 END AS elig,
               CASE WHEN present + late + absent + CASE WHEN :exc THEN excused ELSE 0 END = 0
                    THEN NULL
                    ELSE 100 * (present + late * :lw)
                         / (present + late + absent + CASE WHEN :exc THEN excused ELSE 0 END)
               END AS pct
        FROM agg
    )"""  # nosec B608 - allow-listed keys/fragments only; values are bound


def _assemble(
    ctes: str,
    from_sql: str,
    where: list[str],
    exprs: dict[str, str],
    cols: list[sp.Col],
    orders: list[str],
    outer_where: list[str],
    descending: bool,
    limit: int | None,
    params: dict[str, Any],
    helpers: dict[str, str] | None = None,
) -> Built:
    wanted = {c.key for c in cols}
    inner = [f"{exprs[k]} AS {_q(k)}" for k in exprs if k in wanted]
    for name, expr in (helpers or {}).items():
        inner.append(f"{expr} AS {_q(name)}")
    for i, expr in enumerate(orders):
        inner.append(f'{expr} AS "_o{i}"')
    direction = "DESC" if descending else "ASC"
    order_by = ", ".join(
        f'"_o{i}" {direction + " NULLS LAST" if i == 0 else "ASC"}' for i in range(len(orders))
    )
    select_out = ", ".join(_q(c.key) for c in cols)
    sql = f"""
    WITH {ctes + "," if ctes else ""} base AS (
        SELECT {", ".join(inner)}
        FROM {from_sql}
        {"WHERE " + " AND ".join(where) if where else ""}
    )
    SELECT {select_out} FROM base
    {"WHERE " + " AND ".join(outer_where) if outer_where else ""}
    ORDER BY {order_by}
    {"LIMIT :lim" if limit is not None else ""}
    """  # nosec B608 - only allow-listed keys/fragments; every value is a bound parameter
    if limit is not None:
        params["lim"] = limit
    return _finish(sql, params)


def _finish(sql: str, params: dict[str, Any]) -> Built:
    stmt = text(sql)
    stmt = stmt.bindparams(
        *[bindparam(name, type_=typ) for name, typ in _TYPES.items() if f":{name}" in sql]
    )
    missing = [n for n in _TYPES if f":{n}" in sql and n not in params]
    for name in missing:  # NULL-tolerant filters and unused scopes bind as NULL
        params[name] = None
    return Built(stmt, params, sql)


# ------------------------------------------------------------------ templates
def _student_list(
    spec: sp.StudentListSpec, cols: list[sp.Col], sort: str, ctx: QueryCtx, limit: int | None
) -> Built:
    params: dict[str, Any] = {"yid": ctx.year_id}
    where = ["e.academic_year_id = :yid", *_class_where(ctx, spec.class_name, params)]
    if spec.status:
        params["status"] = spec.status
        where.append("s.status = :status")
    keys = {c.key for c in cols}
    parent = ""
    if keys & {"parent_name", "parent_phone"}:
        parent = """LEFT JOIN LATERAL (
            SELECT p.full_name AS pname, p.phone AS pphone
            FROM student_parents sp JOIN parents p ON p.id = sp.parent_id
            WHERE sp.student_id = s.id
            ORDER BY sp.is_primary_contact DESC, p.full_name LIMIT 1) par ON TRUE"""
    exprs = {
        "admission_number": "s.admission_number", "full_name": "s.full_name", "class": "c.grade",
        "section": "c.section", "roll_number": "e.roll_number", "status": "s.status",
        "admission_date": "s.admission_date", "date_of_birth": "s.date_of_birth",
        "parent_name": "par.pname", "parent_phone": "par.pphone",
    }  # fmt: skip
    orders = {
        "class": [GRADE_ORD, "c.section", "e.roll_number", "s.admission_number"],
        "admission_number": ["s.admission_number"],
        "full_name": ["s.full_name", "s.admission_number"],
    }[sort]
    frm = f"students s JOIN enrollments e ON e.student_id = s.id JOIN classes c ON c.id = e.class_id {parent}"
    return _assemble("", frm, where, exprs, cols, orders, [], spec.descending, limit, params)


def _attendance_student(
    spec: sp.AttendanceStudentSpec, cols: list[sp.Col], sort: str, ctx: QueryCtx, limit: int | None
) -> Built:
    params: dict[str, Any] = {
        "yid": ctx.year_id, "df": ctx.date_from, "dt": ctx.date_to,
        "exc": ctx.excused_in_den, "lw": ctx.late_weight,
    }  # fmt: skip
    cw = _class_where(ctx, spec.class_name, params)
    sub_where = " AND ".join(["e2.academic_year_id = :yid", *[w.replace("c.", "c2.") for w in cw]])
    student_filter = (
        "SELECT e2.student_id FROM enrollments e2 JOIN classes c2 ON c2.id = e2.class_id "  # nosec B608 - allow-listed keys/fragments only; values are bound
        f"WHERE {sub_where}"
    )
    ctes = _att_counts(student_filter)
    where = ["e.academic_year_id = :yid", *cw]
    exprs = {
        "admission_number": "s.admission_number", "full_name": "s.full_name", "class": "c.grade",
        "section": "c.section", "eligible_days": "COALESCE(g.elig, 0)",
        "present_days": "COALESCE(g.present, 0)", "absent_days": "COALESCE(g.absent, 0)",
        "late_days": "COALESCE(g.late, 0)", "excused_days": "COALESCE(g.excused, 0)",
        "attendance_pct": "g.pct",
    }  # fmt: skip
    orders = {
        "class": [GRADE_ORD, "c.section", "e.roll_number", "s.admission_number"],
        "admission_number": ["s.admission_number"],
        "full_name": ["s.full_name", "s.admission_number"],
        "attendance_pct": ["g.pct", "s.admission_number"],
    }[sort]
    outer: list[str] = []
    if spec.below is not None:
        params["below"] = Decimal(str(spec.below))
        outer.append('"_pct" < :below')  # no-data students are never "below" (E3)
    if spec.above is not None:
        params["above"] = Decimal(str(spec.above))
        outer.append('"_pct" > :above')
    frm = (
        "enrollments e JOIN students s ON s.id = e.student_id JOIN classes c ON c.id = e.class_id "
        "LEFT JOIN att g ON g.student_id = e.student_id"
    )
    return _assemble(
        ctes,
        frm,
        where,
        exprs,
        cols,
        orders,
        outer,
        spec.descending,
        limit,
        params,
        {"_pct": "g.pct"},
    )


def _attendance_classwise(
    spec: sp.AttendanceClasswiseSpec,
    cols: list[sp.Col],
    sort: str,
    ctx: QueryCtx,
    limit: int | None,
) -> Built:
    params: dict[str, Any] = {
        "yid": ctx.year_id, "df": ctx.date_from, "dt": ctx.date_to, "exc": ctx.excused_in_den,
        "lw": ctx.late_weight, "thr": Decimal(str(spec.threshold)),
    }  # fmt: skip
    where = ["c.academic_year_id = :yid"]
    if ctx.scope is not None:
        params["scope"] = ctx.scope
        where.append("c.id = ANY(CAST(:scope AS uuid[]))")
    ctes = """
    stu AS (
        SELECT a.class_id, r.student_id,
               COUNT(*) FILTER (WHERE r.status = 'PRESENT') AS present,
               COUNT(*) FILTER (WHERE r.status = 'LATE')    AS late,
               COUNT(*) FILTER (WHERE r.status = 'ABSENT')  AS absent,
               COUNT(*) FILTER (WHERE r.status = 'EXCUSED') AS excused
        FROM attendance_records r JOIN attendance_sessions a ON a.id = r.session_id
        WHERE a.attendance_date BETWEEN :df AND :dt
        GROUP BY a.class_id, r.student_id
    ), stu2 AS (
        SELECT class_id, present, late, absent, excused,
               present + late + absent + CASE WHEN :exc THEN excused ELSE 0 END AS elig,
               CASE WHEN present + late + absent + CASE WHEN :exc THEN excused ELSE 0 END = 0
                    THEN NULL
                    ELSE 100 * (present + late * :lw)
                         / (present + late + absent + CASE WHEN :exc THEN excused ELSE 0 END)
               END AS pct
        FROM stu
    ), cls AS (
        SELECT class_id, SUM(present) AS p, SUM(late) AS l, SUM(absent) AS ab, SUM(excused) AS ex,
               COUNT(*) FILTER (WHERE pct < :thr) AS below
        FROM stu2 GROUP BY class_id
    ), sess AS (
        SELECT class_id, COUNT(*) AS n FROM attendance_sessions
        WHERE attendance_date BETWEEN :df AND :dt GROUP BY class_id
    ), strength AS (
        SELECT class_id, COUNT(*) AS n FROM enrollments
        WHERE academic_year_id = :yid AND status = 'ACTIVE' GROUP BY class_id
    )"""
    exprs = {
        "class": "c.grade", "section": "c.section", "students": "COALESCE(st.n, 0)",
        "sessions_marked": "COALESCE(se.n, 0)",
        "avg_attendance_pct": (
            "CASE WHEN COALESCE(k.p,0)+COALESCE(k.l,0)+COALESCE(k.ab,0)"
            "+CASE WHEN :exc THEN COALESCE(k.ex,0) ELSE 0 END = 0 THEN NULL "
            "ELSE 100 * (k.p + k.l * :lw) / (k.p + k.l + k.ab + CASE WHEN :exc THEN k.ex ELSE 0 END) END"
        ),
        "students_below_threshold": "COALESCE(k.below, 0)",
    }  # fmt: skip
    orders = {
        "class": [GRADE_ORD, "c.section"],
        "avg_attendance_pct": [exprs["avg_attendance_pct"], GRADE_ORD, "c.section"],
    }[sort]
    frm = (
        "classes c LEFT JOIN cls k ON k.class_id = c.id LEFT JOIN sess se ON se.class_id = c.id "
        "LEFT JOIN strength st ON st.class_id = c.id"
    )
    return _assemble(ctes, frm, where, exprs, cols, orders, [], spec.descending, limit, params)


def _pending_fees(
    spec: sp.PendingFeesSpec, cols: list[sp.Col], sort: str, ctx: QueryCtx, limit: int | None
) -> Built:
    params: dict[str, Any] = {"yid": ctx.year_id}
    where = [
        "b.status = 'ISSUED'",
        "b.outstanding > 0",
        *_class_where(ctx, spec.class_name, params),
    ]
    if spec.outstanding_min is not None:
        params["omin"] = _money(spec.outstanding_min)
        where.append("b.outstanding >= :omin")
    if spec.outstanding_max is not None:
        params["omax"] = _money(spec.outstanding_max)
        where.append("b.outstanding <= :omax")
    if spec.overdue_only:
        where.append("b.is_overdue")
    if spec.due_from:
        params["due_from"] = spec.due_from
        where.append("b.due_date >= :due_from")
    if spec.due_to:
        params["due_to"] = spec.due_to
        where.append("b.due_date <= :due_to")
    exprs = {
        "admission_number": "s.admission_number", "full_name": "s.full_name", "class": "c.grade",
        "section": "c.section", "invoice_number": "b.invoice_number", "fee_period": "b.fee_period",
        "due_date": "b.due_date", "net_amount": "b.net_amount", "paid_amount": "b.paid_amount",
        "outstanding": "b.outstanding",
        "days_overdue": "CASE WHEN b.is_overdue THEN school_today() - b.due_date ELSE 0 END",
        "status": "CASE WHEN b.is_overdue THEN 'OVERDUE' ELSE b.payment_status END",
    }  # fmt: skip
    orders = {
        "due_date": ["b.due_date", "b.invoice_number"],
        "outstanding": ["b.outstanding", "b.invoice_number"],
        "admission_number": ["s.admission_number", "b.invoice_number"],
        "class": [GRADE_ORD, "c.section", "s.admission_number", "b.invoice_number"],
    }[sort]
    frm = (
        "v_invoice_balance b JOIN students s ON s.id = b.student_id "
        "LEFT JOIN enrollments e ON e.student_id = s.id AND e.academic_year_id = :yid "
        "LEFT JOIN classes c ON c.id = e.class_id"
    )
    return _assemble("", frm, where, exprs, cols, orders, [], spec.descending, limit, params)


def _fee_collection(
    spec: sp.FeeCollectionSpec, cols: list[sp.Col], sort: str, ctx: QueryCtx, limit: int | None
) -> Built:
    params: dict[str, Any] = {
        "yid": ctx.year_id,
        "df": ctx.date_from,
        "dt": ctx.date_to,
        "tz": ctx.tz,
    }
    g = spec.group_by
    empty_pay = "SELECT CAST(NULL AS text) AS grp, CAST(0 AS numeric) AS amt WHERE FALSE"
    enroll = (
        "LEFT JOIN enrollments e ON e.student_id = {s} AND e.academic_year_id = :yid "
        "LEFT JOIN classes c ON c.id = e.class_id"
    )
    ref_day = "(rf.created_at AT TIME ZONE :tz)::date"
    if g == "day":
        pk, rk, ik = (
            "to_char(p.payment_date, 'YYYY-MM-DD')",
            f"to_char({ref_day}, 'YYYY-MM-DD')",
            "to_char(b.due_date, 'YYYY-MM-DD')",
        )
    elif g == "month":
        pk, rk, ik = (
            "to_char(p.payment_date, 'YYYY-MM')",
            f"to_char({ref_day}, 'YYYY-MM')",
            "to_char(b.due_date, 'YYYY-MM')",
        )
    elif g == "class":
        pk = rk = ik = "COALESCE(c.grade || c.section, 'UNASSIGNED')"
    else:
        pk = rk = ik = "p.method"
    pay_join = enroll.format(s="p.student_id") if g == "class" else ""
    inv_join = enroll.format(s="b.student_id") if g == "class" else ""
    pay = (
        f"SELECT {pk} AS grp, SUM(p.amount) AS amt FROM payments p {pay_join} "  # nosec B608 - allow-listed keys/fragments only; values are bound
        "WHERE p.status = 'SUCCESS' AND p.payment_date BETWEEN :df AND :dt GROUP BY 1"
    )
    ref = (
        f"SELECT {rk} AS grp, SUM(rf.amount) AS amt FROM refunds rf "  # nosec B608 - allow-listed keys/fragments only; values are bound
        f"JOIN payments p ON p.id = rf.payment_id {pay_join} "
        f"WHERE rf.status = 'COMPLETED' AND {ref_day} BETWEEN :df AND :dt GROUP BY 1"
    )
    if g == "fee_type":
        pay = ref = empty_pay
        inv = (
            "SELECT ft.name AS grp, SUM(il.amount) AS invoiced, CAST(NULL AS numeric) AS outstanding "
            "FROM invoice_lines il JOIN invoices i ON i.id = il.invoice_id "
            "JOIN fee_types ft ON ft.id = il.fee_type_id "
            "WHERE i.status = 'ISSUED' AND i.due_date BETWEEN :df AND :dt GROUP BY 1"
        )
    elif g == "method":
        inv = (
            "SELECT CAST(NULL AS text) AS grp, CAST(0 AS numeric) AS invoiced, "
            "CAST(0 AS numeric) AS outstanding WHERE FALSE"
        )
    else:
        inv = (
            f"SELECT {ik} AS grp, SUM(b.net_amount) AS invoiced, SUM(b.outstanding) AS outstanding "  # nosec B608 - allow-listed keys/fragments only; values are bound
            f"FROM v_invoice_balance b {inv_join} "
            "WHERE b.status = 'ISSUED' AND b.due_date BETWEEN :df AND :dt GROUP BY 1"
        )
    ctes = f"pay AS ({pay}), ref AS ({ref}), inv AS ({inv}), keys AS (SELECT grp FROM pay UNION SELECT grp FROM ref UNION SELECT grp FROM inv)"  # nosec B608 - allow-listed keys/fragments only; values are bound
    has_inv, has_pay = g != "method", g != "fee_type"
    exprs = {
        "group": "k.grp",
        "invoiced": "COALESCE(inv.invoiced, 0)" if has_inv else "CAST(NULL AS numeric)",
        "collected": "COALESCE(pay.amt, 0)" if has_pay else "CAST(NULL AS numeric)",
        "refunded": "COALESCE(ref.amt, 0)" if has_pay else "CAST(NULL AS numeric)",
        "net_collected": "COALESCE(pay.amt, 0) - COALESCE(ref.amt, 0)" if has_pay else "CAST(NULL AS numeric)",
        "outstanding": "COALESCE(inv.outstanding, 0)" if has_inv and g != "fee_type" else "CAST(NULL AS numeric)",
    }  # fmt: skip
    orders = {"group": ["k.grp"], "collected": ["COALESCE(pay.amt, 0)", "k.grp"]}[sort]
    frm = "keys k LEFT JOIN pay ON pay.grp = k.grp LEFT JOIN ref ON ref.grp = k.grp LEFT JOIN inv ON inv.grp = k.grp"
    return _assemble(
        ctes, frm, ["k.grp IS NOT NULL"], exprs, cols, orders, [], spec.descending, limit, params
    )


def _attendance_and_fees(
    spec: sp.AttendanceAndFeesSpec, cols: list[sp.Col], sort: str, ctx: QueryCtx, limit: int | None
) -> Built:
    params: dict[str, Any] = {
        "yid": ctx.year_id, "df": ctx.date_from, "dt": ctx.date_to,
        "exc": ctx.excused_in_den, "lw": ctx.late_weight,
    }  # fmt: skip
    cw = _class_where(ctx, spec.class_name, params)
    sub_where = " AND ".join(["e2.academic_year_id = :yid", *[w.replace("c.", "c2.") for w in cw]])
    student_filter = (
        "SELECT e2.student_id FROM enrollments e2 JOIN classes c2 ON c2.id = e2.class_id "  # nosec B608 - allow-listed keys/fragments only; values are bound
        f"WHERE {sub_where}"
    )
    ctes = (
        _att_counts(student_filter)
        + f""", fee AS (
        SELECT b.student_id, SUM(b.net_amount) AS invoiced, SUM(b.paid_amount) AS paid,
               SUM(b.outstanding) AS outstanding,
               SUM(b.outstanding) FILTER (WHERE b.is_overdue) AS overdue
        FROM v_invoice_balance b
        WHERE b.status = 'ISSUED' AND b.student_id IN ({student_filter})
        GROUP BY b.student_id
    )"""  # nosec B608 - allow-listed keys/fragments only; values are bound
    )
    where = ["e.academic_year_id = :yid", *cw]
    outer: list[str] = []
    if spec.attendance_below is not None:
        params["abelow"] = Decimal(str(spec.attendance_below))
        outer.append('"_pct" < :abelow')
    if spec.fee_status == "pending":
        outer.append('"_out" > 0')
    elif spec.fee_status == "overdue":
        outer.append('"_over" > 0')
    if spec.outstanding_min is not None:
        params["omin"] = _money(spec.outstanding_min)
        outer.append('"_out" >= :omin')
    exprs = {
        "admission_number": "s.admission_number", "full_name": "s.full_name", "class": "c.grade",
        "section": "c.section", "attendance_pct": "g.pct", "eligible_days": "COALESCE(g.elig, 0)",
        "total_invoiced": "COALESCE(f.invoiced, 0)", "total_paid": "COALESCE(f.paid, 0)",
        "outstanding": "COALESCE(f.outstanding, 0)",
    }  # fmt: skip
    orders = {
        "class": [GRADE_ORD, "c.section", "e.roll_number", "s.admission_number"],
        "admission_number": ["s.admission_number"],
        "full_name": ["s.full_name", "s.admission_number"],
        "attendance_pct": ["g.pct", "s.admission_number"],
        "outstanding": ["COALESCE(f.outstanding, 0)", "s.admission_number"],
    }[sort]
    frm = (
        "enrollments e JOIN students s ON s.id = e.student_id JOIN classes c ON c.id = e.class_id "
        "LEFT JOIN att g ON g.student_id = e.student_id LEFT JOIN fee f ON f.student_id = e.student_id"
    )
    helpers = {
        "_pct": "g.pct",
        "_out": "COALESCE(f.outstanding, 0)",
        "_over": "COALESCE(f.overdue, 0)",
    }
    return _assemble(
        ctes, frm, where, exprs, cols, orders, outer, spec.descending, limit, params, helpers
    )


def _class_summary(
    spec: sp.ClassSummarySpec, cols: list[sp.Col], sort: str, ctx: QueryCtx, limit: int | None
) -> Built:
    params: dict[str, Any] = {"yid": ctx.year_id}
    where = ["c.academic_year_id = :yid", *_class_where(ctx, spec.class_name, params)]
    keys = {c.key for c in cols}
    ctes: list[str] = [
        "strength AS (SELECT class_id, COUNT(*) AS n FROM enrollments "
        "WHERE academic_year_id = :yid AND status = 'ACTIVE' GROUP BY class_id)"
    ]
    frm = "classes c LEFT JOIN strength st ON st.class_id = c.id"
    exprs: dict[str, str] = {
        "class": "c.grade",
        "section": "c.section",
        "strength": "COALESCE(st.n, 0)",
    }
    if "avg_attendance_pct" in keys or sort == "avg_attendance_pct":
        params.update(
            {
                "df": ctx.date_from,
                "dt": ctx.date_to,
                "exc": ctx.excused_in_den,
                "lw": ctx.late_weight,
            }
        )
        ctes.append(
            """cls AS (
            SELECT a.class_id,
                   COUNT(*) FILTER (WHERE r.status = 'PRESENT') AS p,
                   COUNT(*) FILTER (WHERE r.status = 'LATE') AS l,
                   COUNT(*) FILTER (WHERE r.status = 'ABSENT') AS ab,
                   COUNT(*) FILTER (WHERE r.status = 'EXCUSED') AS ex
            FROM attendance_records r JOIN attendance_sessions a ON a.id = r.session_id
            WHERE a.attendance_date BETWEEN :df AND :dt GROUP BY a.class_id)"""
        )
        frm += " LEFT JOIN cls k ON k.class_id = c.id"
        exprs["avg_attendance_pct"] = (
            "CASE WHEN COALESCE(k.p,0)+COALESCE(k.l,0)+COALESCE(k.ab,0)"
            "+CASE WHEN :exc THEN COALESCE(k.ex,0) ELSE 0 END = 0 THEN NULL "
            "ELSE 100 * (k.p + k.l * :lw) / (k.p + k.l + k.ab + CASE WHEN :exc THEN k.ex ELSE 0 END) END"
        )
    if keys & {"pending_invoices", "pending_amount"} or sort == "pending_amount":
        ctes.append(
            """pend AS (
            SELECT e.class_id, COUNT(*) FILTER (WHERE b.outstanding > 0) AS n, SUM(b.outstanding) AS amt
            FROM v_invoice_balance b
            JOIN enrollments e ON e.student_id = b.student_id AND e.academic_year_id = :yid
            WHERE b.status = 'ISSUED' GROUP BY e.class_id)"""
        )
        frm += " LEFT JOIN pend pe ON pe.class_id = c.id"
        exprs["pending_invoices"] = "COALESCE(pe.n, 0)"
        exprs["pending_amount"] = "COALESCE(pe.amt, 0)"
    orders = {
        "class": [GRADE_ORD, "c.section"],
        "avg_attendance_pct": [exprs.get("avg_attendance_pct", "0"), GRADE_ORD, "c.section"],
        "pending_amount": [exprs.get("pending_amount", "0"), GRADE_ORD, "c.section"],
    }[sort]
    return _assemble(
        ", ".join(ctes), frm, where, exprs, cols, orders, [], spec.descending, limit, params
    )


_BUILDERS: dict[str, Callable[[Any, list[sp.Col], str, QueryCtx, int | None], Built]] = {
    "STUDENT_LIST": _student_list,
    "ATTENDANCE_STUDENT": _attendance_student,
    "ATTENDANCE_CLASSWISE": _attendance_classwise,
    "PENDING_FEES": _pending_fees,
    "FEE_COLLECTION": _fee_collection,
    "STUDENT_ATTENDANCE_AND_FEES": _attendance_and_fees,
    "CLASS_SUMMARY": _class_summary,
}
DATE_RANGE_TYPES = frozenset(
    {
        "ATTENDANCE_STUDENT",
        "ATTENDANCE_CLASSWISE",
        "FEE_COLLECTION",
        "STUDENT_ATTENDANCE_AND_FEES",
        "CLASS_SUMMARY",
    }
)


def build(
    spec: Any, cols: list[sp.Col], sort: str, ctx: QueryCtx, limit: int | None = None
) -> Built:
    builder = _BUILDERS.get(spec.report_type)
    if builder is None:
        raise AppError("UNKNOWN_REPORT_TYPE", "That report type does not exist.", 422)
    return builder(spec, cols, sort, ctx, limit)
