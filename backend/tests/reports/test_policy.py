"""RPT-01/02/04/10/12/14/16 + RBAC-08/09: oracle correctness, column policy, injection, ownership, audit."""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from typing import Any

import pytest

from tests.api_helpers import sql
from tests.reports.conftest import RepEnv, dump

ROLES = ("SUPER_ADMIN", "SCHOOL_ADMIN", "ACCOUNTANT", "TEACHER")


# ----------------------------------------------------------------------------- RPT-14 oracle
async def test_pending_fees_matches_an_independent_sql_computation(make_renv: Any) -> None:
    env: RepEnv = await make_renv()
    _, rows, _ = await env.sheet(
        "ACCOUNTANT", {"report_type": "PENDING_FEES", "columns": ["invoice_number", "outstanding"]}
    )
    got = {r[0]: Decimal(str(r[1])) for r in rows if r[0]}
    oracle = sql(
        env.db_url,
        """
        SELECT i.invoice_number,
               (SELECT COALESCE(SUM(amount),0) FROM invoice_lines l WHERE l.invoice_id=i.id) - i.discount_amount
               - (SELECT COALESCE(SUM(amount),0) FROM payments p WHERE p.invoice_id=i.id AND p.status='SUCCESS')
               + (SELECT COALESCE(SUM(r.amount),0) FROM refunds r JOIN payments p ON p.id=r.payment_id
                  WHERE p.invoice_id=i.id AND r.status='COMPLETED') AS outstanding
        FROM invoices i WHERE i.status='ISSUED'
        """,
    )
    want = {r["invoice_number"]: r["outstanding"] for r in oracle if r["outstanding"] > 0}
    assert set(got) == set(want) and want, "same invoices"
    assert all(abs(got[k] - want[k]) < Decimal("0.005") for k in want), "same money, to the paisa"


async def test_attendance_report_matches_an_independent_computation(make_renv: Any) -> None:
    env: RepEnv = await make_renv()
    rng = {"date_from": "2026-04-01", "date_to": "2026-12-18"}
    _, rows, _ = await env.sheet(
        "SCHOOL_ADMIN",
        {
            "report_type": "ATTENDANCE_STUDENT",
            "columns": ["admission_number", "present_days", "absent_days", "attendance_pct"],
            **rng,
        },
    )
    got = {r[0]: r for r in rows if r[0]}
    oracle = sql(
        env.db_url,
        """
        SELECT s.admission_number,
               COUNT(*) FILTER (WHERE r.status='PRESENT') p, COUNT(*) FILTER (WHERE r.status='ABSENT') a,
               COUNT(*) FILTER (WHERE r.status='LATE') l
        FROM attendance_records r JOIN attendance_sessions x ON x.id=r.session_id
        JOIN students s ON s.id=r.student_id
        WHERE x.attendance_date BETWEEN '2026-04-01' AND '2026-12-18'
        GROUP BY s.admission_number
        """,
    )
    assert oracle
    for o in list(oracle)[:25]:  # spot-check a spread of students
        row = got[o["admission_number"]]
        assert (row[1], row[2]) == (o["p"], o["a"])
        den = o["p"] + o["l"] + o["a"]
        if den:
            assert abs(row[3] - (o["p"] + o["l"]) / den) < 1e-9


# ----------------------------------------------------------------------------- RPT-02 / RBAC-08/09
async def test_role_template_matrix(make_renv: Any) -> None:
    env: RepEnv = await make_renv()
    allowed = {
        "STUDENT_LIST": set(ROLES), "ATTENDANCE_STUDENT": {"SUPER_ADMIN", "SCHOOL_ADMIN", "TEACHER"},
        "ATTENDANCE_CLASSWISE": {"SUPER_ADMIN", "SCHOOL_ADMIN", "TEACHER"},
        "PENDING_FEES": {"SUPER_ADMIN", "SCHOOL_ADMIN", "ACCOUNTANT"},
        "FEE_COLLECTION": {"SUPER_ADMIN", "SCHOOL_ADMIN", "ACCOUNTANT"},
        "STUDENT_ATTENDANCE_AND_FEES": {"SUPER_ADMIN", "SCHOOL_ADMIN"}, "CLASS_SUMMARY": set(ROLES),
    }  # fmt: skip
    # Only STUDENT_LIST/CLASS_SUMMARY for ACCOUNTANT are asserted open; the rest follow K2.
    for t, roles in allowed.items():
        for role in ROLES:
            r = await env.call(role, "POST", "/reports", json={"spec": {"report_type": t}})
            if role in roles:
                assert r.status_code in (200, 202), (t, role, r.text)
            else:
                assert r.status_code == 403, (t, role, r.status_code)


async def test_sensitive_columns_are_refused_not_silently_dropped(make_renv: Any) -> None:  # RPT-02
    env: RepEnv = await make_renv()
    for role in ("TEACHER", "ACCOUNTANT"):
        r = await env.call(
            role,
            "POST",
            "/reports",
            json={
                "spec": {
                    "report_type": "STUDENT_LIST",
                    "columns": ["admission_number", "parent_phone"],
                }
            },
        )
        assert r.status_code == 403 and r.json()["error"]["code"] == "COLUMN_NOT_ALLOWED", r.text
    ok = await env.call(
        "SCHOOL_ADMIN",
        "POST",
        "/reports",
        json={
            "spec": {"report_type": "STUDENT_LIST", "columns": ["admission_number", "parent_phone"]}
        },
    )
    assert ok.status_code in (200, 202)
    teacher_default, _, _ = await env.sheet("TEACHER", {"report_type": "STUDENT_LIST"})
    heads = [
        c.value
        for c in (await env.sheet("TEACHER", {"report_type": "STUDENT_LIST"}))[2]["Details"][1]
    ]
    assert "Parent Phone" not in heads and "Date of Birth" not in heads
    assert teacher_default["report_type"] == "STUDENT_LIST"


async def test_unknown_column_and_unknown_field_are_422(make_renv: Any) -> None:
    env: RepEnv = await make_renv()
    r = await env.call(
        "SCHOOL_ADMIN",
        "POST",
        "/reports",
        json={"spec": {"report_type": "STUDENT_LIST", "columns": ["password_hash"]}},
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "UNKNOWN_COLUMN"
    for bad in (
        {"user_id": str(uuid.uuid4())},
        {"role": "SUPER_ADMIN"},
        {"sql": "select 1"},
        {"format": "csv"},
    ):
        r = await env.call(
            "TEACHER", "POST", "/reports", json={"spec": {"report_type": "STUDENT_LIST", **bad}}
        )
        assert r.status_code == 422, (bad, r.status_code)


async def test_teacher_report_is_limited_to_assigned_classes(make_renv: Any) -> None:
    env: RepEnv = await make_renv()
    _, trows, _ = await env.sheet(
        "TEACHER", {"report_type": "STUDENT_LIST", "columns": ["admission_number"]}
    )
    _, arows, _ = await env.sheet(
        "SCHOOL_ADMIN", {"report_type": "STUDENT_LIST", "columns": ["admission_number"]}
    )
    mine = {r[0] for r in trows}
    everyone = {r[0] for r in arows if r[0]}
    mine = {m for m in mine if m}
    assert mine and mine < everyone, "teacher sees a strict subset of the school"
    owned = sql(
        env.db_url,
        "SELECT s.admission_number FROM students s JOIN enrollments e ON e.student_id=s.id "
        "JOIN teacher_class_assignments t ON t.class_id=e.class_id JOIN staff st ON st.id=t.teacher_staff_id JOIN users u ON u.id=st.user_id "
        "WHERE u.email='teacher1@school.test'",
    )
    assert mine <= {r[0] for r in owned}


# ----------------------------------------------------------------------------- RPT-04 injection
PAYLOADS = ['=HYPERLINK("http://x","y")', "+1+1", "@SUM(1)", "-2+3", "\tcmd", "=1+1"]


async def test_formula_like_student_names_are_neutralized_end_to_end(make_renv: Any) -> None:
    env: RepEnv = await make_renv()
    rows = sql(
        env.db_url,
        "SELECT id, full_name FROM students ORDER BY admission_number LIMIT :n".replace(
            ":n", str(len(PAYLOADS))
        ),
    )
    originals = {r["id"]: r["full_name"] for r in rows}
    try:
        for r, p in zip(rows, PAYLOADS, strict=True):
            sql(env.db_url, "UPDATE students SET full_name=$1 WHERE id=$2", p, r["id"])
        out = await env.make("SCHOOL_ADMIN", {"report_type": "STUDENT_LIST"})
        data = await env.download("SCHOOL_ADMIN", out["report_id"])
        from io import BytesIO

        from openpyxl import load_workbook

        wb = load_workbook(BytesIO(data))
        values = [
            c.value for row in wb["Details"].iter_rows() for c in row if isinstance(c.value, str)
        ]
        names = [
            v
            for v in values
            if v.lstrip("'") in {p.lstrip("'") for p in PAYLOADS}
            or any(v.endswith(p) for p in PAYLOADS)
        ]
        assert len(names) >= len(PAYLOADS)
        for row in wb["Details"].iter_rows():
            for c in row:
                assert c.data_type != "f", f"formula cell at {c.coordinate}"
                if isinstance(c.value, str):
                    assert c.value[:1] not in ("=", "+", "-", "@", "\t", "\r"), c.value
    finally:
        for sid, name in originals.items():
            sql(env.db_url, "UPDATE students SET full_name=$1 WHERE id=$2", name, sid)


def test_writer_neutralizes_every_dangerous_prefix() -> None:
    from app.reports.writer import neutralize

    for p in ("=A1", "+1", "-1", "@x", "\tx", "\rx", "\nx"):
        assert neutralize(p).startswith("'")
    assert neutralize("Aman Kumar") == "Aman Kumar" and neutralize("") == ""


# ----------------------------------------------------------------------------- RPT-10 ownership
async def test_only_the_owner_can_see_download_or_cancel(make_renv: Any) -> None:
    env: RepEnv = await make_renv()
    out = await env.make("TEACHER", {"report_type": "STUDENT_LIST"})
    rid = out["report_id"]
    for role in ("SCHOOL_ADMIN", "SUPER_ADMIN", "ACCOUNTANT"):
        for method, path in (
            ("GET", f"/reports/{rid}/status"),
            ("GET", f"/reports/{rid}/download"),
            ("POST", f"/reports/{rid}/cancel"),
        ):
            r = await env.call(role, "request" if False else method, path)
            assert r.status_code == 404, (role, path, r.status_code)
    listing = await env.call("SCHOOL_ADMIN", "GET", "/reports")
    assert rid not in dump(listing.json())
    anon = await env.http.get(f"/api/v1/reports/{rid}/download")
    assert anon.status_code == 401
    assert (await env.call("TEACHER", "GET", f"/reports/{rid}/download")).status_code == 200


async def test_role_change_after_creation_blocks_download_and_is_audited(make_renv: Any) -> None:
    env: RepEnv = await make_renv(ACTOR_CACHE_SECONDS=0)
    out = await env.make("ACCOUNTANT", {"report_type": "PENDING_FEES"})
    uid = sql(env.db_url, "SELECT id FROM users WHERE email='accountant1@school.test'")[0]["id"]
    try:
        sql(env.db_url, "UPDATE users SET role='TEACHER' WHERE id=$1", uid)
        r = await env.call("ACCOUNTANT", "GET", f"/reports/{out['report_id']}/download")
        assert r.status_code == 403 and r.json()["error"]["code"] == "REPORT_NOT_ALLOWED", r.text
        denied = sql(
            env.db_url,
            "SELECT 1 FROM audit_logs WHERE action='REPORT_DENIED' AND resource_id=$1",
            out["report_id"],
        )
        assert denied
    finally:
        sql(env.db_url, "UPDATE users SET role='ACCOUNTANT' WHERE id=$1", uid)


# ----------------------------------------------------------------------------- RPT-12 audit
async def test_audit_rows_exist_and_carry_no_data_values(make_renv: Any) -> None:
    env: RepEnv = await make_renv()
    out = await env.make("SCHOOL_ADMIN", {"report_type": "STUDENT_LIST", "class": "8A"})
    await env.download("SCHOOL_ADMIN", out["report_id"])
    await env.call(
        "TEACHER",
        "POST",
        "/reports",
        json={"spec": {"report_type": "STUDENT_LIST", "columns": ["parent_phone"]}},
    )
    rows = sql(
        env.db_url,
        "SELECT action, metadata FROM audit_logs WHERE resource_id=$1 OR action='REPORT_DENIED'",
        out["report_id"],
    )
    actions = {r["action"] for r in rows}
    assert {
        "REPORT_REQUESTED",
        "REPORT_GENERATED",
        "REPORT_DOWNLOADED",
        "REPORT_DENIED",
    } <= actions, actions
    blob = json.dumps([r["metadata"] for r in rows], default=str)
    names = [r["full_name"] for r in sql(env.db_url, "SELECT full_name FROM students LIMIT 50")]
    assert not any(n in blob for n in names), "no student names in audit metadata"
    assert "9000000" not in blob and "Bearer" not in blob


# ----------------------------------------------------------------------------- RPT-16 dedupe
async def test_identical_request_is_deduplicated(make_renv: Any) -> None:
    env: RepEnv = await make_renv(REPORT_DEDUPE_MINUTES=10)
    spec = {"report_type": "CLASS_SUMMARY", "sort": "class"}
    a = await env.make("SCHOOL_ADMIN", spec)
    b = await env.make("SCHOOL_ADMIN", spec)
    assert a["report_id"] == b["report_id"] and b.get("deduplicated") is True
    c = await env.make("TEACHER", spec)
    assert c["report_id"] != a["report_id"], "never deduplicated across users"


# ----------------------------------------------------------------------------- headers / leaks
async def test_download_headers_and_no_paths_in_responses(
    make_renv: Any,
) -> None:  # RPT-09 (API half)
    env: RepEnv = await make_renv()
    out = await env.make("SCHOOL_ADMIN", {"report_type": "STUDENT_LIST"})
    r = await env.call("SCHOOL_ADMIN", "GET", f"/reports/{out['report_id']}/download")
    assert (
        r.headers["cache-control"] == "no-store"
        and r.headers["x-content-type-options"] == "nosniff"
    )
    assert r.headers["content-disposition"].startswith("attachment")
    assert r.headers["content-type"].startswith("application/vnd.openxmlformats")
    key = sql(env.db_url, "SELECT storage_key FROM report_jobs WHERE id=$1", out["report_id"])[0][
        "storage_key"
    ]
    texts = [dump(out), (await env.call("SCHOOL_ADMIN", "GET", f"/reports/{out['report_id']}/status")).text,
             (await env.call("SCHOOL_ADMIN", "GET", "/reports")).text, r.headers["content-disposition"]]  # fmt: skip
    for t in texts:
        assert key not in t and str(env.store_dir) not in t and "\\" not in t.replace("\\n", "")


async def test_oversized_date_range_is_rejected(make_renv: Any) -> None:
    env: RepEnv = await make_renv()
    r = await env.call(
        "SCHOOL_ADMIN",
        "POST",
        "/reports",
        json={
            "spec": {
                "report_type": "ATTENDANCE_STUDENT",
                "date_from": "2000-01-01",
                "date_to": "2026-12-18",
            }
        },
    )
    assert r.status_code == 422, r.text


@pytest.mark.parametrize(
    "body", [{}, {"spec": {"report_type": "STUDENT_LIST"}, "result_set_id": str(uuid.uuid4())}]
)
async def test_body_must_be_spec_xor_result_set(make_renv: Any, body: dict[str, Any]) -> None:
    env: RepEnv = await make_renv()
    assert (await env.call("SCHOOL_ADMIN", "POST", "/reports", json=body)).status_code == 422
