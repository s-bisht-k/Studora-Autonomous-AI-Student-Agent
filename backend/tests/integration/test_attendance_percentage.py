"""Attendance percentage edge cases (docs E3). Repository query vs hand-computed numbers."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from app.repositories.attendance import (
    AttendancePolicy,
    StudentAttendance,
    attendance_percentages,
    get_policy,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from tests import db_helpers as h

pytestmark = pytest.mark.integration
D = Decimal
START = date(2026, 12, 1)
DEFAULT = AttendancePolicy()


class World:
    """One class, one year, a teacher, and helpers to mark days."""

    def __init__(self, conn: AsyncConnection, session: AsyncSession) -> None:
        self.conn, self.session = conn, session
        self.year = uuid.UUID(int=0)
        self.klass = uuid.UUID(int=0)
        self.user = uuid.UUID(int=0)

    async def setup(self) -> World:
        self.year = await h.make_year(self.conn)
        self.klass = await h.make_class(self.conn, self.year)
        self.user = await h.make_user(self.conn)
        return self

    async def student(self, klass: uuid.UUID | None = None) -> uuid.UUID:
        sid = await h.make_student(self.conn)
        await h.enroll(self.conn, sid, klass or self.klass, self.year)
        return sid

    async def mark(
        self,
        student: uuid.UUID,
        statuses: list[str],
        *,
        klass: uuid.UUID | None = None,
        start: date = START,
    ) -> None:
        """One session per status on consecutive days, one record for the student."""
        for offset, status in enumerate(statuses):
            day = start + timedelta(days=offset)
            existing = await self.conn.execute(
                text("SELECT id FROM attendance_sessions WHERE class_id=:c AND attendance_date=:d"),
                {"c": klass or self.klass, "d": day},
            )
            row = existing.first()
            sid = (
                row[0]
                if row
                else await h.make_session(self.conn, klass or self.klass, day, self.user)
            )
            await h.make_record(self.conn, sid, student, status)

    async def pct(
        self,
        student: uuid.UUID,
        policy: AttendancePolicy = DEFAULT,
        *,
        date_from: date = START,
        date_to: date = START + timedelta(days=60),
        class_id: uuid.UUID | None = None,
    ) -> StudentAttendance:
        rows = await attendance_percentages(
            self.session,
            academic_year_id=self.year,
            date_from=date_from,
            date_to=date_to,
            policy=policy,
            class_id=class_id,
        )
        return next(r for r in rows if r.student_id == student)


@pytest.fixture
async def world(conn: AsyncConnection, session: AsyncSession) -> World:
    return await World(conn, session).setup()


async def test_all_absent_is_zero_percent_not_no_data(world: World) -> None:
    s = await world.student()
    await world.mark(s, ["ABSENT"] * 5)
    r = await world.pct(s)
    assert r.pct == D(0) and r.eligible_days == 5 and r.absent == 5


async def test_all_present_is_one_hundred(world: World) -> None:
    s = await world.student()
    await world.mark(s, ["PRESENT"] * 4)
    assert (await world.pct(s)).pct == D(100)


async def test_excused_is_excluded_from_numerator_and_denominator_by_default(world: World) -> None:
    s = await world.student()
    await world.mark(s, ["PRESENT"] * 8 + ["EXCUSED"] * 2)
    r = await world.pct(s)
    assert r.pct == D(100) and r.eligible_days == 8 and r.excused == 2


async def test_excused_counts_in_denominator_when_policy_says_so(world: World) -> None:
    s = await world.student()
    await world.mark(s, ["PRESENT"] * 8 + ["EXCUSED"] * 2)
    r = await world.pct(s, AttendancePolicy(excused_counts_in_denominator=True))
    assert r.pct == D(80) and r.eligible_days == 10


@pytest.mark.parametrize(("late_weight", "expected"), [("1.0", "80"), ("0.5", "70"), ("0", "60")])
async def test_late_weight(world: World, late_weight: str, expected: str) -> None:
    s = await world.student()
    await world.mark(s, ["PRESENT"] * 6 + ["LATE"] * 2 + ["ABSENT"] * 2)
    r = await world.pct(s, AttendancePolicy(late_weight=D(late_weight)))
    assert r.pct == D(expected)
    assert r.eligible_days == 10  # a late day is still an eligible day


async def test_zero_eligible_days_is_no_data_not_zero(world: World) -> None:
    never_marked = await world.student()
    assert (await world.pct(never_marked)).pct is None
    assert (await world.pct(never_marked)).eligible_days == 0


async def test_only_excused_days_is_no_data_by_default_but_zero_if_excused_counts(
    world: World,
) -> None:
    s = await world.student()
    await world.mark(s, ["EXCUSED"] * 3)
    assert (await world.pct(s)).pct is None
    assert (await world.pct(s, AttendancePolicy(excused_counts_in_denominator=True))).pct == D(0)


async def test_percentage_is_unrounded_so_threshold_uses_the_exact_value(world: World) -> None:
    s = await world.student()
    await world.mark(s, ["PRESENT"] * 2 + ["ABSENT"])
    pct = (await world.pct(s)).pct
    assert pct is not None
    assert D("66.66") < pct < D("66.67")
    assert round(pct, 2) == D("66.67")  # display rounds, comparison does not


async def test_exactly_at_threshold_is_not_below_it(world: World) -> None:
    s = await world.student()
    await world.mark(s, ["PRESENT"] * 3 + ["ABSENT"])
    pct = (await world.pct(s)).pct
    assert pct == D(75) and not pct < D(75)


async def test_date_range_is_respected(world: World) -> None:
    s = await world.student()
    await world.mark(s, ["ABSENT"] * 5 + ["PRESENT"] * 5)
    first_half = await world.pct(s, date_to=START + timedelta(days=4))
    second_half = await world.pct(s, date_from=START + timedelta(days=5))
    assert (first_half.pct, second_half.pct) == (D(0), D(100))
    assert (
        await world.pct(
            s, date_from=START + timedelta(days=100), date_to=START + timedelta(days=110)
        )
    ).pct is None


async def test_student_who_changed_section_mid_year_is_judged_on_both_classes(world: World) -> None:
    class_b = await h.make_class(world.conn, world.year, grade="8", section="Z")
    mover = await world.student(klass=class_b)  # enrolled in B now
    classmate_a = await world.student()  # stays in A (the old class)
    # days 0-4: mover was in A, absent twice; days 5-9: mover in B, present
    await world.mark(
        mover, ["PRESENT", "ABSENT", "PRESENT", "ABSENT", "PRESENT"], klass=world.klass
    )
    await world.mark(mover, ["PRESENT"] * 5, klass=class_b, start=START + timedelta(days=5))
    # A kept meeting on days 5-9 without the mover; those sessions must not count against him
    await world.mark(classmate_a, ["ABSENT"] * 10)
    r = await world.pct(mover)
    assert r.eligible_days == 10 and r.absent == 2 and r.pct == D(80)
    assert (await world.pct(mover, class_id=class_b)).pct == D(80)  # filter is by current enrolment
    rows = await attendance_percentages(
        world.session,
        academic_year_id=world.year,
        date_from=START,
        date_to=START + timedelta(days=60),
        policy=DEFAULT,
        class_id=world.klass,
    )
    assert mover not in {x.student_id for x in rows}


async def test_late_joiner_is_not_penalised_for_earlier_days(world: World) -> None:
    veteran, newcomer = await world.student(), await world.student()
    await world.mark(veteran, ["PRESENT"] * 10)
    await world.mark(newcomer, ["PRESENT"] * 3, start=START + timedelta(days=7))
    assert (await world.pct(newcomer)).pct == D(100)
    assert (await world.pct(newcomer)).eligible_days == 3


async def test_class_filter_and_other_year_isolation(world: World) -> None:
    other_class = await h.make_class(world.conn, world.year, grade="9", section="Y")
    a, b = await world.student(), await world.student(klass=other_class)
    await world.mark(a, ["PRESENT"] * 2)
    await world.mark(b, ["ABSENT"] * 2, klass=other_class)
    only_a = await attendance_percentages(
        world.session,
        academic_year_id=world.year,
        date_from=START,
        date_to=START + timedelta(days=30),
        policy=DEFAULT,
        class_id=world.klass,
    )
    assert [r.student_id for r in only_a] == [a]
    new_year = await h.make_year(world.conn, current=False)
    assert (
        await attendance_percentages(
            world.session,
            academic_year_id=new_year,
            date_from=START,
            date_to=START + timedelta(days=30),
            policy=DEFAULT,
        )
        == []
    )


async def test_policy_is_read_from_school_settings(world: World) -> None:
    assert await get_policy(world.session) == AttendancePolicy(D("1.000"), False)
    await world.conn.execute(
        text("UPDATE school_settings SET late_weight = 0.5, excused_counts_in_denominator = true")
    )
    assert await get_policy(world.session) == AttendancePolicy(D("0.500"), True)
