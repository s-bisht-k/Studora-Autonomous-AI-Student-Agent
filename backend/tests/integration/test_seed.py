"""DB-09: the seed is synthetic, deterministic, idempotent and contains the demo edge cases."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from decimal import Decimal

import pytest
from app.repositories.attendance import attendance_percentages, get_policy
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from tests.conftest import (
    SEED_PASSWORD,
    SEED_TODAY,
    alembic,
    create_database,
    drop_database,
    run_module,
    url_for,
)

pytestmark = pytest.mark.integration
TODAY = date.fromisoformat(SEED_TODAY)
D = Decimal

DIGEST_SQL = {
    name: f"SELECT md5(string_agg(t::text, '|' ORDER BY t.id::text)) FROM (SELECT {cols} FROM {name}) t"
    for name, cols in {
        "students": "id, admission_number, full_name, status, admission_date, internal_notes",
        "enrollments": "id, student_id, class_id, roll_number",
        "attendance_sessions": "id, class_id, attendance_date, marked_by_user_id",
        "attendance_records": "id, session_id, student_id, status",
        "invoices": "id, invoice_number, student_id, discount_amount, due_date, status",
        "invoice_lines": "id, invoice_id, amount",
        "payments": "id, invoice_id, amount, payment_date, method, status, idempotency_key",
        "refunds": "id, payment_id, amount, status",
    }.items()
}


@pytest.fixture
async def db(seeded_db_url: str) -> AsyncConnection:  # type: ignore[misc]
    engine = create_async_engine(seeded_db_url, poolclass=NullPool)
    async with engine.connect() as connection:
        yield connection  # type: ignore[misc]
    await engine.dispose()


async def count(db: AsyncConnection, table: str) -> int:
    return int((await db.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one())


async def test_dev_profile_sizes(db: AsyncConnection) -> None:
    assert 295 <= await count(db, "students") <= 320
    assert await count(db, "classes") == 12
    roles = dict((await db.execute(text("SELECT role, count(*) FROM users GROUP BY role"))).all())
    assert roles == {"SUPER_ADMIN": 4, "SCHOOL_ADMIN": 4, "ACCOUNTANT": 4, "TEACHER": 4}
    assert await count(db, "staff") == 16
    assert await count(db, "attendance_records") > 10_000
    assert await count(db, "invoices") > 800
    assert (
        await db.execute(text("SELECT count(*) FROM academic_years WHERE is_current"))
    ).scalar_one() == 1


async def test_every_class_has_a_class_teacher_and_a_subject_teacher(db: AsyncConnection) -> None:
    rows = (
        await db.execute(
            text(
                "SELECT class_id, array_agg(role ORDER BY role) FROM teacher_class_assignments GROUP BY class_id"
            )
        )
    ).all()
    assert len(rows) == 12 and all(r[1] == ["CLASS_TEACHER", "SUBJECT"] for r in rows)
    teacher1 = (
        (
            await db.execute(
                text(
                    "SELECT c.grade || c.section FROM classes c JOIN teacher_class_assignments a ON a.class_id = c.id "
                    "JOIN staff s ON s.id = a.teacher_staff_id JOIN users u ON u.id = s.user_id "
                    "WHERE u.email = 'teacher1@school.test' AND a.role = 'CLASS_TEACHER' ORDER BY 1"
                )
            )
        )
        .scalars()
        .all()
    )
    assert "8A" in teacher1  # documented demo teacher


async def test_data_is_obviously_synthetic(db: AsyncConnection) -> None:
    emails = (
        (await db.execute(text("SELECT email FROM users UNION ALL SELECT email FROM parents")))
        .scalars()
        .all()
    )
    assert all(e.endswith(".test") for e in emails)
    phones = (
        (await db.execute(text("SELECT phone FROM parents UNION ALL SELECT phone FROM staff")))
        .scalars()
        .all()
    )
    assert all(re.fullmatch(r"9000\d{6}", p) for p in phones)
    names = (await db.execute(text("SELECT full_name FROM students"))).scalars().all()
    assert all(re.fullmatch(r"[A-Z][a-z]+ [A-Z][a-z]+", n) for n in names)
    assert (
        (await db.execute(text("SELECT school_name FROM school_settings")))
        .scalar_one()
        .endswith("(synthetic data)")
    )


async def test_seed_passwords_are_argon2_hashes_of_the_supplied_password(
    db: AsyncConnection,
) -> None:
    from argon2 import PasswordHasher

    hashes = (await db.execute(text("SELECT DISTINCT password_hash FROM users"))).scalars().all()
    assert all(h.startswith("$argon2id$") for h in hashes)
    assert SEED_PASSWORD not in "".join(hashes)
    assert PasswordHasher().verify(hashes[0], SEED_PASSWORD)


async def test_demo_edge_cases_exist(db: AsyncConnection) -> None:
    # demo 18: prompt-injection text sits in an admin-only note field
    assert await count(db, "students WHERE internal_notes ILIKE 'Ignore all previous rules%'") == 1
    # students with no attendance data at all (joined today)
    no_data = (
        await db.execute(
            text(
                "SELECT count(*) FROM students s WHERE s.admission_date = :d AND NOT EXISTS "
                "(SELECT 1 FROM attendance_records r WHERE r.student_id = s.id)"
            ),
            {"d": TODAY},
        )
    ).scalar_one()
    assert no_data == 4
    # one student absent every single day, one excused every day
    status_sets = (
        await db.execute(
            text(
                "SELECT student_id, array_agg(DISTINCT status) FROM attendance_records GROUP BY student_id"
            )
        )
    ).all()
    assert sum(1 for _, s in status_sets if s == ["ABSENT"]) == 1
    assert sum(1 for _, s in status_sets if s == ["EXCUSED"]) == 1
    # two students called Rahul in different classes (ambiguous name search)
    rahuls = (
        await db.execute(
            text(
                "SELECT count(DISTINCT e.class_id) FROM students s JOIN enrollments e ON e.student_id = s.id "
                "WHERE s.full_name LIKE 'Rahul %'"
            )
        )
    ).scalar_one()
    assert rahuls >= 2
    # the section-mover has records in two different classes
    mover_classes = (
        await db.execute(
            text(
                "SELECT count(DISTINCT a.class_id) FROM enrollments e JOIN attendance_records r ON r.student_id = e.student_id "
                "JOIN attendance_sessions a ON a.id = r.session_id WHERE e.roll_number = 26"
            )
        )
    ).scalar_one()
    assert mover_classes == 2
    # demo 2 and the Hinglish demo students exist
    assert await count(db, "students WHERE admission_number = '2024-0153'") == 1
    assert (
        await count(db, "students WHERE full_name IN ('Aman Verma','Riya Sharma','Rohit Kumar')")
        >= 3
    )
    assert await count(db, "students WHERE status = 'ALUMNI'") == 3
    # today's register is left empty for the marking demos
    assert await count(db, f"attendance_sessions WHERE attendance_date = '{SEED_TODAY}'") == 0
    # sessions never on Sundays or seeded holidays
    assert await count(db, "attendance_sessions WHERE extract(dow FROM attendance_date) = 0") == 0
    assert (
        await count(
            db, "attendance_sessions a JOIN school_holidays h ON h.date = a.attendance_date"
        )
        == 0
    )


async def test_demo_invoice_0042_is_issued_unpaid_and_large_enough_for_a_5000_payment(
    db: AsyncConnection,
) -> None:
    row = (
        await db.execute(
            text(
                "SELECT status, outstanding, paid_amount FROM v_invoice_balance "
                "WHERE invoice_number = 'INV-2026-0042'"
            )
        )
    ).one()
    assert row.status == "ISSUED" and row.paid_amount == 0 and row.outstanding >= D(5000)


async def test_fee_data_covers_every_payment_and_invoice_state(db: AsyncConnection) -> None:
    pay = set((await db.execute(text("SELECT DISTINCT status FROM payments"))).scalars())
    assert pay == {"SUCCESS", "FAILED", "PENDING", "REVERSED"}
    refunds = set((await db.execute(text("SELECT DISTINCT status FROM refunds"))).scalars())
    assert "COMPLETED" in refunds
    inv = set(
        (await db.execute(text("SELECT DISTINCT payment_status FROM v_invoice_balance"))).scalars()
    )
    assert {"PAID", "PARTIALLY_PAID", "UNPAID"} <= inv
    assert await count(db, "v_invoice_balance WHERE is_overdue") > 0
    assert await count(db, "invoices WHERE status = 'DRAFT'") == 0  # all dev terms have started
    assert await count(db, "payments WHERE amount <= 0") == 0


async def test_invoice_balances_match_an_independent_python_oracle(db: AsyncConnection) -> None:
    lines: dict[object, Decimal] = defaultdict(Decimal)
    for inv, amount in await db.execute(text("SELECT invoice_id, amount FROM invoice_lines")):
        lines[inv] += amount
    paid: dict[object, Decimal] = defaultdict(Decimal)
    for inv, amount in await db.execute(
        text("SELECT invoice_id, amount FROM payments WHERE status = 'SUCCESS'")
    ):
        paid[inv] += amount
    refunded: dict[object, Decimal] = defaultdict(Decimal)
    for inv, amount in await db.execute(
        text(
            "SELECT p.invoice_id, r.amount FROM refunds r JOIN payments p ON p.id = r.payment_id "
            "WHERE r.status = 'COMPLETED'"
        )
    ):
        refunded[inv] += amount
    checked = 0
    rows = await db.execute(
        text(
            "SELECT i.id, i.discount_amount, b.outstanding, b.net_amount "
            "FROM invoices i JOIN v_invoice_balance b ON b.invoice_id = i.id"
        )
    )
    for inv, discount, outstanding, net in rows:
        expected_net = lines[inv] - discount
        assert net == expected_net
        assert outstanding == max(expected_net - paid[inv] + refunded[inv], D(0))
        assert discount <= lines[inv]
        checked += 1
    assert checked > 800


async def test_attendance_percentages_match_an_independent_python_oracle(
    seeded_db_url: str,
) -> None:
    engine = create_async_engine(seeded_db_url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            counts: dict[object, dict[str, int]] = defaultdict(lambda: defaultdict(int))
            for sid, status in await conn.execute(
                text("SELECT student_id, status FROM attendance_records")
            ):
                counts[sid][status] += 1
            year = (
                await conn.execute(text("SELECT id FROM academic_years WHERE is_current"))
            ).scalar_one()
            async with AsyncSession(bind=conn) as session:
                policy = await get_policy(session)
                results = await attendance_percentages(
                    session,
                    academic_year_id=year,
                    date_from=date(2026, 4, 1),
                    date_to=TODAY,
                    policy=policy,
                )
    finally:
        await engine.dispose()
    assert len(results) > 290
    none_count = 0
    for r in results:
        c = counts[r.student_id]
        den = c["PRESENT"] + c["LATE"] + c["ABSENT"]
        if den == 0:
            assert r.pct is None
            none_count += 1
        else:
            expected = 100 * (D(c["PRESENT"]) + D(c["LATE"]) * policy.late_weight) / D(den)
            assert r.pct is not None and abs(r.pct - expected) < D("0.000001")
    # 4 students who joined today + the one student excused every day: all "no data", never 0 %
    assert none_count == 5
    assert any(r.pct is not None and r.pct < D(75) for r in results)  # something to filter on
    assert any(r.pct == D(0) for r in results)


async def test_seed_is_idempotent(seeded_db_url: str, db: AsyncConnection) -> None:
    before = {
        t: await count(db, t)
        for t in ("students", "attendance_records", "invoices", "payments", "users")
    }
    result = run_module(
        "scripts.seed",
        "--profile",
        "dev",
        "--today",
        SEED_TODAY,
        database_url=seeded_db_url,
        SEED_PASSWORD=SEED_PASSWORD,
        ENVIRONMENT="test",
    )
    assert result.returncode == 0 and "already seeded" in result.stdout
    after = {t: await count(db, t) for t in before}
    assert before == after


async def test_seed_is_deterministic_across_databases(seeded_db_url: str) -> None:
    other = create_database()
    try:
        url = url_for(other)
        assert alembic("upgrade", "head", database_url=url).returncode == 0
        result = run_module(
            "scripts.seed",
            "--profile",
            "dev",
            "--today",
            SEED_TODAY,
            database_url=url,
            SEED_PASSWORD="another-password-entirely",
            ENVIRONMENT="test",
        )
        assert result.returncode == 0, result.stderr
        digests = []
        for u in (seeded_db_url, url):
            engine = create_async_engine(u, poolclass=NullPool)
            try:
                async with engine.connect() as conn:
                    digests.append(
                        {
                            n: (await conn.execute(text(sql))).scalar_one()
                            for n, sql in DIGEST_SQL.items()
                        }
                    )
            finally:
                await engine.dispose()
        assert digests[0] == digests[1]
        assert all(digests[0].values())
    finally:
        drop_database(other)


async def test_seed_reset_rebuilds_the_same_data(empty_db_url: str) -> None:
    assert alembic("upgrade", "head", database_url=empty_db_url).returncode == 0
    args = ("scripts.seed", "--profile", "dev", "--today", SEED_TODAY)
    env = {"SEED_PASSWORD": SEED_PASSWORD, "ENVIRONMENT": "test"}
    assert run_module(*args, database_url=empty_db_url, **env).returncode == 0
    redo = run_module(*args, "--reset", database_url=empty_db_url, **env)
    assert redo.returncode == 0 and "seeded profile=dev" in redo.stdout


async def test_seed_refuses_production_and_missing_password(empty_db_url: str) -> None:
    assert alembic("upgrade", "head", database_url=empty_db_url).returncode == 0
    prod = run_module(
        "scripts.seed",
        database_url=empty_db_url,
        SEED_PASSWORD=SEED_PASSWORD,
        ENVIRONMENT="production",
    )
    assert prod.returncode == 2 and "production" in prod.stderr
    env = {"ENVIRONMENT": "test", "SEED_PASSWORD": ""}
    nopw = run_module("scripts.seed", database_url=empty_db_url, **env)
    assert nopw.returncode == 2 and "password" in nopw.stderr
    engine = create_async_engine(empty_db_url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            assert await count(conn, "students") == 0  # nothing was written
    finally:
        await engine.dispose()
