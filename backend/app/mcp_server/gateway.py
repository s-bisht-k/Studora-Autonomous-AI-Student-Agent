"""A persistent in-process MCP connection for the agent (MCP-08): one session, reused for every call.

The caller's token is attached per call as request meta; the gateway holds no identity.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast

from app.mcp_server.backend_client import BackendClient
from app.mcp_server.server import build_server
from mcp import Client


class McpGateway:
    """Owns one MCP client session inside its own task, so start() and stop() may be called from
    different tasks (anyio cancel scopes must be exited by the task that entered them)."""

    def __init__(self, backend: BackendClient, *, max_rows: int = 25) -> None:
        self._server = build_server(backend, max_rows=max_rows)
        self._client: Client | None = None
        self._task: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()
        self._stop = asyncio.Event()
        self._error: BaseException | None = None
        self.sessions_opened = 0

    async def _run(self) -> None:
        try:
            # validate_tool_results=False: otherwise the client re-lists tools (without identity) on every call.
            async with Client(self._server, validate_tool_results=False) as client:
                self._client = client
                self.sessions_opened += 1
                self._ready.set()
                await self._stop.wait()
        except BaseException as exc:
            self._error = exc
            self._ready.set()
        finally:
            self._client = None

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="mcp-gateway")
        await self._ready.wait()
        if self._error is not None:
            raise RuntimeError("MCP gateway failed to start") from self._error

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            await self._task
            self._task = None

    def _started(self) -> Client:
        if self._client is None:
            raise RuntimeError("McpGateway.start() has not been called")
        return self._client

    async def list_tools(
        self, token: str, correlation_id: str | None = None
    ) -> list[dict[str, Any]]:
        res = await self._started().list_tools(meta=cast(Any, self._meta(token, correlation_id)))
        return [
            {"name": t.name, "description": t.description, "input_schema": t.input_schema}
            for t in res.tools
        ]

    async def call_tool(
        self, name: str, arguments: dict[str, Any], token: str, correlation_id: str | None = None
    ) -> dict[str, Any]:
        res = await self._started().call_tool(
            name, arguments, meta=cast(Any, self._meta(token, correlation_id))
        )
        payload = res.structured_content or {
            "ok": False,
            "error": {"code": "EMPTY_RESULT", "message": "No result.", "retryable": False},
        }
        return dict(payload)

    @staticmethod
    def _meta(token: str, correlation_id: str | None) -> dict[str, Any]:
        meta: dict[str, Any] = {"bearer_token": token}
        if correlation_id:
            meta["correlation_id"] = correlation_id
        return meta
