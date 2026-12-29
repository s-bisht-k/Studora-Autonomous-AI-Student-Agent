"""MCP test harness: the real backend app + the real MCP server in ONE event loop (no DB mocks)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from app.main import create_app
from app.mcp_server.backend_client import BackendClient
from app.mcp_server.gateway import McpGateway

from tests.api_helpers import SEED_USERS
from tests.conftest import FAST_AUTH, SEED_PASSWORD, make_settings


class RecordingTransport(httpx.AsyncBaseTransport):
    """Delegates to the ASGI app and remembers every request the MCP server made."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self.inner = inner
        self.calls: list[tuple[str, str, str, str]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(
            (
                request.method,
                request.url.path,
                request.headers.get("authorization", ""),
                request.headers.get("x-request-id", ""),
            )
        )
        return await self.inner.handle_async_request(request)


@dataclass
class Env:
    app: Any
    backend: BackendClient
    gateway: McpGateway
    recorder: RecordingTransport
    http: httpx.AsyncClient
    tokens: dict[str, str] = field(default_factory=dict)
    db_url: str = ""

    async def token(self, role: str) -> str:
        if role not in self.tokens:
            r = await self.http.post(
                "/api/v1/auth/login",
                json={"email": SEED_USERS[role], "password": SEED_PASSWORD},
            )
            assert r.status_code == 200, r.text
            self.tokens[role] = r.json()["access_token"]
        return self.tokens[role]

    async def call(self, role: str, tool: str, /, **args: Any) -> dict[str, Any]:
        return await self.gateway.call_tool(tool, args, await self.token(role))

    async def api(self, role: str, method: str, path: str, **kw: Any) -> httpx.Response:
        headers = {"Authorization": f"Bearer {await self.token(role)}", "X-CSRF-Protection": "1"}
        return await self.http.request(method, f"/api/v1{path}", headers=headers, **kw)


@pytest.fixture
async def env(mutable_db_url: str) -> AsyncIterator[Env]:
    cfg = make_settings(DATABASE_URL=mutable_db_url, **FAST_AUTH)
    app = create_app(cfg)
    async with app.router.lifespan_context(app):
        recorder = RecordingTransport(httpx.ASGITransport(app=app))
        backend = BackendClient(transport=recorder, timeout_seconds=10.0)
        gateway = McpGateway(backend, max_rows=cfg.MCP_MAX_ROWS_TO_LLM)
        await gateway.start()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as http:
            yield Env(app, backend, gateway, recorder, http, db_url=mutable_db_url)
        await gateway.stop()
        await backend.aclose()
