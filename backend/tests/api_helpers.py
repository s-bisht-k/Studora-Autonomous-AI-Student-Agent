"""Small helpers for API-level tests."""

from __future__ import annotations

import itertools
import secrets
import uuid
from typing import Any

from fastapi.testclient import TestClient

from tests.conftest import SEED_PASSWORD

CSRF = {"X-CSRF-Protection": "1"}
SEED_USERS = {
    "SUPER_ADMIN": "super1@school.test",
    "SCHOOL_ADMIN": "admin1@school.test",
    "ACCOUNTANT": "accountant1@school.test",
    "TEACHER": "teacher1@school.test",
}
GOOD_PASSWORD = "a-long-test-password-123"  # gitleaks:allow


def login(client: TestClient, email: str, password: str = SEED_PASSWORD, **extra: Any) -> Any:
    return client.post("/api/v1/auth/login", json={"email": email, "password": password, **extra})


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def token_for(client: TestClient, email: str, password: str = SEED_PASSWORD) -> str:
    response = login(client, email, password)
    assert response.status_code == 200, response.text
    return str(response.json()["access_token"])


def role_headers(client: TestClient, role: str) -> dict[str, str]:
    return bearer(token_for(client, SEED_USERS[role]))


def create_user(
    client: TestClient, admin_headers: dict[str, str], role: str = "TEACHER"
) -> tuple[str, str, str]:
    """Create a throwaway user through the real admin API. Returns (email, password, id)."""
    email = f"t{uuid.uuid4().hex[:10]}@school.test"
    response = client.post(
        "/api/v1/users",
        headers=admin_headers,
        json={"email": email, "password": GOOD_PASSWORD, "role": role, "full_name": "Test Person"},
    )
    assert response.status_code == 201, response.text
    return email, GOOD_PASSWORD, str(response.json()["id"])


# ----------------------------------------------------------------------------- Phase 4 helpers
import asyncio  # noqa: E402
from concurrent.futures import ThreadPoolExecutor  # noqa: E402
from dataclasses import dataclass, field  # noqa: E402
from datetime import date, timedelta  # noqa: E402

import asyncpg  # noqa: E402
from app.core.timeutil import school_today  # noqa: E402


def sql(url: str, query: str, *args: Any) -> list[Any]:
    """Run one statement directly against the test database (setup/oracle only)."""

    async def go() -> list[Any]:
        conn = await asyncpg.connect(url.replace("+asyncpg", ""))
        try:
            return list(await conn.fetch(query, *args))
        finally:
            await conn.close()

    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, go()).result()


def real_today() -> date:
    return school_today("Asia/Kolkata")


def working_days(url: str, n: int, *, start: date | None = None) -> list[date]:
    """The n most recent school days (no Sunday, no holiday) on or before ``start`` (default today)."""
    holidays = {r["date"] for r in sql(url, "SELECT date FROM school_holidays")}
    day = start or real_today()
    out: list[date] = []
    while len(out) < n:
        if day.weekday() != 6 and day not in holidays:
            out.append(day)
        day -= timedelta(days=1)
    return out


@dataclass
class World:
    """A self-contained class with students, a teacher and an accountant, created per test."""

    url: str
    class_id: str
    section: str
    student_ids: list[str] = field(default_factory=list)
    admissions: list[str] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    teacher: tuple[str, str, str] = ("", "", "")  # email, password, id
    other_teacher: tuple[str, str, str] = ("", "", "")
    year_id: str = ""


_SECTION_COUNTER = itertools.count(secrets.randbelow(1000))
_B36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _next_section() -> str:
    """A class section unique within the test run: "T" + 3 base-36 digits (46,656 values).

    Random hex collided (birthday problem) across the ~60 worlds sharing one database.
    """
    n = next(_SECTION_COUNTER)
    return "T" + "".join(_B36[(n // 36**i) % 36] for i in (2, 1, 0))


def build_world(api: TestClient, url: str, students: int = 5) -> World:
    admin = role_headers(api, "SUPER_ADMIN")
    year_id = str(sql(url, "SELECT id FROM academic_years WHERE is_current")[0]["id"])
    section = _next_section()
    class_id = str(
        sql(
            url,
            "INSERT INTO classes (grade, section, academic_year_id) VALUES ('7', $1, $2) RETURNING id",
            section,
            uuid.UUID(year_id),
        )[0]["id"]
    )
    w = World(url=url, class_id=class_id, section=section, year_id=year_id)
    for i in range(students):
        adm = f"W{uuid.uuid4().hex[:8].upper()}"
        name = f"Wtest Student {i + 1} {adm[-4:]}"
        r = api.post(
            "/api/v1/students",
            headers=admin,
            json={"admission_number": adm, "full_name": name, "admission_date": "2024-04-01",
                  "class_id": class_id, "date_of_birth": "2014-05-05", "address": "1 Test Road",
                  "internal_notes": "synthetic"},
        )  # fmt: skip
        assert r.status_code == 201, r.text
        w.student_ids.append(r.json()["id"])
        w.admissions.append(adm)
        w.names.append(name)
    w.teacher = create_user(api, admin, "TEACHER")
    w.other_teacher = create_user(api, admin, "TEACHER")
    r = api.post(
        f"/api/v1/users/{w.teacher[2]}/classes", headers=admin, json={"class_ids": [class_id]}
    )
    assert r.status_code == 200, r.text
    return w


def headers_for(api: TestClient, creds: tuple[str, str, str]) -> dict[str, str]:
    return bearer(token_for(api, creds[0], creds[1]))


def mark(api: TestClient, headers: dict[str, str], w: World, day: date, **extra: Any) -> Any:
    return api.post(
        "/api/v1/attendance/sessions",
        headers=headers,
        json={"class_id": w.class_id, "attendance_date": day.isoformat(), **extra},
    )


def fee_type_id(url: str) -> str:
    return str(sql(url, "SELECT id FROM fee_types ORDER BY name LIMIT 1")[0]["id"])


def make_invoice(
    api: TestClient, url: str, student_id: str, amount: str = "10000.00", *,
    due: date | None = None, discount: str = "0.00", status: str = "ISSUED",
) -> dict[str, Any]:  # fmt: skip
    r = api.post(
        "/api/v1/invoices",
        headers=role_headers(api, "ACCOUNTANT"),
        json={"student_id": student_id, "fee_period": "TEST-" + uuid.uuid4().hex[:4],
              "due_date": (due or real_today() + timedelta(days=30)).isoformat(),
              "discount_amount": discount, "status": status,
              "lines": [{"fee_type_id": fee_type_id(url), "description": "Tuition", "amount": amount}]},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    return dict(r.json())


def pay(api: TestClient, headers: dict[str, str], invoice_id: str, amount: str, key: str | None = None,
        method: str = "CASH", **extra: Any) -> Any:  # fmt: skip
    return api.post(
        "/api/v1/payments",
        headers={**headers, "Idempotency-Key": key or "k-" + uuid.uuid4().hex},
        json={"invoice_id": invoice_id, "amount": amount, "method": method, **extra},
    )
