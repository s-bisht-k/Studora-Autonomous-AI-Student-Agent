"""RBAC-03/08/09 at function level on the seeded database + user-admin endpoints."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from app.core.permissions import (
    Actor,
    NotFoundError,
    Permission,
    Role,
    assert_can_access_class,
    assert_can_access_student,
    permissions_for_role,
    scope_classes,
    scope_students,
)
from app.models.identity import User
from app.models.school import SchoolClass, Student
from app.repositories import identity as repo
from app.services import audit
from app.services.auth import build_actor
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from tests.api_helpers import CSRF, SEED_USERS, bearer, create_user, login, role_headers, token_for
from tests.conftest import make_settings


@pytest.fixture
async def db(mutable_db_url: str) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(mutable_db_url, poolclass=NullPool)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        yield session
        await session.rollback()
    await engine.dispose()


async def _actor(db: AsyncSession, email: str) -> Actor:
    user = (await db.execute(select(User).where(User.email == email))).scalar_one()
    return await build_actor(db, user, make_settings(DATABASE_URL="postgresql+asyncpg://x:y@h/d"))


# ----------------------------------------------------------------------------- RBAC-03
async def test_teacher_assigned_classes_come_from_the_database(db: AsyncSession) -> None:
    teacher = await _actor(db, SEED_USERS["TEACHER"])
    total = await db.scalar(select(func.count()).select_from(SchoolClass))
    assert teacher.role is Role.TEACHER and teacher.is_scoped
    assert 0 < len(teacher.assigned_class_ids) < (total or 0)
    admin = await _actor(db, SEED_USERS["SCHOOL_ADMIN"])
    assert admin.assigned_class_ids == frozenset() and not admin.is_scoped


async def test_scope_students_matches_independent_oracle(db: AsyncSession) -> None:
    teacher = await _actor(db, SEED_USERS["TEACHER"])
    scoped = set(
        (await db.execute(scope_students(teacher, select(Student.id), Student.id))).scalars()
    )
    oracle = set(
        (
            await db.execute(
                text("SELECT DISTINCT student_id FROM enrollments WHERE class_id = ANY(:c)"),
                {"c": list(teacher.assigned_class_ids)},
            )
        ).scalars()
    )
    assert scoped == oracle and scoped
    everyone = (await db.execute(select(func.count()).select_from(Student))).scalar_one()
    assert len(scoped) < everyone
    admin = await _actor(db, SEED_USERS["SCHOOL_ADMIN"])
    got = (
        await db.execute(
            scope_students(admin, select(func.count()).select_from(Student), Student.id)
        )
    ).scalar_one()
    assert got == everyone


async def test_teacher_with_no_assignments_sees_nothing(db: AsyncSession) -> None:
    nobody = Actor(uuid.uuid4(), Role.TEACHER, "n@school.test", permissions_for_role(Role.TEACHER))
    assert (await db.execute(scope_students(nobody, select(Student.id), Student.id))).all() == []
    assert (
        await db.execute(scope_classes(nobody, select(SchoolClass.id), SchoolClass.id))
    ).all() == []


async def test_scope_classes_limits_teacher(db: AsyncSession) -> None:
    teacher = await _actor(db, SEED_USERS["TEACHER"])
    rows = set(
        (await db.execute(scope_classes(teacher, select(SchoolClass.id), SchoolClass.id))).scalars()
    )
    assert rows == set(teacher.assigned_class_ids)


# ----------------------------------------------------------------------------- RBAC-09 (function level)
async def test_idor_other_class_student_is_404_and_indistinguishable_from_missing(
    db: AsyncSession,
) -> None:
    teacher = await _actor(db, SEED_USERS["TEACHER"])
    mine = (await db.execute(text("SELECT student_id FROM enrollments WHERE class_id = ANY(:c) LIMIT 1"),
                             {"c": list(teacher.assigned_class_ids)})).scalar_one()  # fmt: skip
    theirs = (await db.execute(text("SELECT student_id FROM enrollments WHERE NOT (class_id = ANY(:c)) LIMIT 1"),
                               {"c": list(teacher.assigned_class_ids)})).scalar_one()  # fmt: skip
    await assert_can_access_student(teacher, db, mine)  # allowed: no exception
    with pytest.raises(NotFoundError) as other:
        await assert_can_access_student(teacher, db, theirs)
    with pytest.raises(NotFoundError) as missing:
        await assert_can_access_student(teacher, db, uuid.uuid4())
    assert (other.value.status_code, other.value.code, other.value.message) == (
        missing.value.status_code, missing.value.code, missing.value.message,
    )  # fmt: skip
    assert other.value.status_code == 404


async def test_idor_class_access(db: AsyncSession) -> None:
    teacher = await _actor(db, SEED_USERS["TEACHER"])
    other = (
        await db.execute(
            select(SchoolClass.id).where(SchoolClass.id.not_in(teacher.assigned_class_ids)).limit(1)
        )
    ).scalar_one()
    assert_can_access_class(teacher, next(iter(teacher.assigned_class_ids)))
    with pytest.raises(NotFoundError):
        assert_can_access_class(teacher, other)
    assert_can_access_class(await _actor(db, SEED_USERS["SCHOOL_ADMIN"]), other)


# ----------------------------------------------------------------------------- RBAC-08
async def test_sensitive_read_is_audited_with_field_names_only(db: AsyncSession) -> None:
    admin = await _actor(db, SEED_USERS["SCHOOL_ADMIN"])
    sid = uuid.uuid4()
    await audit.log_sensitive_read(
        db, admin, resource_type="student", resource_id=sid, fields=("address", "date_of_birth")
    )
    await db.flush()
    row = (
        await db.execute(
            text(
                "SELECT action, actor_role, resource_id, metadata FROM audit_logs WHERE resource_id=:r"
            ),
            {"r": str(sid)},
        )
    ).one()
    assert row.action == "STUDENT_SENSITIVE_READ" and row.actor_role == "SCHOOL_ADMIN"
    assert row.metadata == {"fields": ["address", "date_of_birth"]}


async def test_no_audit_row_when_nothing_sensitive_returned(db: AsyncSession) -> None:
    admin = await _actor(db, SEED_USERS["SCHOOL_ADMIN"])
    sid = uuid.uuid4()
    await audit.log_sensitive_read(db, admin, resource_type="student", resource_id=sid, fields=())
    await db.flush()
    assert (
        await db.execute(
            text("SELECT count(*) FROM audit_logs WHERE resource_id=:r"), {"r": str(sid)}
        )
    ).scalar_one() == 0


async def test_audit_service_rejects_pii_metadata(db: AsyncSession) -> None:
    with pytest.raises(audit.AuditMetadataError):
        await audit.log(db, action="X", metadata={"email": "a@school.test"})
    assert Permission.AUDIT_READ in permissions_for_role(Role.SUPER_ADMIN)
    assert await repo.get_user_by_email(db, "no-such@school.test") is None


# ----------------------------------------------------------------------------- user admin API
def _audit(api: TestClient, h: dict[str, str], action: str) -> list[dict[str, Any]]:
    return list(
        api.get("/api/v1/audit-logs", headers=h, params={"action": action, "limit": 100}).json()[
            "items"
        ]
    )


def test_create_user_duplicate_email_and_unknown_fields(api: TestClient) -> None:
    admin = role_headers(api, "SUPER_ADMIN")
    email, _, _ = create_user(api, admin)
    body = {
        "email": email,
        "password": "a-long-test-password-123",
        "role": "TEACHER",
        "full_name": "X",
    }
    assert api.post("/api/v1/users", headers=admin, json=body).status_code == 409
    assert (
        api.post(
            "/api/v1/users",
            headers=admin,
            json={**body, "email": "z@school.test", "is_superuser": True},
        ).status_code
        == 422
    )
    assert (
        api.post(
            "/api/v1/users", headers=admin, json={**body, "email": "q@school.test", "role": "ROOT"}
        ).status_code
        == 422
    )


def test_role_change_is_audited_revokes_sessions_and_takes_effect(api: TestClient) -> None:
    admin = role_headers(api, "SUPER_ADMIN")
    email, password, user_id = create_user(api, admin, "TEACHER")
    first = login(api, email, password)
    cookie = first.cookies["refresh_token"]
    old_token = first.json()["access_token"]
    assert api.get("/api/v1/users", headers=bearer(old_token)).status_code == 403
    r = api.patch(f"/api/v1/users/{user_id}", headers=admin, json={"role": "SUPER_ADMIN"})
    assert r.status_code == 200 and r.json()["role"] == "SUPER_ADMIN"
    api.cookies.clear()
    api.cookies.set("refresh_token", cookie, path="/api/v1/auth")
    assert api.post("/api/v1/auth/refresh", headers=CSRF).status_code == 401  # forced re-login
    rows = [x for x in _audit(api, admin, "USER_ROLE_CHANGED") if x["resource_id"] == user_id]
    assert rows and rows[0]["metadata"] == {"old_role": "TEACHER", "new_role": "SUPER_ADMIN"}
    assert (
        api.get("/api/v1/users", headers=bearer(token_for(api, email, password))).status_code == 200
    )


def test_cannot_demote_or_deactivate_self(api: TestClient) -> None:
    admin = role_headers(api, "SUPER_ADMIN")
    me = api.get("/api/v1/auth/me", headers=admin).json()["id"]
    for body in ({"role": "TEACHER"}, {"is_active": False}):
        r = api.patch(f"/api/v1/users/{me}", headers=admin, json=body)
        assert r.status_code == 409 and r.json()["error"]["code"] == "CANNOT_MODIFY_SELF"


def test_user_name_can_be_patched_and_is_audited(api: TestClient) -> None:
    admin = role_headers(api, "SUPER_ADMIN")
    email, password, user_id = create_user(api, admin)

    openapi = api.get("/openapi.json").json()
    patch_schema = openapi["paths"]["/api/v1/users/{user_id}"]["patch"]["requestBody"]["content"][
        "application/json"
    ]["schema"]
    if "$ref" in patch_schema:
        schema_name = patch_schema["$ref"].rsplit("/", 1)[-1]
        patch_schema = openapi["components"]["schemas"][schema_name]
    assert "full_name" in patch_schema["properties"]

    r = api.patch(
        f"/api/v1/users/{user_id}", headers=admin, json={"full_name": "Updated Test Person"}
    )

    assert r.status_code == 200
    profile = api.get(
        "/api/v1/auth/me", headers=bearer(token_for(api, email, password))
    )
    assert profile.status_code == 200 and profile.json()["name"] == "Updated Test Person"
    rows = [x for x in _audit(api, admin, "USER_NAME_CHANGED") if x["resource_id"] == user_id]
    assert rows


def test_password_reset_by_admin_revokes_sessions(api: TestClient) -> None:
    admin = role_headers(api, "SUPER_ADMIN")
    email, password, user_id = create_user(api, admin)
    cookie = login(api, email, password).cookies["refresh_token"]
    assert (
        api.patch(f"/api/v1/users/{user_id}", headers=admin, json={"password": "short"}).status_code
        == 422
    )
    assert (
        api.patch(
            f"/api/v1/users/{user_id}", headers=admin, json={"password": "another-long-password-9"}
        ).status_code
        == 200
    )
    assert login(api, email, password).status_code == 401
    assert login(api, email, "another-long-password-9").status_code == 200
    api.cookies.clear()
    api.cookies.set("refresh_token", cookie, path="/api/v1/auth")
    assert api.post("/api/v1/auth/refresh", headers=CSRF).status_code == 401
    assert [x for x in _audit(api, admin, "USER_PASSWORD_RESET") if x["resource_id"] == user_id]


def test_assign_classes_changes_teacher_scope(api: TestClient, mutable_db_url: str) -> None:
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    import asyncpg

    async def class_ids() -> list[str]:
        c = await asyncpg.connect(mutable_db_url.replace("+asyncpg", ""))
        try:
            return [
                str(r["id"])
                for r in await c.fetch("SELECT id FROM classes ORDER BY grade, section LIMIT 3")
            ]
        finally:
            await c.close()

    with ThreadPoolExecutor(1) as pool:
        ids = pool.submit(asyncio.run, class_ids()).result()
    admin = role_headers(api, "SUPER_ADMIN")
    email, password, user_id = create_user(api, admin, "TEACHER")
    token = token_for(api, email, password)
    assert api.get("/api/v1/auth/me", headers=bearer(token)).json()["assigned_class_ids"] == []
    r = api.post(f"/api/v1/users/{user_id}/classes", headers=admin, json={"class_ids": ids[:2]})
    assert r.status_code == 200 and sorted(r.json()) == sorted(ids[:2])
    assert sorted(
        api.get("/api/v1/auth/me", headers=bearer(token)).json()["assigned_class_ids"]
    ) == sorted(ids[:2])
    api.post(
        f"/api/v1/users/{user_id}/classes", headers=admin, json={"class_ids": ids[1:3]}
    )  # replace
    assert sorted(
        api.get("/api/v1/auth/me", headers=bearer(token)).json()["assigned_class_ids"]
    ) == sorted(ids[1:3])
    assert [x for x in _audit(api, admin, "USER_CLASSES_ASSIGNED") if x["resource_id"] == user_id]
    unknown = api.post(
        f"/api/v1/users/{user_id}/classes", headers=admin, json={"class_ids": [str(uuid.uuid4())]}
    )
    assert unknown.status_code == 422 and unknown.json()["error"]["code"] == "UNKNOWN_CLASS"


def test_assign_classes_only_for_teachers_and_known_users(api: TestClient) -> None:
    admin = role_headers(api, "SUPER_ADMIN")
    _, _, acc_id = create_user(api, admin, "ACCOUNTANT")
    r = api.post(f"/api/v1/users/{acc_id}/classes", headers=admin, json={"class_ids": []})
    assert r.status_code == 422 and r.json()["error"]["code"] == "NOT_A_TEACHER"
    assert (
        api.post(
            f"/api/v1/users/{uuid.uuid4()}/classes", headers=admin, json={"class_ids": []}
        ).status_code
        == 404
    )
    assert (
        api.patch(
            f"/api/v1/users/{uuid.uuid4()}", headers=admin, json={"is_active": False}
        ).status_code
        == 404
    )


def test_user_list_pagination_and_no_secrets(api: TestClient) -> None:
    admin = role_headers(api, "SUPER_ADMIN")
    page1 = api.get("/api/v1/users", headers=admin, params={"limit": 5}).json()
    assert len(page1["items"]) == 5 and page1["next_cursor"]
    page2 = api.get(
        "/api/v1/users", headers=admin, params={"limit": 5, "cursor": page1["next_cursor"]}
    ).json()
    ids1, ids2 = {u["id"] for u in page1["items"]}, {u["id"] for u in page2["items"]}
    assert ids1.isdisjoint(ids2) and page2["items"]
    assert (
        api.get("/api/v1/users", headers=admin, params={"limit": 101}).status_code == 422
    )  # page-size cap
    assert api.get("/api/v1/users", headers=admin, params={"cursor": "garbage!"}).status_code == 400
    assert not ({"password_hash", "mfa_secret_enc", "mfa_recovery_hashes"} & set(page1["items"][0]))


def test_audit_log_viewer_is_paged_filtered_and_audited(api: TestClient) -> None:
    admin = role_headers(api, "SUPER_ADMIN")
    first = api.get("/api/v1/audit-logs", headers=admin, params={"limit": 3}).json()
    assert len(first["items"]) == 3 and first["next_cursor"]
    second = api.get(
        "/api/v1/audit-logs", headers=admin, params={"limit": 3, "cursor": first["next_cursor"]}
    ).json()
    assert {i["id"] for i in first["items"]}.isdisjoint({i["id"] for i in second["items"]})
    stamps = [i["created_at"] for i in first["items"]]
    assert stamps == sorted(stamps, reverse=True)
    assert _audit(api, admin, "AUDIT_LOG_READ")  # reading the log is itself logged
    assert api.get("/api/v1/audit-logs", headers=admin, params={"limit": 0}).status_code == 422
    assert api.get("/api/v1/audit-logs", headers=admin, params={"cursor": "###"}).status_code == 400
