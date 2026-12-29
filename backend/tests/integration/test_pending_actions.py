"""API-11 / RBAC-09: two-step writes. The model may prepare; only the owner's confirm executes (INV-5)."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.api_helpers import (
    build_world,
    headers_for,
    make_invoice,
    role_headers,
    sql,
    working_days,
)

PA = "/api/v1/pending-actions"


@pytest.fixture
def world(api: TestClient, mutable_db_url: str) -> Any:
    return build_world(api, mutable_db_url)


def _att_payload(w: Any, day: Any) -> dict[str, Any]:
    return {
        "class_id": w.class_id,
        "attendance_date": day.isoformat(),
        "exceptions": [{"student_id": w.student_ids[0], "status": "ABSENT"}],
    }


def _prepare(api: TestClient, h: dict[str, str], type_: str, payload: dict[str, Any]) -> Any:
    return api.post(PA, headers=h, json={"type": type_, "payload": payload})


def _sessions(w: Any) -> int:
    return int(
        sql(
            w.url,
            "SELECT count(*) c FROM attendance_sessions WHERE class_id=$1",
            uuid.UUID(w.class_id),
        )[0]["c"]
    )


def test_prepare_does_not_write_and_confirm_executes_once(api: TestClient, world: Any) -> None:
    t = headers_for(api, world.teacher)
    day = working_days(world.url, 1)[0]
    r = _prepare(api, t, "MARK_ATTENDANCE", _att_payload(world, day))
    assert r.status_code == 201, r.text
    body = r.json()
    assert (
        body["status"] == "PENDING"
        and "absent" in body["preview"]
        and "ABSENT" not in body["preview"]
    )
    assert _sessions(world) == 0  # INV-5: preparing wrote nothing
    ok = api.post(f"{PA}/{body['id']}/confirm", headers=t)
    assert ok.status_code == 200 and ok.json()["status"] == "CONFIRMED" and ok.json()["result_ref"]
    assert _sessions(world) == 1
    again = api.post(f"{PA}/{body['id']}/confirm", headers=t)
    assert again.status_code == 409 and again.json()["error"]["code"] == "ACTION_NOT_PENDING"
    assert _sessions(world) == 1
    audits = sql(world.url, "SELECT action FROM audit_logs WHERE resource_id=$1", body["id"])
    assert {a["action"] for a in audits} >= {"PENDING_ACTION_CREATED", "PENDING_ACTION_CONFIRMED"}


def test_payment_action_runs_once_even_if_confirm_is_raced(api: TestClient, world: Any) -> None:
    inv = make_invoice(api, world.url, world.student_ids[0], "1000.00")
    acc = role_headers(api, "ACCOUNTANT")
    r = _prepare(
        api, acc, "RECORD_PAYMENT", {"invoice_id": inv["id"], "amount": "400.00", "method": "UPI"}
    )
    assert r.status_code == 201, r.text
    assert "₹400.00" in r.json()["preview"] and "₹600.00" in r.json()["preview"]
    aid = r.json()["id"]
    assert api.post(f"{PA}/{aid}/confirm", headers=acc).status_code == 200
    assert api.post(f"{PA}/{aid}/confirm", headers=acc).status_code == 409
    n = sql(world.url, "SELECT count(*) c FROM payments WHERE invoice_id=$1", uuid.UUID(inv["id"]))[
        0
    ]["c"]
    assert n == 1


def test_only_the_owner_can_see_confirm_or_cancel(api: TestClient, world: Any) -> None:
    t = headers_for(api, world.teacher)
    other = headers_for(api, world.other_teacher)
    aid = _prepare(
        api, t, "MARK_ATTENDANCE", _att_payload(world, working_days(world.url, 1)[0])
    ).json()["id"]
    for h in (other, role_headers(api, "SUPER_ADMIN"), role_headers(api, "SCHOOL_ADMIN")):
        assert api.post(f"{PA}/{aid}/confirm", headers=h).status_code == 404
        assert api.post(f"{PA}/{aid}/cancel", headers=h).status_code == 404
    assert api.post(f"{PA}/{uuid.uuid4()}/confirm", headers=t).status_code == 404
    assert _sessions(world) == 0
    assert api.post(f"{PA}/{aid}/confirm", headers=t).status_code == 200


def test_cancel_blocks_confirm(api: TestClient, world: Any) -> None:
    t = headers_for(api, world.teacher)
    aid = _prepare(
        api, t, "MARK_ATTENDANCE", _att_payload(world, working_days(world.url, 1)[0])
    ).json()["id"]
    assert api.post(f"{PA}/{aid}/cancel", headers=t).json()["status"] == "CANCELLED"
    assert api.post(f"{PA}/{aid}/confirm", headers=t).status_code == 409
    assert api.post(f"{PA}/{aid}/cancel", headers=t).status_code == 409
    assert _sessions(world) == 0


def test_expiry_is_enforced_and_persisted(api: TestClient, world: Any) -> None:
    t = headers_for(api, world.teacher)
    aid = _prepare(
        api, t, "MARK_ATTENDANCE", _att_payload(world, working_days(world.url, 1)[0])
    ).json()["id"]
    sql(
        world.url,
        "UPDATE pending_actions SET expires_at = now() - interval '1 second' WHERE id=$1",
        uuid.UUID(aid),
    )
    r = api.post(f"{PA}/{aid}/confirm", headers=t)
    assert r.status_code == 410 and r.json()["error"]["code"] == "ACTION_EXPIRED"
    assert (
        sql(world.url, "SELECT status FROM pending_actions WHERE id=$1", uuid.UUID(aid))[0][
            "status"
        ]
        == "EXPIRED"
    )
    assert api.post(f"{PA}/{aid}/confirm", headers=t).status_code == 410
    assert _sessions(world) == 0


def test_tampered_payload_is_refused(api: TestClient, world: Any) -> None:
    t = headers_for(api, world.teacher)
    aid = _prepare(
        api, t, "MARK_ATTENDANCE", _att_payload(world, working_days(world.url, 1)[0])
    ).json()["id"]
    sql(
        world.url,
        "UPDATE pending_actions SET payload = jsonb_set(payload, '{exceptions}', '[]') WHERE id=$1",
        uuid.UUID(aid),
    )
    r = api.post(f"{PA}/{aid}/confirm", headers=t)
    assert r.status_code == 409 and r.json()["error"]["code"] == "PAYLOAD_TAMPERED"
    assert _sessions(world) == 0
    assert (
        sql(world.url, "SELECT status FROM pending_actions WHERE id=$1", uuid.UUID(aid))[0][
            "status"
        ]
        == "FAILED"
    )


def test_failed_execution_leaves_no_partial_write(api: TestClient, world: Any) -> None:
    acc = role_headers(api, "ACCOUNTANT")
    inv = make_invoice(api, world.url, world.student_ids[0], "1000.00")
    aid = _prepare(
        api, acc, "RECORD_PAYMENT", {"invoice_id": inv["id"], "amount": "800.00", "method": "CASH"}
    ).json()["id"]
    # another payment lands first, so 800 now exceeds the outstanding amount
    other = api.post("/api/v1/payments", headers={**acc, "Idempotency-Key": "k-" + uuid.uuid4().hex},
                     json={"invoice_id": inv["id"], "amount": "500.00", "method": "CASH"})  # fmt: skip
    assert other.status_code == 201
    r = api.post(f"{PA}/{aid}/confirm", headers=acc)
    assert r.status_code >= 400
    assert (
        sql(world.url, "SELECT status FROM pending_actions WHERE id=$1", uuid.UUID(aid))[0][
            "status"
        ]
        == "FAILED"
    )
    assert (
        sql(world.url, "SELECT count(*) c FROM payments WHERE invoice_id=$1", uuid.UUID(inv["id"]))[
            0
        ]["c"]
        == 1
    )


def test_permission_and_validation_on_prepare(api: TestClient, world: Any) -> None:
    t = headers_for(api, world.teacher)
    acc = role_headers(api, "ACCOUNTANT")
    day = working_days(world.url, 1)[0]
    inv = make_invoice(api, world.url, world.student_ids[0], "1000.00")
    pay_payload = {"invoice_id": inv["id"], "amount": "100.00", "method": "CASH"}
    assert _prepare(api, t, "RECORD_PAYMENT", pay_payload).status_code == 403  # teachers cannot pay
    assert (
        _prepare(api, acc, "MARK_ATTENDANCE", _att_payload(world, day)).status_code == 403
    )  # nor accountants mark
    assert _prepare(api, t, "RECORD_PAYMENT", {**pay_payload, "amount": "1e3"}).status_code in (
        403,
        422,
    )
    assert _prepare(api, acc, "RECORD_PAYMENT", {**pay_payload, "amount": "1e3"}).status_code == 422
    assert (
        _prepare(api, acc, "RECORD_PAYMENT", {**pay_payload, "amount": "9999.00"}).status_code
        >= 400
    )  # exceeds outstanding
    assert api.post(PA, headers=t, json={"type": "DROP_TABLE", "payload": {}}).status_code == 422
    assert (
        api.post(
            PA,
            headers=t,
            json={"type": "MARK_ATTENDANCE", "payload": _att_payload(world, day), "user_id": "x"},
        ).status_code
        == 422
    )
    # a teacher not assigned to the class cannot prepare for it (record scope, INV-2)
    assert _prepare(
        api, headers_for(api, world.other_teacher), "MARK_ATTENDANCE", _att_payload(world, day)
    ).status_code in (403, 404)
    assert api.post(PA, json={"type": "MARK_ATTENDANCE", "payload": {}}).status_code == 401
    assert (
        sql(world.url, "SELECT count(*) c FROM payments WHERE invoice_id=$1", uuid.UUID(inv["id"]))[
            0
        ]["c"]
        == 0
    )
