"""API-01..05 + PERF-09: contract vs K3, strict schemas, error envelope, allow-lists, query counts."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from tests.api_helpers import build_world, headers_for, role_headers

# Typed by hand from docs/REFERENCE.md K3 (Phase 1-4 rows). Rows 26-27 (reports, chat) and
# /metrics belong to Phases 7-8 and are asserted ABSENT-by-design in the gate report.
K3_PHASE4: set[tuple[str, str]] = {
    ("POST", "/api/v1/auth/login"), ("POST", "/api/v1/auth/refresh"), ("POST", "/api/v1/auth/logout"),
    ("GET", "/api/v1/auth/me"), ("POST", "/api/v1/auth/mfa/enroll"), ("POST", "/api/v1/auth/mfa/verify"),
    ("POST", "/api/v1/users"), ("GET", "/api/v1/users"), ("PATCH", "/api/v1/users/{user_id}"),
    ("POST", "/api/v1/users/{user_id}/classes"),
    ("GET", "/api/v1/students"), ("POST", "/api/v1/students"), ("GET", "/api/v1/students/{student_id}"),
    ("GET", "/api/v1/students/by-admission/{admission_number}"),
    ("GET", "/api/v1/students/{student_id}/attendance"), ("GET", "/api/v1/students/{student_id}/fees"),
    ("GET", "/api/v1/students/{student_id}/parents"), ("GET", "/api/v1/students/search/advanced"),
    ("GET", "/api/v1/classes"), ("GET", "/api/v1/classes/{class_id}"),
    ("GET", "/api/v1/classes/{class_id}/attendance"), ("GET", "/api/v1/attendance/summary"),
    ("POST", "/api/v1/attendance/sessions"), ("GET", "/api/v1/fees/pending"),
    ("GET", "/api/v1/fees/collection-summary"), ("GET", "/api/v1/invoices"), ("POST", "/api/v1/invoices"),
    ("GET", "/api/v1/invoices/{invoice_id}"), ("GET", "/api/v1/payments"), ("POST", "/api/v1/payments"),
    ("POST", "/api/v1/payments/{payment_id}/reverse"), ("GET", "/api/v1/dashboard/summary"),
    ("POST", "/api/v1/pending-actions"), ("POST", "/api/v1/pending-actions/{action_id}/confirm"),
    ("POST", "/api/v1/pending-actions/{action_id}/cancel"), ("POST", "/api/v1/result-sets"),
    ("GET", "/api/v1/result-sets/{result_set_id}/page"), ("GET", "/api/v1/audit-logs"),
}  # fmt: skip
EXTRA_OK = {
    ("POST", "/api/v1/invoices/{invoice_id}/cancel"),  # needed by the invoice lifecycle (E4)
    # Phase 7: K3 row 27 (chat); sessions list/messages/delete are the retention/delete requirement
    ("POST", "/api/v1/chat/messages"),
    ("POST", "/api/v1/chat/transcribe"),  # voice input, ADR D-67
    ("GET", "/api/v1/chat/sessions"),
    ("GET", "/api/v1/chat/sessions/{session_id}/messages"),
    ("DELETE", "/api/v1/chat/sessions/{session_id}"),
    # Phase 8: K3 row 26 (reports)
    ("POST", "/api/v1/reports"),
    ("GET", "/api/v1/reports"),
    ("GET", "/api/v1/reports/{report_id}/status"),
    ("GET", "/api/v1/reports/{report_id}/download"),
    ("POST", "/api/v1/reports/{report_id}/cancel"),
}


def _openapi_ops(api: TestClient) -> set[tuple[str, str]]:
    spec = api.get("/openapi.json").json()
    return {
        (m.upper(), p)
        for p, item in spec["paths"].items()
        if p.startswith("/api/v1")
        for m in item
        if m in {"get", "post", "patch", "put", "delete"}
    }


def test_openapi_matches_k3_for_phases_1_to_4(api: TestClient) -> None:  # API-01
    ops = _openapi_ops(api)
    assert K3_PHASE4 - ops == set(), f"K3 endpoints missing: {sorted(K3_PHASE4 - ops)}"
    assert ops - K3_PHASE4 - EXTRA_OK == set(), (
        f"undocumented endpoints: {sorted(ops - K3_PHASE4 - EXTRA_OK)}"
    )


def test_request_schemas_forbid_unknown_fields(api: TestClient) -> None:  # API-01
    spec = api.get("/openapi.json").json()
    request_models: set[str] = set()
    for path, item in spec["paths"].items():
        for op in item.values():
            body = (op.get("requestBody") or {}).get("content", {}).get("application/json", {})
            ref = body.get("schema", {}).get("$ref")
            if ref and path.startswith("/api/v1"):
                request_models.add(ref.rsplit("/", 1)[-1])
    assert len(request_models) >= 8
    loose = [
        m
        for m in sorted(request_models)
        if spec["components"]["schemas"][m].get("additionalProperties") is not False
    ]
    assert loose == [], f"request models that accept unknown fields: {loose}"


def test_error_envelope_and_status_codes(api: TestClient) -> None:  # API-02
    admin = role_headers(api, "SUPER_ADMIN")
    cases = {
        401: api.get("/api/v1/students"),
        403: api.get("/api/v1/users", headers=role_headers(api, "TEACHER")),
        404: api.get("/api/v1/students/00000000-0000-0000-0000-000000000099", headers=admin),
        422: api.get("/api/v1/students", headers=admin, params={"limit": 0}),
        405: api.delete("/api/v1/students", headers=admin),
    }
    for status, r in cases.items():
        assert r.status_code == status, (status, r.status_code, r.text)
        err = r.json().get("error")
        assert err and {"code", "message"} <= set(err), r.text
        assert "Traceback" not in r.text and "sqlalchemy" not in r.text.lower()
    assert "request_id" in cases[404].json()["error"] or "x-request-id" in cases[404].headers
    # 409/410 are covered by test_fees_api (idempotency) and test_pending_actions (expiry/replay)


def test_keyset_pagination_is_stable_and_capped(api: TestClient) -> None:  # API-03
    admin = role_headers(api, "SUPER_ADMIN")
    assert api.get("/api/v1/students", headers=admin, params={"limit": 101}).status_code == 422
    seen: list[str] = []
    cursor = None
    for _ in range(4):
        params: dict[str, Any] = {"limit": 50}
        if cursor:
            params["cursor"] = cursor
        body = api.get("/api/v1/students", headers=admin, params=params).json()
        seen += [i["admission_number"] for i in body["items"]]
        cursor = body["page"]["next_cursor"]
        if not cursor:
            break
    assert len(seen) == len(set(seen)) and seen == sorted(seen), "pages overlap or are unstable"
    assert len(seen) > 100
    assert api.get("/api/v1/students", headers=admin, params={"cursor": "garbage"}).status_code in (
        400,
        422,
    )


@pytest.mark.parametrize(
    ("path", "params"),
    [
        ("/api/v1/students", {"sort": "password_hash"}),
        ("/api/v1/students", {"status": "DROP"}),
        ("/api/v1/students", {"order_by": "1; DROP TABLE students"}),
        ("/api/v1/fees/pending", {"sort": "student_id; --"}),
        ("/api/v1/invoices", {"status": "WEIRD"}),
    ],
)
def test_sort_and_filter_values_are_allow_listed(
    api: TestClient, path: str, params: dict[str, str]
) -> None:  # API-04
    r = api.get(path, headers=role_headers(api, "SUPER_ADMIN"), params=params)
    assert r.status_code == 422 or (
        r.status_code == 200 and "order_by" in params and "sort" not in params
    ), (r.status_code, r.text)
    if r.status_code == 200:  # unknown query keys are ignored, never interpolated into SQL
        assert (
            api.get("/api/v1/students", headers=role_headers(api, "SUPER_ADMIN")).status_code == 200
        )


# ----------------------------------------------------------------- API-05 / PERF-09
class QueryCounter:
    def __init__(self, api: TestClient) -> None:
        self.engine = api.app.state.engine.sync_engine  # type: ignore[attr-defined]
        self.count = 0
        self.statements: list[str] = []

    def _hook(self, conn: Any, cur: Any, statement: str, *a: Any) -> None:
        self.count += 1
        self.statements.append(statement[:80])

    def __enter__(self) -> QueryCounter:
        event.listen(self.engine, "before_cursor_execute", self._hook)
        return self

    def __exit__(self, *exc: Any) -> None:
        event.remove(self.engine, "before_cursor_execute", self._hook)


@pytest.fixture
def world(api: TestClient, mutable_db_url: str) -> Any:
    return build_world(api, mutable_db_url)


def test_list_and_detail_endpoints_stay_within_10_queries(api: TestClient, world: Any) -> None:
    roles = {r: role_headers(api, r) for r in ("SUPER_ADMIN", "SCHOOL_ADMIN", "ACCOUNTANT")}
    roles["TEACHER"] = headers_for(api, world.teacher)
    sid, cid = world.student_ids[0], world.class_id
    paths = [
        "/api/v1/students?limit=50", f"/api/v1/students/{sid}", f"/api/v1/students/by-admission/{world.admissions[0]}",
        f"/api/v1/students/{sid}/attendance", f"/api/v1/students/{sid}/fees", f"/api/v1/students/{sid}/parents",
        "/api/v1/classes", f"/api/v1/classes/{cid}", f"/api/v1/classes/{cid}/attendance", "/api/v1/attendance/summary",
        "/api/v1/fees/pending?limit=50", "/api/v1/fees/collection-summary", f"/api/v1/invoices?student_id={sid}&limit=50",
        "/api/v1/payments?limit=50", "/api/v1/dashboard/summary",
        "/api/v1/students/search/advanced?attendance_below=75&limit=50",
        "/api/v1/students/search/advanced?attendance_below=75&fee_status=pending&limit=50",
    ]  # fmt: skip
    worst: list[tuple[int, str, str]] = []
    for role, headers in roles.items():
        for path in paths:
            with QueryCounter(api) as qc:
                r = api.get(path, headers=headers)
            if r.status_code != 200:
                continue  # role not allowed on this endpoint; covered by the matrix
            worst.append((qc.count, role, path))
            assert qc.count <= 10, f"{role} {path}: {qc.count} queries: {qc.statements}"
    assert len(worst) > 30, "too few endpoints actually exercised"
    # N+1 guard: a 50-row page must not cost more queries than a 5-row page
    with QueryCounter(api) as small:
        api.get("/api/v1/students?limit=5", headers=roles["SUPER_ADMIN"])
    with QueryCounter(api) as big:
        api.get("/api/v1/students?limit=50", headers=roles["SUPER_ADMIN"])
    assert big.count == small.count, (small.count, big.count)


def test_dashboard_is_cached_and_scoped_per_role(
    api: TestClient, world: Any
) -> None:  # PERF-04 (logic)
    admin, acc = role_headers(api, "SCHOOL_ADMIN"), role_headers(api, "ACCOUNTANT")
    t = headers_for(api, world.teacher)
    api.get("/api/v1/dashboard/summary", headers=admin)
    with QueryCounter(api) as qc:
        again = api.get("/api/v1/dashboard/summary", headers=admin)
    # only the auth lookup may touch the DB on a cache hit; no aggregate queries
    assert again.status_code == 200 and qc.count <= 3, qc.statements
    a, c, te = (api.get("/api/v1/dashboard/summary", headers=h).json() for h in (admin, acc, t))
    assert "attendance" in str(a) and "fees" in str(a)
    assert "attendance" not in str(c).lower().replace("attendance_", "") or "fees" in str(c)
    assert (
        "fee" not in str(te).lower() and "outstanding" not in str(te).lower()
    )  # teacher: attendance only
    assert a != c != te


def test_dashboard_cache_is_invalidated_by_payment_and_attendance_writes(
    api: TestClient, world: Any
) -> None:
    """Phase 5 step 5: a write must show up on the next dashboard read, not after the TTL."""
    from decimal import Decimal

    from tests.api_helpers import make_invoice, mark, pay, real_today

    acc = role_headers(api, "ACCOUNTANT")
    inv = make_invoice(api, world.url, world.student_ids[0], "700.00")
    api.get("/api/v1/dashboard/summary", headers=acc)
    before = api.get("/api/v1/dashboard/summary", headers=acc).json()
    assert before["cached"] is True and "as_of" in before  # the UI can show "as of"
    assert pay(api, acc, inv["id"], "300.00").status_code == 201
    after = api.get("/api/v1/dashboard/summary", headers=acc).json()
    assert after["cached"] is False
    assert Decimal(after["fees"]["collected_this_month"]) - Decimal(
        before["fees"]["collected_this_month"]
    ) == Decimal("300.00")
    assert Decimal(after["fees"]["pending_outstanding"]) == Decimal(
        before["fees"]["pending_outstanding"]
    ) - Decimal("300.00")

    t = headers_for(api, world.teacher)
    api.get("/api/v1/dashboard/summary", headers=t)
    t_before = api.get("/api/v1/dashboard/summary", headers=t).json()
    assert t_before["cached"] is True
    from tests.api_helpers import working_days

    day = working_days(world.url, 1)[0]
    assert mark(api, t, world, day).status_code == 201
    t_after = api.get("/api/v1/dashboard/summary", headers=t).json()
    assert t_after["cached"] is False
    if day == real_today():
        assert (
            t_after["attendance_today"]["registers_marked"]
            == t_before["attendance_today"]["registers_marked"] + 1
        )
