"""API-06/07/08 for money, plus invoices, pending lists and collection summaries (E4)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from app.core.permissions import Actor
from app.models.identity import User
from app.schemas.api import PaymentCreate
from app.services import audit as audit_module
from app.services import fees as fee_service
from app.services.auth import build_actor
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from tests.api_helpers import (
    CSRF,
    build_world,
    headers_for,
    make_invoice,
    pay,
    real_today,
    role_headers,
    sql,
)
from tests.conftest import make_settings


@pytest.fixture
def world(api: TestClient, mutable_db_url: str) -> Any:
    return build_world(api, mutable_db_url)


def _fees(api: TestClient, sid: str) -> dict[str, Any]:
    return dict(
        api.get(f"/api/v1/students/{sid}/fees", headers=role_headers(api, "ACCOUNTANT")).json()
    )


def _payments(url: str, invoice_id: str) -> list[Any]:
    return sql(url, "SELECT * FROM payments WHERE invoice_id=$1", uuid.UUID(invoice_id))


# ------------------------------------------------------------------ invoices
def test_invoice_balance_math_and_number_format(api: TestClient, world: Any) -> None:
    inv = make_invoice(api, world.url, world.student_ids[0], "12000.00", discount="2000.00")
    assert inv["invoice_number"].startswith(f"INV-{real_today().year}-")
    assert (inv["net_amount"], inv["paid_amount"], inv["outstanding"]) == (
        "10000.00",
        "0.00",
        "10000.00",
    )
    assert inv["payment_status"] == "UNPAID" and inv["is_overdue"] is False
    second = make_invoice(api, world.url, world.student_ids[0])
    assert second["invoice_number"] != inv["invoice_number"]
    h = role_headers(api, "ACCOUNTANT")
    assert (
        api.get(f"/api/v1/invoices/{inv['id']}", headers=h).json()["lines"][0]["amount"]
        == "12000.00"
    )
    assert api.get(f"/api/v1/invoices/{uuid.uuid4()}", headers=h).status_code == 404
    assert api.get("/api/v1/invoices", headers=h).status_code == 422  # must filter by student
    assert (
        len(
            api.get(
                "/api/v1/invoices", headers=h, params={"student_id": world.student_ids[0]}
            ).json()
        )
        == 2
    )


def test_invoice_validation(api: TestClient, world: Any) -> None:
    h = role_headers(api, "ACCOUNTANT")
    from tests.api_helpers import fee_type_id

    line = {"fee_type_id": fee_type_id(world.url), "description": "Tuition", "amount": "100.00"}
    base = {
        "student_id": world.student_ids[0],
        "fee_period": "T",
        "due_date": "2027-01-10",
        "lines": [line],
    }
    assert api.post("/api/v1/invoices", headers=h, json=base).status_code == 201
    bad = [
        {**base, "discount_amount": "150.00"},  # discount > gross
        {**base, "discount_amount": "-1.00"},
        {**base, "lines": [{**line, "amount": "10.005"}]},  # 3 decimals
        {**base, "lines": [{**line, "amount": 100.5}]},  # float JSON number refused
        {**base, "lines": [{**line, "amount": "-5.00"}]},
        {**base, "lines": []},
        {**base, "lines": [{**line, "fee_type_id": str(uuid.uuid4())}]},
        {**base, "student_id": str(uuid.uuid4())},
        {**base, "extra": 1},
    ]
    codes = [api.post("/api/v1/invoices", headers=h, json=b).status_code for b in bad]
    assert codes == [422, 422, 422, 422, 422, 422, 422, 404, 422]
    for role in ("SCHOOL_ADMIN",):
        assert (
            api.post("/api/v1/invoices", headers=role_headers(api, role), json=base).status_code
            == 403
        )
    assert (
        api.post("/api/v1/invoices", headers=headers_for(api, world.teacher), json=base).status_code
        == 403
    )


def test_cancel_invoice_rules(api: TestClient, world: Any) -> None:
    h = role_headers(api, "ACCOUNTANT")
    paid = make_invoice(api, world.url, world.student_ids[0], "500.00")
    assert pay(api, h, paid["id"], "100.00").status_code == 201
    r = api.post(f"/api/v1/invoices/{paid['id']}/cancel", headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "HAS_PAYMENTS"
    free = make_invoice(api, world.url, world.student_ids[1], "500.00")
    done = api.post(f"/api/v1/invoices/{free['id']}/cancel", headers=h)
    assert done.status_code == 200 and done.json()["status"] == "CANCELLED"
    assert api.post(f"/api/v1/invoices/{free['id']}/cancel", headers=h).status_code == 409
    assert pay(api, h, free["id"], "10.00").json()["error"]["code"] == "INVOICE_NOT_PAYABLE"
    draft = make_invoice(api, world.url, world.student_ids[2], "500.00", status="DRAFT")
    assert pay(api, h, draft["id"], "10.00").status_code == 409


# ------------------------------------------------------------------ payments
def test_partial_then_full_payment_status_transitions(api: TestClient, world: Any) -> None:
    h = role_headers(api, "ACCOUNTANT")
    inv = make_invoice(api, world.url, world.student_ids[0], "1000.00")
    first = pay(api, h, inv["id"], "400.00", method="UPI", reference_number="UPI-1")
    assert (
        first.status_code == 201
        and first.json()["amount"] == "400.00"
        and first.json()["status"] == "SUCCESS"
    )
    now = api.get(f"/api/v1/invoices/{inv['id']}", headers=h).json()
    assert (now["paid_amount"], now["outstanding"], now["payment_status"]) == (
        "400.00",
        "600.00",
        "PARTIALLY_PAID",
    )
    assert pay(api, h, inv["id"], "600.00").status_code == 201
    done = api.get(f"/api/v1/invoices/{inv['id']}", headers=h).json()
    assert (done["outstanding"], done["payment_status"]) == ("0.00", "PAID")
    over = pay(api, h, inv["id"], "0.01")
    assert over.status_code == 409 and over.json()["error"]["code"] == "OVERPAYMENT"
    fees = _fees(api, world.student_ids[0])
    assert fees["summary"]["total_paid"] == "1000.00" and len(fees["payments"]) == 2


def test_overpayment_blocked_and_allowed_by_setting(api: TestClient, world: Any) -> None:
    h = role_headers(api, "ACCOUNTANT")
    inv = make_invoice(api, world.url, world.student_ids[0], "100.00")
    r = pay(api, h, inv["id"], "100.01")
    assert r.status_code == 409 and r.json()["error"]["details"] == [{"outstanding": "100.00"}]
    sql(world.url, "UPDATE school_settings SET allow_overpayment=true WHERE id=1")
    try:
        assert pay(api, h, inv["id"], "150.00").status_code == 201
        assert (
            api.get(f"/api/v1/invoices/{inv['id']}", headers=h).json()["outstanding"] == "0.00"
        )  # never negative
    finally:
        sql(world.url, "UPDATE school_settings SET allow_overpayment=false WHERE id=1")


@pytest.mark.parametrize("amount", ["0", "0.00", "-5.00", "abc", "1e3", "10.001", "", " "])
def test_bad_amounts_rejected(api: TestClient, world: Any, amount: str) -> None:
    inv = make_invoice(api, world.url, world.student_ids[0], "100.00")
    r = pay(api, role_headers(api, "ACCOUNTANT"), inv["id"], amount)
    assert r.status_code == 422, r.text
    assert _payments(world.url, inv["id"]) == []


def test_float_amount_and_missing_or_bad_key_rejected(api: TestClient, world: Any) -> None:
    h = role_headers(api, "ACCOUNTANT")
    inv = make_invoice(api, world.url, world.student_ids[0], "100.00")
    body = {"invoice_id": inv["id"], "method": "CASH"}
    assert (
        api.post(
            "/api/v1/payments",
            headers={**h, "Idempotency-Key": "valid-key-0001"},
            json={**body, "amount": 10.5},
        ).status_code
        == 422
    )
    assert (
        api.post("/api/v1/payments", headers=h, json={**body, "amount": "10.00"}).status_code == 422
    )  # no key
    for key in ("short", "has space in key", "x" * 101, "bad/key/value"):
        r = api.post(
            "/api/v1/payments",
            headers={**h, "Idempotency-Key": key},
            json={**body, "amount": "10.00"},
        )
        assert r.status_code == 422, key
    assert api.post("/api/v1/payments", headers={**h, "Idempotency-Key": "valid-key-0002"},
                    json={**body, "amount": "10.00", "payment_date": (real_today() + timedelta(days=1)).isoformat()}).status_code == 422  # fmt: skip
    assert _payments(world.url, inv["id"]) == []


def test_idempotent_replay_same_result_and_conflict_on_different_payload(
    api: TestClient, world: Any
) -> None:
    h = role_headers(api, "ACCOUNTANT")
    inv = make_invoice(api, world.url, world.student_ids[0], "1000.00")
    first = pay(api, h, inv["id"], "250.00", key="idem-key-1111", reference_number="R1")
    again = pay(api, h, inv["id"], "250.00", key="idem-key-1111", reference_number="R1")
    assert first.status_code == 201 and again.status_code == 200
    assert again.json() == first.json() and again.headers["Idempotent-Replay"] == "true"
    assert len(_payments(world.url, inv["id"])) == 1
    for changed in ({"amount": "251.00"}, {"reference_number": "R2"}, {"method": "UPI"}):
        args = {"amount": "250.00", "reference_number": "R1", **changed}
        r = pay(api, h, inv["id"], args.pop("amount"), key="idem-key-1111", **args)
        assert r.status_code == 409 and r.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT", changed
    other_inv = make_invoice(api, world.url, world.student_ids[1], "1000.00")
    assert (
        pay(
            api, h, other_inv["id"], "250.00", key="idem-key-1111", reference_number="R1"
        ).status_code
        == 409
    )
    sa = role_headers(api, "SUPER_ADMIN")
    assert (
        pay(api, sa, inv["id"], "250.00", key="idem-key-1111", reference_number="R1").status_code
        == 409
    )  # other user
    assert len(_payments(world.url, inv["id"])) == 1
    assert Decimal(
        api.get(f"/api/v1/invoices/{inv['id']}", headers=h).json()["paid_amount"]
    ) == Decimal("250.00")


def test_school_admin_payment_permission_is_config_controlled(
    api_factory: Any, mutable_db_url: str
) -> None:
    off = api_factory()
    w = build_world(off, mutable_db_url, students=1)
    inv = make_invoice(off, mutable_db_url, w.student_ids[0], "100.00")
    assert pay(off, role_headers(off, "SCHOOL_ADMIN"), inv["id"], "10.00").status_code == 403
    on = api_factory(SCHOOL_ADMIN_CAN_RECORD_PAYMENT=True)
    assert pay(on, role_headers(on, "SCHOOL_ADMIN"), inv["id"], "10.00").status_code == 201
    assert pay(on, headers_for(on, w.teacher), inv["id"], "10.00").status_code == 403


def test_reversal_rules_and_effect(api: TestClient, world: Any) -> None:
    h = role_headers(api, "ACCOUNTANT")
    inv = make_invoice(api, world.url, world.student_ids[0], "800.00")
    p = pay(api, h, inv["id"], "800.00").json()
    assert (
        api.post(f"/api/v1/payments/{p['id']}/reverse", headers=h, json={"reason": "x"}).status_code
        == 422
    )
    assert (
        api.post(
            f"/api/v1/payments/{p['id']}/reverse",
            headers=role_headers(api, "SCHOOL_ADMIN"),
            json={"reason": "duplicate entry"},
        ).status_code
        == 403
    )
    ok = api.post(
        f"/api/v1/payments/{p['id']}/reverse", headers=h, json={"reason": "duplicate entry"}
    )
    assert ok.status_code == 200 and ok.json()["status"] == "REVERSED"
    assert (
        api.get(f"/api/v1/invoices/{inv['id']}", headers=h).json()["outstanding"] == "800.00"
    )  # only SUCCESS counts
    assert (
        api.post(
            f"/api/v1/payments/{p['id']}/reverse", headers=h, json={"reason": "again again"}
        ).status_code
        == 409
    )
    assert (
        api.post(
            f"/api/v1/payments/{uuid.uuid4()}/reverse", headers=h, json={"reason": "no such"}
        ).status_code
        == 404
    )
    sa = role_headers(api, "SUPER_ADMIN")
    rows = api.get(
        "/api/v1/audit-logs", headers=sa, params={"action": "PAYMENT_REVERSED", "limit": 50}
    ).json()["items"]
    assert [
        r
        for r in rows
        if r["resource_id"] == p["id"] and r["metadata"]["reason"] == "duplicate entry"
    ]
    assert pay(api, h, inv["id"], "800.00").status_code == 201  # can be paid again


def test_payment_list_filters_and_pagination(api: TestClient, world: Any) -> None:
    h = role_headers(api, "ACCOUNTANT")
    inv = make_invoice(api, world.url, world.student_ids[0], "1000.00")
    for _ in range(3):
        pay(api, h, inv["id"], "100.00")
    seen, cursor = [], None
    while True:
        params: dict[str, Any] = {"invoice_id": inv["id"], "limit": 2}
        if cursor:
            params["cursor"] = cursor
        body = api.get("/api/v1/payments", headers=h, params=params).json()
        seen += [i["id"] for i in body["items"]]
        cursor = body["page"]["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 3 == len(set(seen))
    assert api.get("/api/v1/payments", headers=h, params={"cursor": "###"}).status_code == 400


# ------------------------------------------------------------------ API-06 / API-08
def test_failed_payment_write_is_rolled_back(
    api: TestClient, world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = role_headers(api, "ACCOUNTANT")
    inv = make_invoice(api, world.url, world.student_ids[0], "100.00")
    real = audit_module.log

    async def boom(session: Any, **kw: Any) -> None:
        if kw.get("action") == "PAYMENT_RECORDED":
            raise RuntimeError("simulated failure after insert")
        await real(session, **kw)

    monkeypatch.setattr(audit_module, "log", boom)
    assert pay(api, h, inv["id"], "50.00", key="rollback-key-1").status_code == 500
    monkeypatch.undo()
    assert _payments(world.url, inv["id"]) == []
    assert (
        pay(api, h, inv["id"], "50.00", key="rollback-key-1").status_code == 201
    )  # key was not burnt


async def _service_actor(url: str, email: str) -> Actor:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as s:
            user = (await s.execute(select(User).where(User.email == email))).scalar_one()
            return await build_actor(s, user, make_settings(DATABASE_URL=url))
    finally:
        await engine.dispose()


async def test_concurrent_payments_cannot_overpay(
    api: TestClient, world: Any, mutable_db_url: str
) -> None:
    inv = make_invoice(api, mutable_db_url, world.student_ids[0], "1000.00")
    actor = await _service_actor(mutable_db_url, "accountant1@school.test")
    settings = make_settings(DATABASE_URL=mutable_db_url)
    engine = create_async_engine(mutable_db_url, poolclass=NullPool)

    async def attempt(i: int) -> str:
        async with AsyncSession(engine, expire_on_commit=False) as s:
            body = PaymentCreate(invoice_id=uuid.UUID(inv["id"]), amount="300.00", method="CASH")
            try:
                await fee_service.record_payment(
                    s, actor, settings, body, f"race-key-{i:04d}-{inv['id'][:6]}"
                )
                await s.commit()
                return "ok"
            except Exception as exc:
                await s.rollback()
                return getattr(exc, "code", "ERR")

    results = await asyncio.gather(*(attempt(i) for i in range(8)))
    await engine.dispose()
    assert sorted(results) == ["OVERPAYMENT"] * 5 + ["ok"] * 3, results
    paid = sum(Decimal(str(r["amount"])) for r in _payments(mutable_db_url, inv["id"]))
    assert paid == Decimal("900.00") and paid <= Decimal("1000.00")


async def test_concurrent_same_key_creates_exactly_one_payment(
    api: TestClient, world: Any, mutable_db_url: str
) -> None:
    inv = make_invoice(api, mutable_db_url, world.student_ids[0], "1000.00")
    actor = await _service_actor(mutable_db_url, "accountant1@school.test")
    settings = make_settings(DATABASE_URL=mutable_db_url)
    engine = create_async_engine(mutable_db_url, poolclass=NullPool)

    async def attempt() -> bool:
        async with AsyncSession(engine, expire_on_commit=False) as s:
            body = PaymentCreate(invoice_id=uuid.UUID(inv["id"]), amount="200.00", method="CASH")
            _, replayed = await fee_service.record_payment(
                s, actor, settings, body, "same-key-concurrent"
            )
            await s.commit()
            return replayed

    results = await asyncio.gather(*(attempt() for _ in range(6)))
    await engine.dispose()
    assert sorted(results) == [False] + [True] * 5
    assert len(_payments(mutable_db_url, inv["id"])) == 1


# ------------------------------------------------------------------ pending list / summary
def test_pending_fees_filters_sorting_totals_vs_oracle(api: TestClient, world: Any) -> None:
    h = role_headers(api, "ACCOUNTANT")
    today = real_today()
    a = make_invoice(
        api, world.url, world.student_ids[0], "1000.00", due=today - timedelta(days=5)
    )  # overdue
    b = make_invoice(api, world.url, world.student_ids[1], "5000.00", due=today + timedelta(days=5))
    c = make_invoice(
        api, world.url, world.student_ids[2], "20000.00", due=today - timedelta(days=1)
    )  # overdue
    paid = make_invoice(api, world.url, world.student_ids[3], "300.00")
    pay(api, h, paid["id"], "300.00")
    pay(api, h, c["id"], "5000.00")  # c outstanding 15000
    cls = f"7{world.section}"
    body = api.get("/api/v1/fees/pending", headers=h, params={"class": cls, "limit": 100}).json()
    got = {i["invoice_id"]: i for i in body["items"]}
    assert set(got) == {a["id"], b["id"], c["id"]}  # fully paid invoice excluded
    assert got[c["id"]]["outstanding"] == "15000.00" and got[c["id"]]["is_overdue"] is True
    oracle = sql(
        world.url,
        "SELECT count(*) n, sum(outstanding) s FROM v_invoice_balance v JOIN enrollments e ON e.student_id=v.student_id JOIN classes c ON c.id=e.class_id WHERE c.id=$1 AND v.status='ISSUED' AND v.outstanding>0",
        uuid.UUID(world.class_id),
    )[0]
    assert body["totals"] == {
        "invoices": oracle["n"],
        "outstanding": str(Decimal(oracle["s"]).quantize(Decimal("0.01"))),
    }
    assert body["totals"]["outstanding"] == "21000.00"
    over = api.get(
        "/api/v1/fees/pending", headers=h, params={"class": cls, "overdue_only": True}
    ).json()
    assert {i["invoice_id"] for i in over["items"]} == {a["id"], c["id"]}
    rng = api.get(
        "/api/v1/fees/pending",
        headers=h,
        params={"class": cls, "min_outstanding": "2000", "max_outstanding": "15000"},
    ).json()
    assert {i["invoice_id"] for i in rng["items"]} == {b["id"], c["id"]}
    by_out = api.get(
        "/api/v1/fees/pending",
        headers=h,
        params={"class": cls, "sort": "outstanding", "order": "desc"},
    ).json()
    assert [i["outstanding"] for i in by_out["items"]] == ["15000.00", "5000.00", "1000.00"]
    p1 = api.get(
        "/api/v1/fees/pending",
        headers=h,
        params={"class": cls, "sort": "outstanding", "order": "desc", "limit": 2},
    ).json()
    p2 = api.get(
        "/api/v1/fees/pending",
        headers=h,
        params={
            "class": cls,
            "sort": "outstanding",
            "order": "desc",
            "limit": 2,
            "cursor": p1["page"]["next_cursor"],
        },
    ).json()
    assert [i["outstanding"] for i in p1["items"] + p2["items"]] == [
        "15000.00",
        "5000.00",
        "1000.00",
    ]
    assert p2["page"]["next_cursor"] is None
    assert (
        api.get(
            "/api/v1/fees/pending",
            headers=h,
            params={"min_outstanding": "9", "max_outstanding": "1"},
        ).status_code
        == 422
    )
    assert "definition" in body and body["as_of"] == today.isoformat()


def test_collection_summary_matches_oracle_with_refunds(api: TestClient, world: Any) -> None:
    h = role_headers(api, "ACCOUNTANT")
    day = real_today()
    inv = make_invoice(api, world.url, world.student_ids[0], "5000.00")
    p1 = pay(api, h, inv["id"], "3000.00", method="UPI").json()
    pay(api, h, inv["id"], "1000.00", method="CASH")
    failed = pay(api, h, inv["id"], "500.00").json()
    sql(world.url, "UPDATE payments SET status='FAILED' WHERE id=$1", uuid.UUID(failed["id"]))
    sql(
        world.url,
        "INSERT INTO refunds (payment_id, amount, status, reason, created_by) VALUES ($1, 400, 'COMPLETED', 'test', (SELECT id FROM users LIMIT 1))",
        uuid.UUID(p1["id"]),
    )
    sql(
        world.url,
        "INSERT INTO refunds (payment_id, amount, status, reason, created_by) VALUES ($1, 999, 'PENDING', 'not counted', (SELECT id FROM users LIMIT 1))",
        uuid.UUID(p1["id"]),
    )
    params = {"date_from": day.isoformat(), "date_to": day.isoformat(), "class": "7"}
    body = api.get("/api/v1/fees/collection-summary", headers=h, params=params).json()
    oracle = sql(
        world.url,
        "SELECT COALESCE(SUM(p.amount),0) c FROM payments p JOIN enrollments e ON e.student_id=p.student_id JOIN classes c ON c.id=e.class_id WHERE p.status='SUCCESS' AND p.payment_date=$1 AND c.grade='7'",
        day,
    )[0]["c"]
    refunds = sql(
        world.url,
        "SELECT COALESCE(SUM(r.amount),0) c FROM refunds r JOIN payments p ON p.id=r.payment_id JOIN enrollments e ON e.student_id=p.student_id JOIN classes c ON c.id=e.class_id WHERE r.status='COMPLETED' AND (r.created_at AT TIME ZONE 'Asia/Kolkata')::date=$1 AND c.grade='7'",
        day,
    )[0]["c"]
    assert Decimal(body["net_total"]) == Decimal(oracle) - Decimal(refunds)
    assert body["items"][0]["refunded"] == str(Decimal(refunds).quantize(Decimal("0.01")))
    assert "COMPLETED refunds" in body["definition"]
    by_method = api.get(
        "/api/v1/fees/collection-summary", headers=h, params={**params, "group_by": "method"}
    ).json()["items"]
    assert {i["group"] for i in by_method} >= {"UPI", "CASH"}
    for g in ("month", "class"):
        assert (
            api.get(
                "/api/v1/fees/collection-summary", headers=h, params={**params, "group_by": g}
            ).status_code
            == 200
        )
    default = api.get("/api/v1/fees/collection-summary", headers=h).json()
    assert (
        default["range"]["defaulted"] is True
        and default["range"]["from"] == day.replace(day=1).isoformat()
    )
    assert (
        api.get(
            "/api/v1/fees/collection-summary", headers=h, params={"group_by": "student"}
        ).status_code
        == 422
    )
    assert (
        api.get("/api/v1/fees/collection-summary", headers=h, params={"class": "7A"}).status_code
        == 422
    )
    assert CSRF
