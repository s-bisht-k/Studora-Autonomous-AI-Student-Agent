"""FE-01/03: token handling, single-flight refresh, 401 retry, streaming, error mapping (mock backend)."""

from __future__ import annotations

import json
import threading
import time
from typing import Any

import httpx
import pytest

from app.api import Api, ApiError, SessionExpired


class Backend:
    """Tiny fake of the API with the behaviours the client relies on."""

    def __init__(self) -> None:
        self.log: list[tuple[str, str, dict[str, str]]] = []
        self.valid = "tok1"
        self.refreshes = 0
        self.cookie_ok = True
        self.expires_in = 600

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.log.append((req.method, req.url.path, dict(req.headers)))
        p = req.url.path
        if p == "/api/v1/auth/login":
            body = json.loads(req.content)
            if body["password"] != "pw":
                return httpx.Response(
                    401,
                    json={
                        "error": {
                            "code": "INVALID_CREDENTIALS",
                            "message": "Invalid email or password.",
                            "request_id": "r1",
                        }
                    },
                )
            return httpx.Response(
                200,
                json={"access_token": self.valid, "expires_in": self.expires_in},
                headers={"set-cookie": "refresh_token=RT; Path=/api/v1/auth; HttpOnly"},
            )
        if p == "/api/v1/auth/refresh":
            if not self.cookie_ok or "refresh_token=RT" not in req.headers.get("cookie", ""):
                return httpx.Response(
                    401, json={"error": {"code": "UNAUTHENTICATED", "message": "x"}}
                )
            time.sleep(0.05)
            self.refreshes += 1
            self.valid = f"tok{self.refreshes + 1}"
            return httpx.Response(200, json={"access_token": self.valid, "expires_in": 600})
        if p == "/api/v1/auth/logout":
            return httpx.Response(204)
        if req.headers.get("authorization") != f"Bearer {self.valid}":
            return httpx.Response(
                401,
                json={
                    "error": {"code": "UNAUTHENTICATED", "message": "Authentication is required."}
                },
            )
        if p == "/api/v1/auth/me":
            return httpx.Response(200, json={"name": "T", "role": "TEACHER", "permissions": []})
        if p == "/api/v1/chat/messages":
            sse = 'event: status\ndata: {"phase": "received", "session_id": "S"}\n\nevent: token\ndata: {"text": "Hi"}\n\nevent: done\ndata: {"outcome": "ok"}\n\n'
            return httpx.Response(
                200, content=sse.encode(), headers={"content-type": "text/event-stream"}
            )
        if p == "/api/v1/boom":
            return httpx.Response(500, text="<html>boom</html>")
        if p.endswith("/download"):
            return httpx.Response(
                410,
                json={"error": {"code": "REPORT_EXPIRED", "message": "This report has expired."}},
            )
        return httpx.Response(200, json={"items": []})


def make() -> tuple[Api, Backend]:
    be = Backend()
    return Api("http://api", transport=httpx.MockTransport(be)), be


def test_login_stores_token_in_memory_only_and_sends_csrf_header() -> None:
    api, be = make()
    api.login("a@x", "pw")
    assert api.signed_in and "tok1" not in repr(api) and "RT" not in repr(api)
    api.me()
    assert all(h.get("x-csrf-protection") == "1" for _, _, h in be.log)
    assert be.log[-1][2]["authorization"] == "Bearer tok1"


def test_login_failure_surfaces_server_message_and_request_id() -> None:
    api, _ = make()
    with pytest.raises(ApiError) as e:
        api.login("a@x", "bad")
    assert (
        e.value.status == 401
        and e.value.message == "Invalid email or password."
        and e.value.request_id == "r1"
    )
    assert not api.signed_in


def test_401_triggers_one_refresh_then_retry() -> None:  # FE-01 silent refresh
    api, be = make()
    api.login("a@x", "pw")
    be.valid = "rotated-elsewhere"  # server no longer accepts tok1
    be.refreshes = 5
    api.me()  # 401 -> refresh (cookie) -> new token -> retry
    paths = [p for _, p, _ in be.log]
    assert paths.count("/api/v1/auth/refresh") == 1 and paths[-1] == "/api/v1/auth/me"


def test_refresh_is_single_flight_across_threads() -> None:
    api, be = make()
    api.login("a@x", "pw")
    be.valid = "other"
    errors: list[Exception] = []

    def go() -> None:
        try:
            api.me()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors, errors
    assert be.refreshes == 1, "six parallel 401s must cause exactly one rotation"


def test_proactive_refresh_before_expiry() -> None:
    api, be = make()
    be.expires_in = 5  # inside the 30 s margin: refresh before the call
    api.login("a@x", "pw")
    be.valid = "tok2"
    be.refreshes = 1
    api.me()
    assert [p for _, p, _ in be.log].count("/api/v1/auth/refresh") == 1


def test_refresh_failure_ends_session_and_clears_state() -> None:
    api, be = make()
    api.login("a@x", "pw")
    be.valid, be.cookie_ok = "other", False
    with pytest.raises(SessionExpired):
        api.me()
    assert not api.signed_in


def test_logout_clears_token_and_cookie_jar() -> None:
    api, be = make()
    api.login("a@x", "pw")
    api.logout()
    assert not api.signed_in and ("POST", "/api/v1/auth/logout") in [(m, p) for m, p, _ in be.log]
    with pytest.raises(SessionExpired):
        api.me()


def test_chat_stream_yields_events_in_order() -> None:  # FE-03
    api, _ = make()
    api.login("a@x", "pw")
    events = list(api.chat_stream(message="hello"))
    assert [n for n, _ in events] == ["status", "token", "done"]


def test_non_json_error_body_is_mapped_without_leaking_html() -> None:
    api, _ = make()
    api.login("a@x", "pw")
    with pytest.raises(ApiError) as e:
        api.json("GET", "/boom")
    assert e.value.status == 500 and "<html>" not in e.value.message


def test_download_410_maps_to_api_error() -> None:  # FE-07
    api, _ = make()
    api.login("a@x", "pw")
    with pytest.raises(ApiError) as e:
        api.download_report("abc")
    assert (e.value.status, e.value.code) == (410, "REPORT_EXPIRED")


def test_no_token_in_any_request_url() -> None:
    api, be = make()
    api.login("a@x", "pw")
    api.me()
    api.reports()
    assert not any("tok1" in p for _, p, _ in be.log)


def test_unused(tmp_path: Any) -> None:  # keeps Any import honest
    assert tmp_path
