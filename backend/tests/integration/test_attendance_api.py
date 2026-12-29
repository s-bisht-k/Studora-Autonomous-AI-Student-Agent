"""API-06 (atomic writes), API-09 (attendance rules, audited edits), API-10 (E3 vs oracle)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from app.services import audit as audit_module
from fastapi.testclient import TestClient

from tests.api_helpers import (
    build_world,
    headers_for,
    mark,
    real_today,
    role_headers,
    sql,
    working_days,
)


@pytest.fixture
def world(api: TestClient, mutable_db_url: str) -> Any:
    return build_world(api, mutable_db_url)


@pytest.fixture
def policy(mutable_db_url: str) -> Iterator[Any]:
    """Change the attendance policy for one test, always restoring it."""

    def setter(late_weight: str = "1.0", excused: bool = False) -> None:
        sql(
            mutable_db_url,
            "UPDATE school_settings SET late_weight=$1::numeric, excused_counts_in_denominator=$2 WHERE id=1",
            late_weight,
            excused,
        )

    yield setter
    setter("1.0", False)


def _oracle(statuses: list[str], late_weight: Decimal, excused_in_den: bool) -> Decimal | None:
    present, late, absent, excused = (
        statuses.count(s) for s in ("PRESENT", "LATE", "ABSENT", "EXCUSED")
    )
    eligible = present + late + absent + (excused if excused_in_den else 0)
    if eligible == 0:
        return None
    return Decimal(100) * (Decimal(present) + Decimal(late) * late_weight) / Decimal(eligible)


def _records(url: str, class_id: str) -> dict[str, list[str]]:
    rows = sql(
        url,
        "SELECT r.student_id, r.status FROM attendance_records r JOIN attendance_sessions a ON a.id=r.session_id WHERE a.class_id=$1 ORDER BY a.attendance_date",
        uuid.UUID(class_id),
    )
    out: dict[str, list[str]] = {}
    for r in rows:
        out.setdefault(str(r["student_id"]), []).append(r["status"])
    return out


def _audit(api: TestClient, action: str) -> list[dict[str, Any]]:
    h = role_headers(api, "SUPER_ADMIN")
    return list(
        api.get("/api/v1/audit-logs", headers=h, params={"action": action, "limit": 100}).json()[
            "items"
        ]
    )


# ------------------------------------------------------------------ marking
def test_teacher_marks_whole_roster_with_exceptions(api: TestClient, world: Any) -> None:
    t = headers_for(api, world.teacher)
    day = working_days(world.url, 1)[0]
    r = mark(api, t, world, day, exceptions=[{"student_id": world.student_ids[0], "status": "ABSENT"},
                                             {"student_id": world.student_ids[1], "status": "LATE", "remark": "bus"}])  # fmt: skip
    assert r.status_code == 201, r.text
    assert r.json()["counts"] == {"PRESENT": 3, "ABSENT": 1, "LATE": 1, "EXCUSED": 0}
    rec = _records(world.url, world.class_id)
    assert (
        len(rec) == 5
        and rec[world.student_ids[0]] == ["ABSENT"]
        and rec[world.student_ids[2]] == ["PRESENT"]
    )
    assert (
        len(
            sql(
                world.url,
                "SELECT 1 FROM attendance_sessions WHERE class_id=$1",
                uuid.UUID(world.class_id),
            )
        )
        == 1
    )
    assert [
        x for x in _audit(api, "ATTENDANCE_MARKED") if x["resource_type"] == "attendance_session"
    ]


def test_marking_validation_errors(api: TestClient, world: Any) -> None:
    t = headers_for(api, world.teacher)
    day = working_days(world.url, 1)[0]
    ex = {"student_id": world.student_ids[0], "status": "ABSENT"}
    cases = [
        ({"exceptions": [ex, ex]}, 422, "DUPLICATE_STUDENT"),
        (
            {"exceptions": [{"student_id": str(uuid.uuid4()), "status": "ABSENT"}]},
            422,
            "NOT_IN_CLASS",
        ),
        (
            {"exceptions": [{"student_id": world.student_ids[0], "status": "SICK"}]},
            422,
            "VALIDATION_ERROR",
        ),
        ({"default_status": "MAYBE"}, 422, "VALIDATION_ERROR"),
        ({"surprise": True}, 422, "VALIDATION_ERROR"),
    ]
    for extra, status, code in cases:
        r = mark(api, t, world, day, **extra)
        assert (r.status_code, r.json()["error"]["code"]) == (status, code), extra
    assert _records(world.url, world.class_id) == {}  # nothing partially written
    # another teacher / unknown class -> 404, accountant -> 403
    assert mark(api, headers_for(api, world.other_teacher), world, day).status_code == 404
    assert mark(api, role_headers(api, "ACCOUNTANT"), world, day).status_code == 403
    bad = api.post("/api/v1/attendance/sessions", headers=role_headers(api, "SCHOOL_ADMIN"),
                   json={"class_id": str(uuid.uuid4()), "attendance_date": day.isoformat()})  # fmt: skip
    assert bad.status_code == 404


# ------------------------------------------------------------------ API-09 rules
def test_future_sunday_and_holiday_rejected_then_admin_override(
    api: TestClient, world: Any
) -> None:
    t = headers_for(api, world.teacher)
    admin = role_headers(api, "SCHOOL_ADMIN")
    tomorrow = real_today() + timedelta(days=1)
    assert mark(api, admin, world, tomorrow).json()["error"]["code"] == "FUTURE_DATE"
    sunday = real_today()
    while sunday.weekday() != 6:
        sunday -= timedelta(days=1)
    r = mark(api, admin, world, sunday)
    assert r.status_code == 422 and r.json()["error"]["code"] == "NON_WORKING_DAY"
    # holiday on a normal weekday
    day = working_days(world.url, 3)[2]
    sql(
        world.url,
        "INSERT INTO school_holidays (date, description) VALUES ($1, 'Test holiday')",
        day,
    )
    try:
        assert mark(api, admin, world, day).json()["error"]["code"] == "NON_WORKING_DAY"
        assert (
            mark(api, t, world, day, override_non_working_day=True, reason="x").status_code == 403
        )
        no_reason = mark(api, admin, world, day, override_non_working_day=True)
        assert no_reason.json()["error"]["code"] == "REASON_REQUIRED"
        ok = mark(
            api, admin, world, day, override_non_working_day=True, reason="Special working day"
        )
        assert ok.status_code == 201, ok.text
        assert [
            x
            for x in _audit(api, "ATTENDANCE_NON_WORKING_OVERRIDE")
            if x["metadata"]["reason"] == "Special working day"
        ]
    finally:
        sql(world.url, "DELETE FROM school_holidays WHERE date=$1", day)


def test_working_override_holiday_row_allows_marking(api: TestClient, world: Any) -> None:
    admin = role_headers(api, "SCHOOL_ADMIN")
    sunday = real_today()
    while sunday.weekday() != 6:
        sunday -= timedelta(days=1)
    sql(
        world.url,
        "INSERT INTO school_holidays (date, description, is_working_override) VALUES ($1, 'Working Sunday', true)",
        sunday,
    )
    try:
        assert mark(api, headers_for(api, world.teacher), world, sunday).status_code in (201, 403)
        assert mark(api, admin, world, sunday, reason="back-fill").status_code == 201
    finally:
        sql(world.url, "DELETE FROM school_holidays WHERE date=$1", sunday)


def test_teacher_edit_window_and_admin_reason(api: TestClient, world: Any) -> None:
    t = headers_for(api, world.teacher)
    admin = role_headers(api, "SCHOOL_ADMIN")
    old = working_days(world.url, 6)[5]
    closed = mark(api, t, world, old)
    assert (
        closed.status_code == 403 and closed.json()["error"]["code"] == "ATTENDANCE_WINDOW_CLOSED"
    )
    assert mark(api, admin, world, old).json()["error"]["code"] == "REASON_REQUIRED"
    assert mark(api, admin, world, old, reason="Register found late").status_code == 201
    days = int(sql(world.url, "SELECT teacher_attendance_edit_days d FROM school_settings")[0]["d"])
    inside = working_days(world.url, 1, start=real_today() - timedelta(days=days))[0]
    assert (real_today() - inside).days <= days + 3  # sanity of the helper
    assert mark(api, t, world, working_days(world.url, 1)[0]).status_code == 201


def test_edits_are_recorded_old_to_new_and_audited(api: TestClient, world: Any) -> None:
    t = headers_for(api, world.teacher)
    day = working_days(world.url, 1)[0]
    assert mark(api, t, world, day).status_code == 201
    sid = world.student_ids[3]
    again = mark(api, t, world, day, exceptions=[{"student_id": sid, "status": "ABSENT"}])
    assert (
        again.status_code == 201
        and again.json()["changed"] == 1
        and again.json()["created"] is False
    )
    rows = sql(
        world.url,
        "SELECT e.old_status, e.new_status, e.edited_by FROM attendance_edits e JOIN attendance_records r ON r.id=e.record_id WHERE r.student_id=$1",
        uuid.UUID(sid),
    )
    assert [(r["old_status"], r["new_status"]) for r in rows] == [("PRESENT", "ABSENT")]
    ev = [x for x in _audit(api, "ATTENDANCE_EDITED") if x["metadata"].get("student_id") == sid]
    assert (
        ev
        and ev[0]["metadata"]["old_value"] == "PRESENT"
        and ev[0]["metadata"]["new_value"] == "ABSENT"
    )
    assert (
        len(
            sql(
                world.url,
                "SELECT 1 FROM attendance_sessions WHERE class_id=$1",
                uuid.UUID(world.class_id),
            )
        )
        == 1
    )
    unchanged = mark(api, t, world, day, exceptions=[{"student_id": sid, "status": "ABSENT"}])
    assert unchanged.json()["changed"] == 0  # idempotent re-save writes no edit rows


def test_joiner_after_register_is_added_on_resave(api: TestClient, world: Any) -> None:
    t = headers_for(api, world.teacher)
    admin = role_headers(api, "SCHOOL_ADMIN")
    day = working_days(world.url, 1)[0]
    assert mark(api, t, world, day).status_code == 201
    new = api.post(
        "/api/v1/students",
        headers=admin,
        json={
            "admission_number": "WJ" + uuid.uuid4().hex[:6].upper(),
            "full_name": "Late Joiner",
            "admission_date": "2025-01-01",
            "class_id": world.class_id,
        },
    ).json()
    assert mark(api, t, world, day).status_code == 201
    assert _records(world.url, world.class_id)[new["id"]] == ["PRESENT"]


# ------------------------------------------------------------------ API-06
def test_failed_write_leaves_no_partial_attendance(
    api: TestClient, world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    t = headers_for(api, world.teacher)
    day = working_days(world.url, 1)[0]
    real = audit_module.log

    async def boom(session: Any, **kw: Any) -> None:
        if kw.get("action") == "ATTENDANCE_MARKED":
            raise RuntimeError("simulated failure after the rows were written")
        await real(session, **kw)

    monkeypatch.setattr(audit_module, "log", boom)
    r = mark(api, t, world, day)
    assert r.status_code == 500
    monkeypatch.undo()
    assert (
        sql(
            world.url,
            "SELECT 1 FROM attendance_sessions WHERE class_id=$1",
            uuid.UUID(world.class_id),
        )
        == []
    )
    assert _records(world.url, world.class_id) == {}
    assert mark(api, t, world, day).status_code == 201  # and a retry works


# ------------------------------------------------------------------ API-10 percentage vs oracle
@pytest.mark.parametrize(
    "late_weight,excused", [("1.0", False), ("0.5", False), ("1.0", True), ("0.5", True)]
)
def test_percentages_match_oracle_for_every_policy(
    api: TestClient, world: Any, policy: Any, late_weight: str, excused: bool
) -> None:
    policy(late_weight, excused)
    admin = role_headers(api, "SCHOOL_ADMIN")
    days = working_days(world.url, 6)
    s = world.student_ids
    plan = {
        days[0]: [(s[0], "ABSENT"), (s[1], "LATE"), (s[2], "EXCUSED"), (s[4], "EXCUSED")],
        days[1]: [
            (s[0], "ABSENT"),
            (s[1], "LATE"),
            (s[2], "EXCUSED"),
            (s[3], "ABSENT"),
            (s[4], "EXCUSED"),
        ],
        days[2]: [(s[0], "LATE"), (s[2], "EXCUSED"), (s[4], "EXCUSED")],
        days[3]: [(s[2], "EXCUSED"), (s[4], "EXCUSED")],
        days[4]: [(s[2], "EXCUSED"), (s[4], "EXCUSED")],
    }
    for day, exs in plan.items():
        r = mark(
            api,
            admin,
            world,
            day,
            reason="oracle setup",
            exceptions=[{"student_id": a, "status": b} for a, b in exs],
        )
        assert r.status_code == 201, r.text
    rec = _records(world.url, world.class_id)
    summary = api.get(
        f"/api/v1/classes/{world.class_id}/attendance",
        headers=admin,
        params={"date_from": days[-1].isoformat(), "date_to": days[0].isoformat()},
    ).json()
    by_id = {x["student_id"]: x for x in summary["students"]}
    lw = Decimal(late_weight)
    for sid in s:
        expected = _oracle(rec[sid], lw, excused)
        got = by_id[sid]["attendance_pct"]
        if expected is None:
            assert got is None, sid
        else:
            assert got == str(expected.quantize(Decimal("0.01"))), (sid, got, expected)
        single = api.get(
            f"/api/v1/students/{sid}/attendance",
            headers=admin,
            params={"date_from": days[-1].isoformat(), "date_to": days[0].isoformat()},
        ).json()
        assert single["attendance_pct"] == got and single["no_data"] is (expected is None)
    if not excused:
        assert by_id[s[4]]["attendance_pct"] is None  # only EXCUSED days => "no data", not 0%
        assert summary["no_data_students"] == 2  # s[2] and s[4] were only ever EXCUSED
    assert "EXCUSED" in summary["definition"] or not excused
    assert summary["range"]["defaulted"] is False


def test_default_range_is_academic_year_to_date_and_stated(api: TestClient, world: Any) -> None:
    admin = role_headers(api, "SCHOOL_ADMIN")
    mark(api, admin, world, working_days(world.url, 1)[0])
    body = api.get(f"/api/v1/students/{world.student_ids[0]}/attendance", headers=admin).json()
    year_start = sql(world.url, "SELECT start_date d FROM academic_years WHERE is_current")[0][
        "d"
    ].isoformat()
    assert body["range"] == {"from": year_start, "to": real_today().isoformat(), "defaulted": True}
    assert body["attendance_pct"] == "100.00" and "no eligible" in body["definition"]
    assert (
        api.get(
            f"/api/v1/students/{world.student_ids[0]}/attendance",
            headers=admin,
            params={"date_from": "2026-12-31", "date_to": "2026-01-01"},
        ).status_code
        == 422
    )
    assert (
        api.get(
            f"/api/v1/students/{world.student_ids[0]}/attendance",
            headers=admin,
            params={"date_from": "2000-01-01", "date_to": "2026-01-01"},
        ).status_code
        == 422
    )


def test_class_wise_summary_and_daily_view(api: TestClient, world: Any) -> None:
    admin = role_headers(api, "SCHOOL_ADMIN")
    days = working_days(world.url, 2)
    for d in days:
        mark(
            api,
            admin,
            world,
            d,
            reason="setup",
            exceptions=[{"student_id": world.student_ids[0], "status": "ABSENT"}],
        )
    params = {"date_from": days[-1].isoformat(), "date_to": days[0].isoformat()}
    daily = api.get(
        f"/api/v1/classes/{world.class_id}/attendance",
        headers=admin,
        params={**params, "view": "daily"},
    ).json()
    assert [x["absent"] for x in daily["days"]] == [1, 1] and daily["days"][0]["present"] == 4
    summ = api.get(
        "/api/v1/attendance/summary", headers=admin, params={**params, "grade": "7"}
    ).json()
    mine = next(i for i in summ["items"] if i["class_id"] == world.class_id)
    assert mine["attendance_pct"] == "80.00" and mine["days_marked"] == 2
    t_items = api.get(
        "/api/v1/attendance/summary", headers=headers_for(api, world.teacher), params=params
    ).json()["items"]
    assert [i["class_id"] for i in t_items] == [world.class_id]  # scoped
