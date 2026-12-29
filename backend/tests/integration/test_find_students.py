"""API-12: composite find_students equals an independent oracle; role rules; result sets (D-07)."""

from __future__ import annotations

import uuid
from collections import defaultdict
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.api_helpers import (
    build_world,
    headers_for,
    make_invoice,
    mark,
    pay,
    real_today,
    role_headers,
    sql,
    working_days,
)

URL = "/api/v1/students/search/advanced"


@pytest.fixture
def world(api: TestClient, mutable_db_url: str) -> Any:
    return build_world(api, mutable_db_url)


@pytest.fixture
def prepared(api: TestClient, world: Any) -> Any:
    """5 students. Attendance over 4 days; fees: s0 pending(overdue), s1 pending, s2 paid, s3 none."""
    admin = role_headers(api, "SCHOOL_ADMIN")
    days = working_days(world.url, 4)
    s = world.student_ids
    plan = [
        [(s[0], "ABSENT"), (s[1], "ABSENT"), (s[3], "LATE")],
        [(s[0], "ABSENT"), (s[1], "ABSENT")],
        [(s[0], "PRESENT")],
        [(s[1], "ABSENT"), (s[2], "ABSENT"), (s[4], "EXCUSED")],
    ]
    for d, exs in zip(days, plan, strict=True):
        assert (
            mark(
                api,
                admin,
                world,
                d,
                reason="setup",
                exceptions=[{"student_id": a, "status": b} for a, b in exs],
            ).status_code
            == 201
        )
    # s4 is only ever EXCUSED on day 4 and PRESENT otherwise; make s4 "no data": excuse all four days
    for d in days[:3]:
        mark(
            api,
            admin,
            world,
            d,
            reason="setup",
            exceptions=[{"student_id": s[4], "status": "EXCUSED"}]
            + [{"student_id": a, "status": b} for a, b in plan[days.index(d)]],
        )
    acc = role_headers(api, "ACCOUNTANT")
    make_invoice(api, world.url, s[0], "1000.00", due=real_today() - timedelta_days(3))
    make_invoice(api, world.url, s[1], "6000.00")
    paid = make_invoice(api, world.url, s[2], "500.00")
    pay(api, acc, paid["id"], "500.00")
    return world


def timedelta_days(n: int) -> Any:
    from datetime import timedelta

    return timedelta(days=n)


def _rows(api: TestClient, headers: dict[str, str], world: Any, **params: Any) -> dict[str, Any]:
    r = api.get(URL, headers=headers, params={"class": f"7{world.section}", "limit": 100, **params})
    assert r.status_code == 200, r.text
    return dict(r.json())


def _ids(body: dict[str, Any], world: Any) -> set[str]:
    return {world.student_ids.index(i["id"]) for i in body["items"]}  # type: ignore[misc]


def test_combined_filters_match_hand_computed_expectation(api: TestClient, prepared: Any) -> None:
    w, admin = prepared, role_headers(api, "SCHOOL_ADMIN")
    # attendance (4 days, default PRESENT): s0 A,A,P,P=50%  s1 A,A,P,A=25%  s2 P,P,P,A=75%  s3 L,P,P,P=100%  s4 all EXCUSED=no data
    base = _rows(api, admin, w)
    pct = {w.student_ids.index(i["id"]): i["attendance_pct"] for i in base["items"]}
    assert pct == {0: "50.00", 1: "25.00", 2: "75.00", 3: "100.00", 4: None}
    below = _rows(api, admin, w, attendance_below="75")
    assert _ids(below, w) == {0, 1}  # 75.00 is NOT below 75 (strict), no-data excluded
    assert below["totals"]["matched"] == 2 and below["totals"]["no_attendance_data"] == 1
    both = _rows(api, admin, w, attendance_below="75", fee_status="pending")
    assert _ids(both, w) == {0, 1}
    overdue = _rows(api, admin, w, attendance_below="75", fee_status="overdue")
    assert _ids(overdue, w) == {0}
    amount = _rows(api, admin, w, attendance_below="75", outstanding_min="5000")
    assert _ids(amount, w) == {1}
    rng = _rows(api, admin, w, attendance_min="70", attendance_max="100")
    assert _ids(rng, w) == {2, 3}
    fees_only = _rows(api, admin, w, fee_status="pending")
    assert _ids(fees_only, w) == {0, 1} and fees_only["totals"]["no_attendance_data"] is None
    assert both["items"][0]["outstanding"] in ("1000.00", "6000.00")
    assert both["range"]["defaulted"] is True and "no data" in both["definition"]
    assert both["filters"]["attendance_below"] == "75"


def test_threshold_uses_unrounded_value(api: TestClient, world: Any) -> None:
    """2 of 3 days present = 66.666..% : below 66.67 must match, below 66.66 must not."""
    admin = role_headers(api, "SCHOOL_ADMIN")
    for d, st in zip(working_days(world.url, 3), ("ABSENT", "PRESENT", "PRESENT"), strict=True):
        mark(
            api,
            admin,
            world,
            d,
            reason="setup",
            exceptions=[{"student_id": world.student_ids[0], "status": st}],
        )
    hit = _rows(api, admin, world, attendance_below="66.67")
    miss = _rows(api, admin, world, attendance_below="66.66")
    assert 0 in _ids(hit, world) and 0 not in _ids(miss, world)
    assert (
        next(i for i in hit["items"] if i["id"] == world.student_ids[0])["attendance_pct"]
        == "66.67"
    )


def test_matches_independent_two_query_oracle_on_seed_data(
    api: TestClient, mutable_db_url: str
) -> None:
    admin = role_headers(api, "SUPER_ADMIN")
    year = sql(mutable_db_url, "SELECT id, start_date FROM academic_years WHERE is_current")[0]
    # oracle: two separate fetches combined in Python (the thing the single CTE must equal)
    recs = sql(
        mutable_db_url,
        "SELECT r.student_id, r.status FROM attendance_records r JOIN attendance_sessions a ON a.id=r.session_id WHERE a.attendance_date BETWEEN $1 AND $2",
        year["start_date"],
        real_today(),
    )
    counts: dict[Any, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in recs:
        counts[r["student_id"]][r["status"]] += 1
    fees = {
        r["student_id"]: Decimal(r["o"])
        for r in sql(
            mutable_db_url,
            "SELECT student_id, SUM(outstanding) o FROM v_invoice_balance WHERE status='ISSUED' AND outstanding>0 GROUP BY student_id",
        )
    }
    active = {
        r["id"]
        for r in sql(
            mutable_db_url,
            "SELECT s.id FROM students s JOIN enrollments e ON e.student_id=s.id AND e.academic_year_id=$1 WHERE s.status='ACTIVE'",
            year["id"],
        )
    }
    expected = set()
    for sid in active:
        c = counts.get(sid, {})
        elig = c.get("PRESENT", 0) + c.get("LATE", 0) + c.get("ABSENT", 0)
        if (
            elig
            and Decimal(100) * (c.get("PRESENT", 0) + c.get("LATE", 0)) / elig < 75
            and fees.get(sid, 0) > 0
        ):
            expected.add(str(sid))
    got: set[str] = set()
    cursor = None
    while True:
        params: dict[str, Any] = {"attendance_below": "75", "fee_status": "pending", "limit": 100}
        if cursor:
            params["cursor"] = cursor
        body = api.get(URL, headers=admin, params=params).json()
        got |= {i["id"] for i in body["items"]}
        cursor = body["page"]["next_cursor"]
        if not cursor:
            break
    assert got == expected, (len(got), len(expected))
    assert len(expected) > 0, "oracle should not be vacuous on the seed"
    assert body["totals"]["matched"] == len(expected)


def test_role_rules_for_filters_and_field_projection(api: TestClient, prepared: Any) -> None:
    w = prepared
    t, acc, admin = (
        headers_for(api, w.teacher),
        role_headers(api, "ACCOUNTANT"),
        role_headers(api, "SCHOOL_ADMIN"),
    )
    cls = {"class": f"7{w.section}"}
    assert api.get(URL, headers=t, params={**cls, "fee_status": "pending"}).status_code == 403
    assert api.get(URL, headers=t, params={**cls, "outstanding_min": "1"}).status_code == 403
    assert api.get(URL, headers=acc, params={**cls, "attendance_below": "75"}).status_code == 403
    assert (
        api.get(
            URL, headers=acc, params={**cls, "fee_status": "pending", "attendance_below": "75"}
        ).status_code
        == 403
    )
    assert (
        api.get(
            URL, headers=t, params={**cls, "attendance_below": "75", "fee_status": "pending"}
        ).status_code
        == 403
    )
    assert (
        api.get(
            URL, headers=admin, params={**cls, "attendance_below": "75", "fee_status": "pending"}
        ).status_code
        == 200
    )
    # allowed single-domain queries return only that domain's fields
    teacher_rows = api.get(URL, headers=t, params={**cls, "attendance_below": "75"}).json()["items"]
    assert teacher_rows and all(
        "outstanding" not in r and "attendance_pct" in r for r in teacher_rows
    )
    acc_rows = api.get(URL, headers=acc, params={**cls, "fee_status": "pending"}).json()["items"]
    assert acc_rows and all("attendance_pct" not in r and "outstanding" in r for r in acc_rows)
    other = headers_for(api, w.other_teacher)
    assert (
        api.get(URL, headers=other, params={"attendance_below": "75"}).json()["items"] == []
    )  # no classes
    scoped = api.get(URL, headers=t, params={"attendance_below": "100"}).json()
    assert {i["id"] for i in scoped["items"]} <= set(
        w.student_ids
    )  # teacher never sees other classes


def test_validation_and_pagination(api: TestClient, prepared: Any) -> None:
    w, admin = prepared, role_headers(api, "SCHOOL_ADMIN")
    for params in ({"attendance_below": "abc"}, {"attendance_below": "101"}, {"attendance_min": "-1"},
                   {"outstanding_min": "1e3"}, {"fee_status": "paid"}, {"class": "zzz!"},
                   {"date_from": "2026-12-31", "date_to": "2026-01-01"}, {"limit": 0}):  # fmt: skip
        assert api.get(URL, headers=admin, params=params).status_code == 422, params
    p1 = api.get(URL, headers=admin, params={"class": f"7{w.section}", "limit": 2}).json()
    assert len(p1["items"]) == 2 and p1["page"]["next_cursor"] and p1["totals"]["matched"] == 5
    p2 = api.get(
        URL,
        headers=admin,
        params={"class": f"7{w.section}", "limit": 2, "cursor": p1["page"]["next_cursor"]},
    ).json()
    assert {i["id"] for i in p1["items"]}.isdisjoint({i["id"] for i in p2["items"]})


# ------------------------------------------------------------------ result sets
def test_result_set_is_a_spec_owner_only_and_reauthorised(api: TestClient, prepared: Any) -> None:
    w = prepared
    admin = role_headers(api, "SCHOOL_ADMIN")
    t = headers_for(api, w.teacher)
    created = api.post(
        "/api/v1/result-sets",
        headers=t,
        json={"spec": {"class": f"7{w.section}", "attendance_below": "75"}},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    rsid = body["result_set_id"]
    assert body["row_count"] == 2 and len(body["preview"]) <= 5
    row = sql(
        w.url, "SELECT query_spec, owner_user_id FROM result_sets WHERE id=$1", uuid.UUID(rsid)
    )[0]
    assert "full_name" not in str(row["query_spec"])  # stores the query, never data
    page = api.get(f"/api/v1/result-sets/{rsid}/page", headers=t).json()
    assert {i["id"] for i in page["items"]} == {w.student_ids[0], w.student_ids[1]}
    # not owner -> looks absent, for every role
    for h in (admin, role_headers(api, "SUPER_ADMIN"), headers_for(api, w.other_teacher)):
        assert api.get(f"/api/v1/result-sets/{rsid}/page", headers=h).status_code == 404
    assert api.get(f"/api/v1/result-sets/{uuid.uuid4()}/page", headers=t).status_code == 404
    # live data: a new absence changes the answer (re-executed, not a snapshot)
    mark(
        api,
        admin,
        w,
        working_days(w.url, 1)[0],
        reason="again",
        exceptions=[{"student_id": w.student_ids[3], "status": "ABSENT"}] * 1
        + [{"student_id": w.student_ids[2], "status": "ABSENT"}],
    )
    # re-authorised on use: unassigning the class empties the owner's view
    sa = role_headers(api, "SUPER_ADMIN")
    api.post(f"/api/v1/users/{w.teacher[2]}/classes", headers=sa, json={"class_ids": []})
    assert api.get(f"/api/v1/result-sets/{rsid}/page", headers=t).json()["items"] == []
    # expiry
    sql(
        w.url,
        "UPDATE result_sets SET expires_at = now() - interval '1 minute' WHERE id=$1",
        uuid.UUID(rsid),
    )
    gone = api.get(f"/api/v1/result-sets/{rsid}/page", headers=t)
    assert gone.status_code == 410 and gone.json()["error"]["code"] == "RESULT_SET_EXPIRED"


def test_result_set_creation_rules(api: TestClient, prepared: Any) -> None:
    w = prepared
    t = headers_for(api, w.teacher)
    assert (
        api.post(
            "/api/v1/result-sets", headers=t, json={"spec": {"fee_status": "pending"}}
        ).status_code
        == 403
    )
    assert (
        api.post("/api/v1/result-sets", headers=t, json={"spec": {"nonsense": 1}}).status_code
        == 422
    )
    assert (
        api.post(
            "/api/v1/result-sets", headers=t, json={"spec": {"kind": "sql", "query": "select 1"}}
        ).status_code
        == 422
    )
    r = api.post(
        "/api/v1/result-sets",
        headers=role_headers(api, "SCHOOL_ADMIN"),
        json={"spec": {"attendance_below": "75", "fee_status": "pending"}},
    )
    assert r.status_code == 201
    adv = api.get(
        URL, headers=role_headers(api, "SCHOOL_ADMIN"), params={"attendance_below": "75"}
    ).json()
    assert adv["result_set_id"]  # the advanced search hands back a reusable handle
