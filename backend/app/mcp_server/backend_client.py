"""The only way the MCP server reaches school data: the backend's REST API (INV-4, D-04).

* ``inprocess`` mode talks to the FastAPI app through ``httpx.ASGITransport`` (no network hop).
* ``http`` mode talks to a base URL (standalone MCP server).
The caller's bearer token is supplied **per call** (D-05); nothing here knows how to authenticate.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import httpx
import structlog

from app.mcp_server.errors import ToolFailure

log = structlog.get_logger("app.mcp")

_RETRYABLE_STATUS = {429, 502, 503, 504}
_SAFE_5XX = "The school system had a problem handling this request."


class BackendClient:
    def __init__(
        self,
        *,
        asgi_app: Any | None = None,
        base_url: str = "http://backend/api/v1",
        timeout_seconds: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if transport is None and asgi_app is not None:
            transport = httpx.ASGITransport(app=asgi_app)
        self._timeout = timeout_seconds
        self._client = httpx.AsyncClient(
            transport=transport,
            base_url=base_url,
            timeout=httpx.Timeout(timeout_seconds),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def request(
        self,
        method: str,
        path: str,
        *,
        token: str,
        params: dict[str, Any] | None = None,
        json: Any | None = None,
        correlation_id: str | None = None,
    ) -> Any:
        cid = correlation_id or uuid.uuid4().hex
        headers = {
            "Authorization": f"Bearer {token}",
            "X-Request-ID": cid,
            "Accept": "application/json",
        }
        clean = {k: v for k, v in (params or {}).items() if v is not None}
        attempts = 2 if method.upper() == "GET" else 1  # retry only safe, idempotent reads
        last: Exception | None = None
        for _ in range(attempts):
            try:
                # asyncio.timeout is a hard deadline: httpx timeouts are not enforced by every
                # transport (ASGITransport, test transports), and 10 s is a requirement (MCP-08).
                async with asyncio.timeout(self._timeout):
                    response = await self._client.request(
                        method, path, params=clean, json=json, headers=headers
                    )
                break
            except (TimeoutError, httpx.TimeoutException, httpx.TransportError) as exc:
                last = exc
        else:
            log.warning("mcp_backend_unreachable", path=path, correlation_id=cid)
            timed_out = isinstance(last, TimeoutError | httpx.TimeoutException)
            raise ToolFailure(
                "BACKEND_TIMEOUT" if timed_out else "BACKEND_UNAVAILABLE",
                "The school system did not answer in time. Please try again."
                if timed_out
                else "The school system is not reachable right now.",
                retryable=True,
                correlation_id=cid,
            ) from None
        return self._unwrap(response, cid)

    @staticmethod
    def _unwrap(response: httpx.Response, cid: str) -> Any:
        if response.status_code < 400:
            return response.json() if response.content else None
        code, message = "REQUEST_FAILED", "The request could not be completed."
        try:
            err = response.json().get("error", {})
            code = str(err.get("code", code))[:60]
            message = str(err.get("message", message))[:300]
        except (ValueError, AttributeError):
            pass
        retryable = response.status_code in _RETRYABLE_STATUS
        if response.status_code >= 500:  # never forward server-side detail to the model
            code, message = (
                ("QUERY_TIMEOUT" if code == "QUERY_TIMEOUT" else "BACKEND_ERROR"),
                (message if code == "QUERY_TIMEOUT" else _SAFE_5XX),
            )
        if response.status_code == 401:
            code, message = "UNAUTHENTICATED", "Your session is not valid. Please sign in again."
        log.info("mcp_backend_error", status=response.status_code, code=code, correlation_id=cid)
        raise ToolFailure(code, message, retryable=retryable, correlation_id=cid)
