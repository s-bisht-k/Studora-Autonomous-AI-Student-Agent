"""Students, classes, parents: authorization at endpoint level (RBAC-03/05/06/09 endpoint halves),
pagination (API-03), allow-lists (API-04), error envelope (API-02)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.api_helpers import (
    SEED_USERS,
    bearer,
    build_world,
    headers_for,
    role_headers,
    sql,
    token_for,
)

SENSITIVE = {"date_of_birth", "address", "internal_notes"}


@pytest.fixture
def world(api: TestClient, mutable_db_url: str) -> Any:
    return build_world(api, mutable_db_url)


def _audit(api: TestClient, action: str) -> list[dict[str, Any]]:
    h = role_headers(api, "SUPER_ADMIN")
    return list(
        api.get("/api/v1/audit-logs", headers=h, params={"action": action, "limit": 100}).json()[
            "items"
        ]
    )


# ------------------------------------------------------------------ list / search / detail
def test_list_students_pagination_is_stable_and_capped(api: TestClient, world: Any) -> None:
    h = role_headers(api, "SCHOOL_ADMIN")
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        params: dict[str, Any] = {"limit": 2, "class": f"7{world.section}"}
        if cursor:
            params["cursor"] = cursor
        body = api.get("/api/v1/students", headers=h, params=params).json()
        seen += [i["admission_number"] for i in body["items"]]
        pages += 1
        cursor = body["page"]["next_cursor"]
        if not cursor:
            break
    assert pages == 3 and seen == sorted(world.admissions) and len(set(seen)) == 5
    assert api.get("/api/v1/students", headers=h, params={"limit": 101}).status_code == 422
    assert api.get("/api/v1/students", headers=h, params={"cursor": "###"}).status_code == 400
    desc = api.get(
        "/api/v1/students",
        headers=h,
        params={"class": f"7{world.section}", "order": "desc", "sort": "full_name"},
    )
    names = [i["full_name"] for i in desc.json()["items"]]
    assert names == sorted(names, reverse=True)


def test_sort_and_filter_allow_lists_reject_unknown_values(api: TestClient) -> None:
    h = role_headers(api, "SCHOOL_ADMIN")
    for params in ({"sort": "password_hash"}, {"order": "sideways"}, {"status": "DELETED"},
                   {"sort": "full_name; DROP TABLE students"}):  # fmt: skip
        assert api.get("/api/v1/students", headers=h, params=params).status_code == 422, params
    assert (
        api.get("/api/v1/students", headers=h, params={"class": "not a class!!"}).status_code == 422
    )
    assert (
        api.get("/api/v1/fees/pending", headers=h, params={"sort": "student_id"}).status_code == 422
    )


def test_search_by_name_fragment_admission_and_class(api: TestClient, world: Any) -> None:
    h = role_headers(api, "SCHOOL_ADMIN")
    by_name = api.get("/api/v1/students", headers=h, params={"q": world.names[0][-9:]}).json()[
        "items"
    ]
    assert any(i["id"] == world.student_ids[0] for i in by_name)
    exact = api.get(
        "/api/v1/students", headers=h, params={"admission_number": world.admissions[1].lower()}
    ).json()
    assert [i["id"] for i in exact["items"]] == [world.student_ids[1]]
    # LIKE wildcards are data, not patterns
    assert api.get("/api/v1/students", headers=h, params={"q": "%"}).json()["items"] == []
    by_adm = api.get(f"/api/v1/students/by-admission/{world.admissions[2]}", headers=h)
    assert by_adm.status_code == 200 and by_adm.json()["id"] == world.student_ids[2]


def test_student_detail_projection_per_role_and_sensitive_audit(
    api: TestClient, world: Any
) -> None:
    sid = world.student_ids[0]
    admin = api.get(f"/api/v1/students/{sid}", headers=role_headers(api, "SCHOOL_ADMIN")).json()
    assert SENSITIVE <= set(admin) and {"attendance_pct", "outstanding"} <= set(admin)
    acc = api.get(f"/api/v1/students/{sid}", headers=role_headers(api, "ACCOUNTANT")).json()
    assert not SENSITIVE & set(acc) and "attendance_pct" not in acc and "outstanding" in acc
    assert "roll_number" not in acc
    teacher = api.get(f"/api/v1/students/{sid}", headers=headers_for(api, world.teacher)).json()
    assert (
        not SENSITIVE & set(teacher)
        and "outstanding" not in teacher
        and "attendance_pct" in teacher
    )
    rows = [r for r in _audit(api, "STUDENT_SENSITIVE_READ") if r["resource_id"] == sid]
    assert rows and rows[0]["metadata"]["fields"] == ["address", "date_of_birth", "internal_notes"]
    assert "1 Test Road" not in str(rows)  # names of fields only, never values


def test_accountant_list_has_no_attendance_or_sensitive_fields(api: TestClient, world: Any) -> None:
    items = api.get("/api/v1/students", headers=role_headers(api, "ACCOUNTANT"),
                    params={"class": f"7{world.section}"}).json()["items"]  # fmt: skip
    assert items and all(
        not (set(i) & (SENSITIVE | {"attendance_pct", "roll_number"})) for i in items
    )


# ------------------------------------------------------------------ IDOR / scope (endpoint level)
def test_teacher_sees_only_assigned_class_and_gets_404_elsewhere(
    api: TestClient, world: Any, mutable_db_url: str
) -> None:
    h = headers_for(api, world.teacher)
    mine = api.get("/api/v1/students", headers=h, params={"limit": 100}).json()["items"]
    assert {i["id"] for i in mine} == set(world.student_ids)
    other = sql(
        mutable_db_url,
        "SELECT s.id, s.admission_number FROM students s JOIN enrollments e ON e.student_id=s.id WHERE e.class_id <> $1 LIMIT 1",
        __import__("uuid").UUID(world.class_id),
    )[0]
    forbidden = api.get(f"/api/v1/students/{other['id']}", headers=h)
    missing = api.get(f"/api/v1/students/{__import__('uuid').uuid4()}", headers=h)
    assert forbidden.status_code == missing.status_code == 404
    a, b = forbidden.json()["error"], missing.json()["error"]
    assert (a["code"], a["message"]) == (b["code"], b["message"])
    assert (
        api.get(f"/api/v1/students/by-admission/{other['admission_number']}", headers=h).status_code
        == 404
    )
    for path in ("attendance",):
        assert api.get(f"/api/v1/students/{other['id']}/{path}", headers=h).status_code == 404
    assert (
        api.get(f"/api/v1/students/{world.student_ids[0]}/attendance", headers=h).status_code == 200
    )


def test_unassigned_teacher_sees_nothing(api: TestClient, world: Any) -> None:
    h = headers_for(api, world.other_teacher)
    assert api.get("/api/v1/students", headers=h).json()["items"] == []
    assert api.get(f"/api/v1/students/{world.student_ids[0]}", headers=h).status_code == 404
    assert api.get("/api/v1/classes", headers=h).json() == []
    assert api.get(f"/api/v1/classes/{world.class_id}", headers=h).status_code == 404


def test_teacher_denied_fees_and_parents_accountant_denied_attendance(
    api: TestClient, world: Any
) -> None:
    t = headers_for(api, world.teacher)
    sid = world.student_ids[0]
    for path in (f"/api/v1/students/{sid}/fees", f"/api/v1/students/{sid}/parents", "/api/v1/fees/pending",
                 "/api/v1/fees/collection-summary", "/api/v1/payments"):  # fmt: skip
        assert api.get(path, headers=t).status_code == 403, path
    acc = role_headers(api, "ACCOUNTANT")
    for path in (f"/api/v1/students/{sid}/attendance", f"/api/v1/classes/{world.class_id}/attendance",
                 "/api/v1/attendance/summary", f"/api/v1/students/{sid}/parents"):  # fmt: skip
        assert api.get(path, headers=acc).status_code == 403, path


def test_classes_list_roles(api: TestClient, world: Any) -> None:
    admin = api.get("/api/v1/classes", headers=role_headers(api, "SCHOOL_ADMIN")).json()
    mine = next(c for c in admin if c["id"] == world.class_id)
    assert (
        mine["strength"] == 5
        and mine["display_name"] == f"7{world.section}"
        and "class_teacher_name" in mine
    )
    acc = next(
        c
        for c in api.get("/api/v1/classes", headers=role_headers(api, "ACCOUNTANT")).json()
        if c["id"] == world.class_id
    )
    assert set(acc) == {"id", "grade", "section", "display_name", "strength"}
    t = api.get("/api/v1/classes", headers=headers_for(api, world.teacher)).json()
    assert [c["id"] for c in t] == [world.class_id]


def test_parents_endpoint_is_admin_only_and_audited(api: TestClient, mutable_db_url: str) -> None:
    row = sql(mutable_db_url, "SELECT student_id FROM student_parents LIMIT 1")[0]
    sid = str(row["student_id"])
    r = api.get(f"/api/v1/students/{sid}/parents", headers=role_headers(api, "SCHOOL_ADMIN"))
    assert r.status_code == 200 and r.json() and "phone" in r.json()[0]
    assert [x for x in _audit(api, "PARENT_SENSITIVE_READ") if x["resource_id"] == sid]


# ------------------------------------------------------------------ create
def test_create_student_validation_and_duplicates(api: TestClient, world: Any) -> None:
    admin = role_headers(api, "SCHOOL_ADMIN")
    body = {"admission_number": "  zz-" + world.admissions[0][-4:].lower(), "full_name": "Test Kid",
            "admission_date": "2025-04-01", "class_id": world.class_id}  # fmt: skip
    first = api.post("/api/v1/students", headers=admin, json=body)
    assert first.status_code == 201 and first.json()["admission_number"].startswith("ZZ-")
    assert first.json()["roll_number"] == 6  # next roll in the class
    assert api.post("/api/v1/students", headers=admin, json=body).status_code == 409
    for bad in ({"admission_number": "x"}, {"admission_number": "bad number!"}, {"full_name": ""},
                {"class_id": "00000000-0000-0000-0000-000000000000"}, {"date_of_birth": "2999-01-01"},
                {"surprise": 1}):  # fmt: skip
        r = api.post(
            "/api/v1/students", headers=admin, json={**body, "admission_number": "QQ-1234", **bad}
        )
        assert r.status_code in (409, 422), (bad, r.status_code)
        assert r.status_code == 422, bad
    for role in ("ACCOUNTANT",):
        assert (
            api.post("/api/v1/students", headers=role_headers(api, role), json=body).status_code
            == 403
        )
    assert (
        api.post("/api/v1/students", headers=headers_for(api, world.teacher), json=body).status_code
        == 403
    )


def test_error_envelope_and_status_codes(api: TestClient, world: Any) -> None:
    h = role_headers(api, "SCHOOL_ADMIN")
    cases = [
        (api.get("/api/v1/students"), 401, "UNAUTHENTICATED"),
        (api.get("/api/v1/users", headers=h), 403, "FORBIDDEN"),
        (
            api.get(f"/api/v1/students/{'0' * 8}-0000-0000-0000-{'0' * 12}", headers=h),
            404,
            "NOT_FOUND",
        ),
        (api.get("/api/v1/students/not-a-uuid", headers=h), 422, "VALIDATION_ERROR"),
        (
            api.post(
                "/api/v1/students",
                headers=h,
                json={
                    "admission_number": "ZZ-9999",
                    "full_name": "A",
                    "admission_date": "2025-01-01",
                    "class_id": world.class_id,
                }
                | {"admission_number": world.admissions[0]},
            ),
            409,
            "ADMISSION_NUMBER_TAKEN",
        ),
    ]
    for response, status, code in cases:
        assert response.status_code == status, (code, response.text)
        err = response.json()["error"]
        assert err["code"] == code and err["request_id"]
    assert token_for(api, SEED_USERS["TEACHER"]) and bearer("x")
