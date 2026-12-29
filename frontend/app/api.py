"""Typed client for the backend API (the Streamlit server talks to ``/api/v1`` over HTTP only).

Security properties (D-27, FE-01):
* The access token lives only in this object, which lives only in ``st.session_state`` (server memory).
* The refresh token is an httpOnly cookie held in this client's private cookie jar; the browser never sees it.
* Refresh is single-flight (a lock) so parallel 401s do not rotate the token twice (reuse detection).
* This module never imports anything from the backend package.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from typing import Any

import httpx

from app.sse import Event, parse_sse

CSRF = {"X-CSRF-Protection": "1"}
REFRESH_MARGIN_S = 30.0
COOKIE_NAME = "refresh_token"


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, request_id: str | None = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.request_id = status, code, message, request_id


class SessionExpired(ApiError):
    """The refresh cookie is gone or revoked: the user must sign in again."""

    def __init__(self) -> None:
        super().__init__(401, "SESSION_EXPIRED", "Your session has ended. Please sign in again.")


def _raise(resp: httpx.Response) -> None:
    if resp.is_success:
        return
    code, message, rid = "HTTP_ERROR", f"The server answered {resp.status_code}.", None
    try:
        err = resp.json().get("error", {})
        code, message, rid = (
            err.get("code", code),
            err.get("message", message),
            err.get("request_id"),
        )
    except (ValueError, AttributeError):
        pass
    raise ApiError(resp.status_code, str(code), str(message), rid)


class Api:
    def __init__(
        self,
        base_url: str,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._http = httpx.Client(
            base_url=base_url.rstrip("/") + "/api/v1",
            transport=transport,
            timeout=httpx.Timeout(timeout, read=120.0),
            headers=CSRF,
            follow_redirects=False,
        )
        self._lock = threading.Lock()
        self._token: str | None = None
        self._expires_at = 0.0
        self._refresh: str | None = None  # httpOnly refresh cookie value, kept server-side only

    # ---- token state (never exposed through repr, logs or session dumps)
    def __repr__(self) -> str:
        return f"Api(signed_in={self._token is not None})"

    @property
    def signed_in(self) -> bool:
        return self._token is not None

    def _keep_cookie(self, resp: httpx.Response) -> None:
        """Hold the refresh token ourselves: it works over plain-HTTP service networks where a Secure cookie
        would not be replayed by a cookie jar, and the browser never receives it."""
        for line in resp.headers.get_list("set-cookie"):
            first = line.split(";", 1)[0].strip()
            if first.startswith(f"{COOKIE_NAME}="):
                value = first.split("=", 1)[1]
                self._refresh = value or None

    def _cookie(self) -> dict[str, str]:
        return {"Cookie": f"{COOKIE_NAME}={self._refresh}"} if self._refresh else {}

    def _store(self, body: dict[str, Any]) -> None:
        self._token = str(body["access_token"])
        self._expires_at = time.monotonic() + float(body.get("expires_in", 600))

    def clear(self) -> None:
        self._token, self._expires_at, self._refresh = None, 0.0, None

    # ---- auth
    def login(self, email: str, password: str, mfa_code: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"email": email, "password": password}
        if mfa_code:
            payload["mfa_code"] = mfa_code
        resp = self._http.post("/auth/login", json=payload)
        _raise(resp)
        self._keep_cookie(resp)
        body = dict(resp.json())
        self._store(body)
        return body

    def refresh(self, *, stale_token: str | None = None) -> None:
        """Single-flight refresh: if another thread already refreshed, reuse its result."""
        with self._lock:
            if stale_token is not None and self._token != stale_token:
                return
            resp = self._http.post("/auth/refresh", headers=self._cookie())
            if resp.status_code in (401, 403):
                self.clear()
                raise SessionExpired
            _raise(resp)
            self._keep_cookie(resp)
            self._store(resp.json())

    def logout(self) -> None:
        try:
            if self._token:
                self._http.post("/auth/logout", headers={**self._auth(), **self._cookie()})
        except httpx.HTTPError:
            pass
        finally:
            self.clear()

    def _auth(self) -> dict[str, str]:
        if not self._token:
            raise SessionExpired
        return {"Authorization": f"Bearer {self._token}"}

    def _ensure_fresh(self) -> None:
        if self._token and time.monotonic() > self._expires_at - REFRESH_MARGIN_S:
            self.refresh(stale_token=self._token)

    # ---- requests
    def request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        self._ensure_fresh()
        token = self._token
        extra = kw.pop("headers", None) or {}
        resp = self._http.request(method, path, headers={**extra, **self._auth()}, **kw)
        if resp.status_code == 401:
            self.refresh(stale_token=token)
            resp = self._http.request(method, path, headers={**extra, **self._auth()}, **kw)
            if resp.status_code == 401:
                self.clear()
                raise SessionExpired
        return resp

    def json(self, method: str, path: str, **kw: Any) -> Any:
        resp = self.request(method, path, **kw)
        _raise(resp)
        return resp.json()

    # ---- resources
    def me(self) -> dict[str, Any]:
        return dict(self.json("GET", "/auth/me"))

    def dashboard(self) -> dict[str, Any]:
        return dict(self.json("GET", "/dashboard/summary"))

    def classes(self) -> list[dict[str, Any]]:
        return list(self.json("GET", "/classes"))

    def roster(self, class_name: str, limit: int = 200) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        cursor: str | None = None
        while len(out) < limit:
            params: dict[str, Any] = {"class": class_name, "status": "ACTIVE", "limit": 100}
            if cursor:
                params["cursor"] = cursor
            page = self.json("GET", "/students", params=params)
            out += page["items"]
            cursor = (page.get("page") or {}).get("next_cursor")
            if not cursor:
                break
        return out[:limit]

    def prepare_action(self, type_: str, payload: dict[str, Any]) -> dict[str, Any]:
        return dict(self.json("POST", "/pending-actions", json={"type": type_, "payload": payload}))

    def confirm_action(self, action_id: str) -> dict[str, Any]:
        return dict(self.json("POST", f"/pending-actions/{action_id}/confirm"))

    def cancel_action(self, action_id: str) -> dict[str, Any]:
        return dict(self.json("POST", f"/pending-actions/{action_id}/cancel"))

    # reports
    def reports(self) -> list[dict[str, Any]]:
        body = self.json("GET", "/reports")
        return list(body["items"] if isinstance(body, dict) else body)

    def create_report(self, spec: dict[str, Any]) -> dict[str, Any]:
        return dict(self.json("POST", "/reports", json={"spec": spec}))

    def report_status(self, report_id: str) -> dict[str, Any]:
        return dict(self.json("GET", f"/reports/{report_id}/status"))

    def cancel_report(self, report_id: str) -> dict[str, Any]:
        return dict(self.json("POST", f"/reports/{report_id}/cancel"))

    def download_report(self, report_id: str) -> bytes:
        resp = self.request("GET", f"/reports/{report_id}/download")
        _raise(resp)
        return resp.content

    # chat
    def chat_sessions(self) -> list[dict[str, Any]]:
        body = self.json("GET", "/chat/sessions")
        return list(body["items"] if isinstance(body, dict) else body)

    def chat_messages(self, session_id: str) -> list[dict[str, Any]]:
        body = self.json("GET", f"/chat/sessions/{session_id}/messages")
        return list(body["items"] if isinstance(body, dict) else body)

    def delete_chat(self, session_id: str) -> None:
        _raise(self.request("DELETE", f"/chat/sessions/{session_id}"))

    def transcribe(self, wav: bytes) -> dict[str, Any]:
        """Voice input: one short WAV recording -> ``{"text", "duration_seconds", "truncated"}``."""
        return dict(
            self.json(
                "POST", "/chat/transcribe", content=wav, headers={"Content-Type": "audio/wav"}
            )
        )

    def chat_stream(
        self,
        *,
        message: str | None = None,
        event: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> Iterator[Event]:
        """Stream one chat turn. Closing the generator closes the HTTP connection (the Stop button)."""
        body: dict[str, Any] = {}
        if message is not None:
            body["message"] = message
        if event is not None:
            body["event"] = event
        if session_id:
            body["session_id"] = session_id
        self._ensure_fresh()
        with self._http.stream("POST", "/chat/messages", json=body, headers=self._auth()) as resp:
            if resp.status_code == 401:
                resp.read()
                raise SessionExpired
            if not resp.is_success:
                resp.read()
                _raise(resp)
            yield from parse_sse(resp.iter_lines())

    # MFA (profile page)
    def mfa_enroll(self) -> dict[str, Any]:
        return dict(self.json("POST", "/auth/mfa/enroll"))

    def mfa_verify(self, code: str) -> dict[str, Any]:
        body = dict(self.json("POST", "/auth/mfa/verify", json={"code": code}))
        if body.get("access_token"):
            self._store({"access_token": body["access_token"], "expires_in": 600})
        return body
