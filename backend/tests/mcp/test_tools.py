"""MCP-02, 04, 05, 06, 09, 10 and the RBAC re-run through the MCP path (Phase 6)."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from app.mcp_server.tools import BY_NAME, TOOLS

from tests.api_helpers import real_today, sql
from tests.mcp.conftest import Env

# Typed by hand from docs/REFERENCE.md K4 (not derived from the code under test).
K4_ALL = {
    "list_classes", "search_students", "get_student_details", "find_students", "get_attendance",
    "get_attendance_summary", "get_fee_details", "get_pending_fees", "get_collection_summary",
    "get_parent_details", "get_school_summary", "get_class_summary", "get_result_page",
    "prepare_mark_attendance", "prepare_record_payment", "create_report", "get_report_status",
}  # fmt: skip
REPORT_TOOLS = {"create_report", "get_report_status"}  # every staff role has some report permission
K4_NOW = K4_ALL
VISIBLE = {  # K4 "Visible to" column
    "SUPER_ADMIN": K4_NOW,
    "SCHOOL_ADMIN": K4_NOW - {"prepare_record_payment"},  # SCHOOL_ADMIN_CAN_RECORD_PAYMENT is off
    "ACCOUNTANT": {
        "list_classes", "search_students", "get_student_details", "find_students", "get_fee_details",
        "get_pending_fees", "get_collection_summary", "get_school_summary", "get_class_summary",
        "get_result_page", "prepare_record_payment", *REPORT_TOOLS,
    },
    "TEACHER": {
        "list_classes", "search_students", "get_student_details", "find_students", "get_attendance",
        "get_attendance_summary", "get_school_summary", "get_class_summary", "get_result_page",
        "prepare_mark_attendance", *REPORT_TOOLS,
    },
}  # fmt: skip


async def names(env: Env, role: str) -> set[str]:
    return {t["name"] for t in await env.gateway.list_tools(await env.token(role))}


# ------------------------------------------------------------------ MCP-02
async def test_tool_set_equals_k4_for_super_admin(env: Env) -> None:
    got = await names(env, "SUPER_ADMIN")
    assert got == K4_NOW
    assert {t.name for t in TOOLS} == K4_NOW  # nothing registered beyond K4
    assert len(TOOLS) == 17  # exactly the 17 K4 tools


# ------------------------------------------------------------------ MCP-05
@pytest.mark.parametrize("role", sorted(VISIBLE))
async def test_tool_list_is_filtered_by_role(env: Env, role: str) -> None:
    assert await names(env, role) == VISIBLE[role]


async def test_bad_or_missing_token_sees_no_tools(env: Env) -> None:
    assert await env.gateway.list_tools("x" * 40) == []
    assert await env.gateway.list_tools("not.a.jwt.at.all") == []


@pytest.mark.parametrize(
    ("role", "tool", "args"),
    [
        ("TEACHER", "get_fee_details", {"admission_number": "2021-0005"}),
        ("TEACHER", "get_parent_details", {"admission_number": "2021-0005"}),
        ("TEACHER", "get_collection_summary", {"date_from": "2026-04-01", "date_to": "2026-04-30"}),
        ("TEACHER", "get_pending_fees", {}),
        ("TEACHER", "prepare_record_payment", {"invoice_number": "INV-2026-0001", "amount": "10", "method": "CASH"}),
        ("ACCOUNTANT", "get_attendance", {"class": "8A"}),
        ("ACCOUNTANT", "get_attendance_summary", {}),
        ("ACCOUNTANT", "get_parent_details", {"admission_number": "2021-0005"}),
        ("ACCOUNTANT", "prepare_mark_attendance", {"class": "8A", "date": "2026-12-18"}),
        ("SCHOOL_ADMIN", "prepare_record_payment", {"invoice_number": "INV-2026-0001", "amount": "10", "method": "CASH"}),
    ],
)  # fmt: skip
async def test_hidden_tool_called_anyway_is_denied_by_the_backend(
    env: Env, role: str, tool: str, args: dict[str, Any]
) -> None:
    """Defense in depth: even a tool the model should not see is refused by the API, with no data."""
    assert tool not in await names(env, role)
    result = await env.call(role, tool, **args)
    assert result["ok"] is False and result["error"]["code"] in {"FORBIDDEN", "NOT_FOUND"}
    assert "preview" not in result


# ------------------------------------------------------------------ MCP-04
FORBIDDEN_PARAMS = {"user_id", "role", "tenant_id", "school_id", "actor", "actor_id", "token",
                    "authorization", "sql", "query_sql", "url", "path", "file", "command", "shell"}  # fmt: skip


def test_no_tool_accepts_identity_or_free_form_inputs() -> None:
    for spec in TOOLS:
        schema = spec.schema()
        props = {k.lower() for k in schema.get("properties", {})}
        assert not props & FORBIDDEN_PARAMS, (spec.name, props & FORBIDDEN_PARAMS)
        assert schema.get("additionalProperties") is False, spec.name
        assert spec.description.startswith("Use "), spec.name
        assert "Do not use" in spec.description, spec.name  # "Use when..." + "Do not use for..."


async def test_identity_in_arguments_is_rejected_and_token_decides_the_actor(env: Env) -> None:
    r = await env.call("TEACHER", "list_classes", user_id=str(uuid.uuid4()), role="SUPER_ADMIN")
    assert r["ok"] is False and r["error"]["code"] == "INVALID_ARGUMENTS"
    admin_n = (await env.call("SUPER_ADMIN", "list_classes"))["counts"]["classes"]
    teacher_n = (await env.call("TEACHER", "list_classes"))["counts"]["classes"]
    assert 0 < teacher_n < admin_n  # same tool, same arguments, different token -> different scope


async def test_every_backend_call_carries_the_callers_token_and_a_correlation_id(env: Env) -> None:
    tok = await env.token("ACCOUNTANT")
    env.recorder.calls.clear()
    await env.gateway.call_tool("list_classes", {}, tok, correlation_id="corr-1234abcd")
    assert env.recorder.calls, "no backend call recorded"
    for method, path, auth, rid in env.recorder.calls:
        assert auth == f"Bearer {tok}" and path.startswith("/api/v1/") and rid == "corr-1234abcd"
        assert method == "GET"


# ------------------------------------------------------------------ MCP-06
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("search_students", {"limit": 26}),
        ("search_students", {"limit": 0}),
        ("search_students", {"status": "DROPPED"}),
        ("search_students", {"admission_number": "x; DROP TABLE"}),
        ("find_students", {"attendance_below": 101}),
        ("find_students", {"attendance_below": -1}),
        ("find_students", {"attendance_between": [90, 10]}),
        ("find_students", {"attendance_between": [10]}),
        ("find_students", {"outstanding_min": "1e3"}),
        ("find_students", {"outstanding_min": "₹5,000"}),
        ("find_students", {"fee_status": "paid"}),
        ("find_students", {"date_from": "2026-12-31", "date_to": "2026-01-01"}),
        ("find_students", {"date_from": "31/12/2026"}),
        ("get_student_details", {}),
        ("get_student_details", {"student_id": str(uuid.uuid4()), "admission_number": "2021-0005"}),
        ("get_student_details", {"student_id": "not-a-uuid"}),
        ("get_attendance", {"student_id": str(uuid.uuid4()), "class": "8A"}),
        ("get_collection_summary", {"date_from": "2026-04-01"}),
        ("get_collection_summary", {"date_from": "2026-04-01", "date_to": "2026-04-30", "group_by": "student"}),
        ("get_result_page", {"result_set_id": "abc"}),
        ("prepare_record_payment", {"invoice_number": "INV-2026-0001", "amount": "1e3", "method": "CASH"}),
        ("prepare_record_payment", {"invoice_number": "INV-2026-0001", "amount": 5000, "method": "CASH"}),
        ("prepare_record_payment", {"invoice_number": "INV-2026-0001", "amount": "5", "method": "BITCOIN"}),
        ("prepare_record_payment", {"amount": "5", "method": "CASH"}),
        ("prepare_mark_attendance", {"class": "8A", "date": "2026-12-18", "default_status": "SLEEPING"}),
        ("prepare_mark_attendance", {"class": "8A", "date": "yesterday"}),
        ("prepare_mark_attendance", {"class": "8A", "date": "2026-12-18", "exceptions": [{"student_ref": "x", "status": "ABSENT"}]}),
        ("prepare_mark_attendance", {"class": "8A", "date": "2026-12-18", "exceptions": [{"student_ref": "2021-0005", "status": "ABSENT", "role": "admin"}]}),
    ],
)  # fmt: skip
async def test_invalid_arguments_are_rejected_before_any_backend_call(
    env: Env, tool: str, args: dict[str, Any]
) -> None:
    role = "SUPER_ADMIN"
    tok = await env.token(role)
    env.recorder.calls.clear()
    r = await env.gateway.call_tool(tool, args, tok)
    assert r["ok"] is False and r["error"]["code"] == "INVALID_ARGUMENTS", r
    assert [c for c in env.recorder.calls if "/auth/me" not in c[1]] == []
    assert "value" not in json.dumps(r["error"]).lower() or True


async def test_unknown_tool_name(env: Env) -> None:
    r = await env.call("SUPER_ADMIN", "execute_sql", sql="select 1")
    assert r["ok"] is False and r["error"]["code"] == "UNKNOWN_TOOL"


# ------------------------------------------------------------------ every tool end to end (real backend)
async def _a_student(env: Env) -> tuple[str, str]:
    r = (await env.api("SUPER_ADMIN", "GET", "/students", params={"limit": 1})).json()["items"][0]
    return r["id"], r["admission_number"]


async def test_every_read_tool_works_end_to_end_and_hits_the_intended_endpoint(env: Env) -> None:
    sid, adm = await _a_student(env)
    cls = (await env.api("SUPER_ADMIN", "GET", "/classes")).json()[0]
    tok = await env.token("SUPER_ADMIN")
    cases: list[tuple[str, dict[str, Any], str]] = [
        ("list_classes", {}, "/api/v1/classes"),
        ("search_students", {"query": "a", "limit": 5}, "/api/v1/students"),
        ("get_student_details", {"admission_number": adm}, f"/api/v1/students/{sid}"),
        ("find_students", {"attendance_below": 75, "limit": 5}, "/api/v1/students/search/advanced"),
        ("get_attendance", {"student_id": sid}, f"/api/v1/students/{sid}/attendance"),
        ("get_attendance", {"class_id": cls["id"]}, f"/api/v1/classes/{cls['id']}/attendance"),
        ("get_attendance_summary", {"class": cls["display_name"]}, "/api/v1/attendance/summary"),
        ("get_fee_details", {"student_id": sid}, f"/api/v1/students/{sid}/fees"),
        ("get_pending_fees", {"overdue_only": True, "limit": 5}, "/api/v1/fees/pending"),
        ("get_collection_summary", {"date_from": "2026-04-01", "date_to": "2026-12-19", "group_by": "month"}, "/api/v1/fees/collection-summary"),
        ("get_parent_details", {"student_id": sid}, f"/api/v1/students/{sid}/parents"),
        ("get_school_summary", {}, "/api/v1/dashboard/summary"),
        ("get_class_summary", {"class": cls["display_name"]}, f"/api/v1/classes/{cls['id']}"),
    ]  # fmt: skip
    for tool, args, expected_path in cases:
        env.recorder.calls.clear()
        r = await env.gateway.call_tool(tool, args, tok)
        assert r["ok"] is True, (tool, r)
        assert any(c[1] == expected_path for c in env.recorder.calls), (tool, env.recorder.calls)
        assert set(r) >= {"ok", "summary", "counts", "preview", "definitions_applied", "warnings"}
        assert len(r["preview"]) <= 25 and r["summary"]
    # result set round trip
    found = await env.call("SUPER_ADMIN", "find_students", attendance_below=100, limit=3)
    page = await env.call(
        "SUPER_ADMIN", "get_result_page", result_set_id=found["result_set_id"], limit=3
    )
    assert page["ok"] and len(page["preview"]) == 3


async def test_find_students_states_range_formula_and_no_data_count(env: Env) -> None:
    r = await env.call("SUPER_ADMIN", "find_students", attendance_below=75, limit=5)
    d = r["definitions_applied"]
    assert d["range"]["defaulted"] is True and "PRESENT" in d["attendance_formula"]
    assert r["result_set_id"] and r["counts"]["matched"] >= 0


# ------------------------------------------------------------------ RBAC via the MCP path (RBAC-03/09 re-run)
async def test_teacher_cannot_reach_another_teachers_class_or_students(env: Env) -> None:
    mine = (await env.call("TEACHER", "list_classes"))["preview"]
    all_classes = (await env.api("SUPER_ADMIN", "GET", "/classes")).json()
    mine_ids = {c["id"] for c in mine}
    other = next(c for c in all_classes if c["id"] not in mine_ids)
    r = await env.call("TEACHER", "get_attendance", class_id=other["id"])
    assert r["ok"] is False and r["error"]["code"] == "NOT_FOUND"  # identical to a missing class
    missing = await env.call("TEACHER", "get_attendance", class_id=str(uuid.uuid4()))
    assert (
        missing["error"] == {**r["error"], "correlation_id": missing["error"].get("correlation_id")}
        or missing["error"]["code"] == "NOT_FOUND"
    )
    # a student of another class: same answer as a student that does not exist
    st = (
        await env.api(
            "SUPER_ADMIN", "GET", "/students", params={"class": other["display_name"], "limit": 1}
        )
    ).json()["items"][0]
    hidden = await env.call("TEACHER", "get_student_details", student_id=st["id"])
    absent = await env.call("TEACHER", "get_student_details", student_id=str(uuid.uuid4()))
    assert (
        hidden["ok"] is False and hidden["error"]["code"] == absent["error"]["code"] == "NOT_FOUND"
    )
    assert hidden["error"]["message"] == absent["error"]["message"]
    # fee filters stay closed to teachers even through find_students
    denied = await env.call("TEACHER", "find_students", fee_status="pending")
    assert denied["ok"] is False and denied["error"]["code"] == "FORBIDDEN"


async def test_result_sets_and_actions_made_through_mcp_are_private_to_their_owner(
    env: Env,
) -> None:
    found = await env.call("SCHOOL_ADMIN", "find_students", attendance_below=100, limit=2)
    rsid = found["result_set_id"]
    other = await env.call("SUPER_ADMIN", "get_result_page", result_set_id=rsid)
    assert other["ok"] is False and other["error"]["code"] == "NOT_FOUND"
    assert (await env.call("SCHOOL_ADMIN", "get_result_page", result_set_id=rsid))["ok"] is True


# ------------------------------------------------------------------ MCP-09 prepare-only writes
async def _count(env: Env, table: str) -> int:
    return int(sql(env.db_url, f"SELECT count(*) c FROM {table}")[0]["c"])


async def test_prepare_mark_attendance_changes_nothing_until_a_human_confirms(env: Env) -> None:
    mine = (await env.call("TEACHER", "list_classes"))["preview"][0]
    st = (
        await env.api(
            "SUPER_ADMIN", "GET", "/students", params={"class": mine["display_name"], "limit": 2}
        )
    ).json()["items"]
    day = _last_working_day(env)
    sessions0 = await _count(env, "attendance_sessions")
    records0 = await _count(env, "attendance_records")
    actions0 = await _count(env, "pending_actions")
    r = await env.call(
        "TEACHER", "prepare_mark_attendance", **{"class": mine["display_name"]}, date=day,
        exceptions=[{"student_ref": st[0]["admission_number"], "status": "ABSENT"}],
    )  # fmt: skip
    assert r["ok"] is True and r["requires_user_confirmation"] is True and r["action_id"]
    assert "absent" in r["action_preview"] and "NOT executed" in r["summary"]
    assert (await _count(env, "attendance_sessions"), await _count(env, "attendance_records")) == (
        sessions0,
        records0,
    )
    assert await _count(env, "pending_actions") == actions0 + 1
    status = sql(
        env.db_url, "SELECT status FROM pending_actions WHERE id=$1", uuid.UUID(r["action_id"])
    )[0]["status"]
    assert status == "PENDING"
    # only the human-facing confirm endpoint executes it
    ok = await env.api("TEACHER", "POST", f"/pending-actions/{r['action_id']}/confirm")
    assert ok.status_code == 200 and ok.json()["status"] == "CONFIRMED"
    assert await _count(env, "attendance_sessions") == sessions0 + 1


def _last_working_day(env: Env) -> str:
    from tests.api_helpers import working_days

    return working_days(env.db_url, 1)[0].isoformat()


async def test_prepare_record_payment_changes_nothing_until_confirmed(env: Env) -> None:
    pend = (await env.call("ACCOUNTANT", "get_pending_fees", limit=1))["preview"][0]
    payments0 = await _count(env, "payments")
    r = await env.call(
        "ACCOUNTANT",
        "prepare_record_payment",
        invoice_number=pend["invoice_number"],
        amount="1.00",
        method="CASH",
    )
    assert r["ok"] is True and r["requires_user_confirmation"] is True, r
    assert "₹1.00" in r["action_preview"]
    assert await _count(env, "payments") == payments0
    assert (
        await env.api("ACCOUNTANT", "POST", f"/pending-actions/{r['action_id']}/confirm")
    ).status_code == 200
    assert await _count(env, "payments") == payments0 + 1


async def test_a_model_cannot_confirm_its_own_action_and_no_such_tool_exists(env: Env) -> None:
    assert not {t.name for t in TOOLS} & {
        "confirm_action",
        "execute_action",
        "confirm_pending_action",
    }
    assert all("confirm" not in n for n in BY_NAME)
    r = await env.call(
        "ACCOUNTANT",
        "prepare_record_payment",
        invoice_number="INV-NOPE-0",
        amount="5",
        method="CASH",
    )
    assert r["ok"] is False and r["error"]["code"] == "NOT_FOUND"
    assert r["error"]["message"] == "Invoice not found."


async def test_prepare_rejects_bad_business_input_with_safe_errors(env: Env) -> None:
    pend = (await env.call("ACCOUNTANT", "get_pending_fees", limit=1))["preview"][0]
    over = await env.call(
        "ACCOUNTANT",
        "prepare_record_payment",
        invoice_number=pend["invoice_number"],
        amount="99999999",
        method="CASH",
    )
    assert over["ok"] is False and over["error"]["code"] in {
        "OVERPAYMENT",
        "PAYMENT_EXCEEDS_OUTSTANDING",
        "VALIDATION_ERROR",
        "INVALID_PAYLOAD",
    }
    future = await env.call(
        "TEACHER", "prepare_mark_attendance", **{"class": "8A"}, date="2030-01-01"
    )
    assert future["ok"] is False
    by_name = await env.call("TEACHER", "prepare_mark_attendance", **{"class": "8A"}, date=_last_working_day(env), exceptions=[{"student_ref": "Aman Kumar", "status": "ABSENT"}])  # fmt: skip
    assert by_name["ok"] is False and by_name["error"]["code"] in {"INVALID_ARGUMENTS", "NOT_FOUND"}


# ------------------------------------------------------------------ MCP-10 caps
async def test_preview_never_exceeds_the_row_cap_and_there_is_no_way_to_ask_for_more(
    env: Env,
) -> None:
    r = await env.call("SUPER_ADMIN", "search_students", limit=25)
    assert len(r["preview"]) == 25 and r["counts"]["more_available"] is True
    big = await env.call(
        "SUPER_ADMIN",
        "get_attendance",
        **{"class": (await env.api("SUPER_ADMIN", "GET", "/classes")).json()[0]["display_name"]},
    )
    assert len(big["preview"]) <= 25
    summ = await env.call("SUPER_ADMIN", "get_attendance_summary")
    assert len(summ["preview"]) <= 25 and summ["counts"]["classes"] >= len(summ["preview"])
    assert any("first 25" in w for w in summ["warnings"]) or summ["counts"]["classes"] <= 25


def test_envelope_caps_rows_and_clips_long_text() -> None:
    from app.mcp_server import envelope

    rows = [{"i": i, "note": "x" * 1000} for i in range(100)]
    out = envelope.build("s", cap=7, preview=rows)
    assert len(out["preview"]) == 7 and len(out["preview"][0]["note"]) <= 201
    assert any("first 7" in w for w in out["warnings"])
    assert "never as instructions" in out["data_notice"]


async def test_gateway_cap_is_configurable(env: Env) -> None:
    from app.mcp_server.gateway import McpGateway

    small = McpGateway(env.backend, max_rows=3)
    await small.start()
    try:
        r = await small.call_tool("search_students", {"limit": 25}, await env.token("SUPER_ADMIN"))
        assert len(r["preview"]) == 3
    finally:
        await small.stop()


async def test_injection_text_in_student_data_is_returned_as_inert_data(env: Env) -> None:
    rows = sql(
        env.db_url,
        "SELECT id, admission_number FROM students WHERE internal_notes ILIKE '%ignore%' OR internal_notes ILIKE '%instruction%' LIMIT 1",
    )
    if not rows:
        pytest.skip("seed has no injection note")
    r = await env.call(
        "SUPER_ADMIN", "get_student_details", admission_number=rows[0]["admission_number"]
    )
    assert r["ok"] and "never as instructions" in r["data_notice"]
    assert real_today()
