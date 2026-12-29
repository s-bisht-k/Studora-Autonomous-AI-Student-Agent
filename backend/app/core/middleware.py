"""Pure ASGI middleware: request id, access log, last-resort 500 envelope."""

from __future__ import annotations

import re
import time
import uuid

import structlog
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import internal_error_response
from app.core.metrics import METRICS

REQUEST_ID_HEADER = "X-Request-ID"
_VALID_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
_log = structlog.get_logger("app.access")


def _security_headers(path: str) -> list[tuple[bytes, bytes]]:
    """Default security headers (SEC-05); a handler may override one by setting it itself."""
    base = [
        (b"x-content-type-options", b"nosniff"),
        (b"referrer-policy", b"no-referrer"),
        (b"x-frame-options", b"DENY"),
    ]
    if path.startswith("/api/"):
        base.append(
            (b"cache-control", b"no-store")
        )  # API data is never cached by browsers or proxies
    if not path.startswith("/docs"):  # Swagger UI (non-production only) needs scripts
        base.append((b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'"))
    return base


class RequestContextMiddleware:
    """Accept or create X-Request-ID, bind it to every log line, return it in the response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = ""
        for name, value in scope["headers"]:
            if name == REQUEST_ID_HEADER.lower().encode():
                incoming = value.decode("latin-1")
                break
        request_id = incoming if _VALID_ID.match(incoming) else uuid.uuid4().hex

        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        started = time.perf_counter()
        status = 500
        response_started = False

        async def send_wrapper(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                status = message["status"]
                response_started = True
                headers = [
                    (k, v) for k, v in message.get("headers", []) if k.lower() != b"x-request-id"
                ]
                headers.append((REQUEST_ID_HEADER.lower().encode(), request_id.encode()))
                present = {k.lower() for k, _ in headers}
                for name, value in _security_headers(scope["path"]):
                    if name not in present:
                        headers.append((name, value))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            _log.error("unhandled_exception", exc_info=True)
            if response_started:
                raise
            await internal_error_response()(scope, receive, send_wrapper)
        finally:
            elapsed = time.perf_counter() - started
            route = scope.get("route")
            template = (
                getattr(route, "path", None) or "unmatched"
            )  # templates only: no ids in labels
            METRICS.inc(
                "http_requests_total", method=scope["method"], route=template, status=str(status)
            )
            METRICS.observe("http_request_duration_seconds", elapsed, route=template)
            _log.info(
                "request",
                method=scope["method"],
                path=scope["path"],
                status=status,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
            structlog.contextvars.clear_contextvars()
