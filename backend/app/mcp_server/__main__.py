"""Standalone MCP server for external MCP clients.

    MCP_ACCESS_TOKEN=<access token> python -m app.mcp_server --transport stdio
    python -m app.mcp_server --transport http --port 8765      # token in the Authorization header

It never opens the database: it calls the backend at MCP_BACKEND_URL (default http://localhost:8000/api/v1).
"""

from __future__ import annotations

import argparse
import asyncio

from app.core.config import get_settings
from app.mcp_server.backend_client import BackendClient
from app.mcp_server.server import build_server


async def _run(args: argparse.Namespace) -> None:
    settings = get_settings()
    backend = BackendClient(
        base_url=settings.MCP_BACKEND_URL, timeout_seconds=settings.MCP_TIMEOUT_SECONDS
    )
    server = build_server(backend, max_rows=settings.MCP_MAX_ROWS_TO_LLM)
    try:
        if args.transport == "stdio":
            from mcp.server.stdio import stdio_server

            async with stdio_server() as (read, write):
                await server.run(read, write, server.create_initialization_options())
        else:
            import uvicorn

            app = server.streamable_http_app(host=args.host)
            config = uvicorn.Config(app, host=args.host, port=args.port, log_level="warning")
            await uvicorn.Server(config).serve()
    finally:
        await backend.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transport", choices=("stdio", "http"), default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    asyncio.run(_run(parser.parse_args()))


if __name__ == "__main__":
    main()
