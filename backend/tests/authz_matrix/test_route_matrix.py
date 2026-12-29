"""RBAC-01/02/07: every route is registered in the matrix; role x endpoint x status; deny by default."""

from __future__ import annotations

from typing import Any

import pytest
from app.api.deps import require
from app.core.permissions import (
    PUBLIC_ROUTES,
    ROLE_PERMISSIONS,
    Role,
    find_marker,
    iter_api_routes,
)
from fastapi import Depends
from fastapi.testclient import TestClient

from tests.api_helpers import CSRF, role_headers

SA, AD, AC, TE = "SUPER_ADMIN", "SCHOOL_ADMIN", "ACCOUNTANT", "TEACHER"
ALL = {SA, AD, AC, TE}
DUMMY = "00000000-0000-0000-0000-000000000099"

# (method, route template) -> (roles allowed, concrete path, json body).  Typed from K3/K2, not
# derived from the code under test.  New route => add a row here or test_every_route... fails.
MATRIX: dict[tuple[str, str], tuple[set[str], str, dict[str, Any] | None]] = {
    ("POST", "/api/v1/auth/logout"): (ALL, "/api/v1/auth/logout", None),
    ("GET", "/api/v1/auth/me"): (ALL, "/api/v1/auth/me", None),
    ("POST", "/api/v1/auth/mfa/enroll"): (ALL, "/api/v1/auth/mfa/enroll", None),
    ("POST", "/api/v1/auth/mfa/verify"): (ALL, "/api/v1/auth/mfa/verify", {"code": "000000"}),
    ("POST", "/api/v1/users"): ({SA}, "/api/v1/users", {"email": "bad", "password": "x", "role": "TEACHER", "full_name": "n"}),
    ("GET", "/api/v1/users"): ({SA}, "/api/v1/users", None),
    ("PATCH", "/api/v1/users/{user_id}"): ({SA}, f"/api/v1/users/{DUMMY}", {}),
    ("POST", "/api/v1/users/{user_id}/classes"): ({SA}, f"/api/v1/users/{DUMMY}/classes", {"class_ids": []}),
    ("GET", "/api/v1/audit-logs"): ({SA}, "/api/v1/audit-logs", None),
    # ---- Phase 4 (typed from K2/K3 and docs/PERMISSIONS.md, not derived from the code) ----
    ("GET", "/api/v1/students"): (ALL, "/api/v1/students", None),
    ("POST", "/api/v1/students"): ({SA, AD}, "/api/v1/students", {}),
    ("GET", "/api/v1/students/search/advanced"): ({SA, AD, AC, TE}, "/api/v1/students/search/advanced", None),
    ("GET", "/api/v1/students/by-admission/{admission_number}"): (ALL, "/api/v1/students/by-admission/ZZ-0", None),
    ("GET", "/api/v1/students/{student_id}"): (ALL, f"/api/v1/students/{DUMMY}", None),
    ("GET", "/api/v1/students/{student_id}/attendance"): ({SA, AD, TE}, f"/api/v1/students/{DUMMY}/attendance", None),
    ("GET", "/api/v1/students/{student_id}/fees"): ({SA, AD, AC}, f"/api/v1/students/{DUMMY}/fees", None),
    ("GET", "/api/v1/students/{student_id}/parents"): ({SA, AD}, f"/api/v1/students/{DUMMY}/parents", None),
    ("GET", "/api/v1/classes"): (ALL, "/api/v1/classes", None),
    ("GET", "/api/v1/classes/{class_id}"): (ALL, f"/api/v1/classes/{DUMMY}", None),
    ("GET", "/api/v1/classes/{class_id}/attendance"): ({SA, AD, TE}, f"/api/v1/classes/{DUMMY}/attendance", None),
    ("GET", "/api/v1/attendance/summary"): ({SA, AD, TE}, "/api/v1/attendance/summary", None),
    ("POST", "/api/v1/attendance/sessions"): ({SA, AD, TE}, "/api/v1/attendance/sessions", {}),
    ("GET", "/api/v1/fees/pending"): ({SA, AD, AC}, "/api/v1/fees/pending", None),
    ("GET", "/api/v1/fees/collection-summary"): ({SA, AD, AC}, "/api/v1/fees/collection-summary", None),
    ("POST", "/api/v1/invoices"): ({SA, AC}, "/api/v1/invoices", {}),
    ("GET", "/api/v1/invoices"): ({SA, AD, AC}, "/api/v1/invoices", None),
    ("GET", "/api/v1/invoices/{invoice_id}"): ({SA, AD, AC}, f"/api/v1/invoices/{DUMMY}", None),
    ("POST", "/api/v1/invoices/{invoice_id}/cancel"): ({SA, AC}, f"/api/v1/invoices/{DUMMY}/cancel", {}),
    ("POST", "/api/v1/payments"): ({SA, AC}, "/api/v1/payments", {}),
    ("GET", "/api/v1/payments"): ({SA, AD, AC}, "/api/v1/payments", None),
    ("POST", "/api/v1/payments/{payment_id}/reverse"): ({SA, AC}, f"/api/v1/payments/{DUMMY}/reverse", {}),
    ("GET", "/api/v1/dashboard/summary"): (ALL, "/api/v1/dashboard/summary", None),
    ("POST", "/api/v1/result-sets"): ({SA, AD, AC, TE}, "/api/v1/result-sets", {}),
    ("GET", "/api/v1/result-sets/{result_set_id}/page"): ({SA, AD, AC, TE}, f"/api/v1/result-sets/{DUMMY}/page", None),
    ("POST", "/api/v1/pending-actions"): (ALL, "/api/v1/pending-actions", {}),
    ("POST", "/api/v1/pending-actions/{action_id}/confirm"): (ALL, f"/api/v1/pending-actions/{DUMMY}/confirm", None),
    ("POST", "/api/v1/pending-actions/{action_id}/cancel"): (ALL, f"/api/v1/pending-actions/{DUMMY}/cancel", None),
    # ---- Phase 7 (K3 row 27: chat is for every staff role; sessions are owner-only inside the service) ----
    ("POST", "/api/v1/chat/messages"): (ALL, "/api/v1/chat/messages", {}),
    ("POST", "/api/v1/chat/transcribe"): (ALL, "/api/v1/chat/transcribe", None),
    ("GET", "/api/v1/chat/sessions"): (ALL, "/api/v1/chat/sessions", None),
    ("GET", "/api/v1/chat/sessions/{session_id}/messages"): (ALL, f"/api/v1/chat/sessions/{DUMMY}/messages", None),
    ("DELETE", "/api/v1/chat/sessions/{session_id}"): (ALL, f"/api/v1/chat/sessions/{DUMMY}", None),
    # ---- Phase 8 (K3 row 26: every staff role may use reports; templates/columns are role-gated in the service) ----
    ("POST", "/api/v1/reports"): (ALL, "/api/v1/reports", {}),
    ("GET", "/api/v1/reports"): (ALL, "/api/v1/reports", None),
    ("GET", "/api/v1/reports/{report_id}/status"): (ALL, f"/api/v1/reports/{DUMMY}/status", None),
    ("GET", "/api/v1/reports/{report_id}/download"): (ALL, f"/api/v1/reports/{DUMMY}/download", None),
    ("POST", "/api/v1/reports/{report_id}/cancel"): (ALL, f"/api/v1/reports/{DUMMY}/cancel", None),
}  # fmt: skip
PUBLIC = {
    ("GET", "/healthz"),
    ("GET", "/readyz"),
    ("GET", "/metrics"),
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/auth/refresh"),
}


def _routes(client: TestClient) -> dict[tuple[str, str], Any]:
    out: dict[tuple[str, str], Any] = {}
    for route in iter_api_routes(client.app):
        for method in route.methods - {"HEAD", "OPTIONS"}:
            out[(method, route.path)] = route
    return out


def test_public_route_list_is_exactly_the_reviewed_one() -> None:
    assert set(PUBLIC_ROUTES) == PUBLIC


def test_every_route_is_public_by_design_or_in_the_matrix(api: TestClient) -> None:
    routes = _routes(api)
    assert routes, "no routes discovered; the route walker is broken"
    unregistered = [k for k in routes if k not in PUBLIC and k not in MATRIX]
    assert unregistered == [], f"routes missing from the permission matrix: {unregistered}"
    stale = [k for k in MATRIX if k not in routes]
    assert stale == [], f"matrix rows for routes that no longer exist: {stale}"


def test_every_non_public_route_declares_a_permission_that_matches_the_matrix(
    api: TestClient,
) -> None:
    for key, route in _routes(api).items():
        if key in PUBLIC:
            continue
        marker = find_marker(route)
        assert marker is not None, f"{key} has no require(...) declaration"
        if marker.permissions:
            holders = {
                r.value
                for r in Role
                if (all if not marker.any_of else any)(
                    p in ROLE_PERMISSIONS[r] for p in marker.permissions
                )
            }
        else:
            holders = {r.value for r in Role}  # authenticated-only route
        assert holders == MATRIX[key][0], (
            f"{key}: code allows {sorted(holders)}, matrix says {sorted(MATRIX[key][0])}"
        )


@pytest.mark.parametrize("key", sorted(MATRIX))
def test_role_by_endpoint_status_matrix(api: TestClient, key: tuple[str, str]) -> None:
    method, _ = key
    allowed, path, body = MATRIX[key]
    kwargs: dict[str, Any] = {"json": body} if body is not None else {}
    # anonymous: always 401
    assert api.request(method, path, headers=CSRF, **kwargs).status_code == 401, "anonymous"
    for role in sorted(ALL):
        headers = {**role_headers(api, role), **CSRF}
        status = api.request(method, path, headers=headers, **kwargs).status_code
        if role in allowed:
            assert status not in (401, 403), f"{role} should reach {key}, got {status}"
        else:
            assert status == 403, f"{role} must be forbidden on {key}, got {status}"


def test_forbidden_response_is_uniform_and_leaks_nothing(api: TestClient) -> None:
    response = api.get("/api/v1/users", headers=role_headers(api, TE))
    assert response.status_code == 403
    err = response.json()["error"]
    assert err["code"] == "FORBIDDEN" and "USER_MANAGE" not in response.text


# ----------------------------------------------------------------------------- RBAC-07
def test_route_without_declared_permission_is_rejected(api: TestClient) -> None:
    @api.app.get("/api/v1/_undeclared")  # type: ignore[attr-defined]
    async def undeclared() -> dict[str, str]:
        return {"leak": "yes"}

    for headers in ({}, role_headers(api, SA)):
        r = api.get("/api/v1/_undeclared", headers=headers)
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "ROUTE_NOT_REGISTERED"
        assert "leak" not in r.text


def test_declaring_a_permission_makes_the_same_route_reachable(api: TestClient) -> None:
    from app.core.permissions import Permission

    @api.app.get("/api/v1/_declared", dependencies=[Depends(require(Permission.CHAT_USE))])  # type: ignore[attr-defined]
    async def declared() -> dict[str, str]:
        return {"ok": "yes"}

    assert api.get("/api/v1/_declared").status_code == 401
    assert api.get("/api/v1/_declared", headers=role_headers(api, TE)).status_code == 200


def test_unknown_paths_and_methods_do_not_bypass(api: TestClient) -> None:
    assert api.get("/api/v1/nope", headers=role_headers(api, SA)).status_code == 404
    assert api.delete("/api/v1/users", headers=role_headers(api, SA)).status_code == 405
