# DEPENDENCIES.md

**Status:** Phase 1 — packages used so far are **pinned and installed** (see next table, from `backend/uv.lock`). The remaining tables are still candidates for later phases.
**How versions were obtained:** `pip index versions <pkg>` on 19 Dec 2026 (latest on PyPI). This is **not** the same as reading the official docs; rule A3-8 requires doc review before using the MCP and Gemini SDKs. Those two are flagged below.
**Pinning rule:** exact versions go into the lockfile at Phase 1; this file is updated with the real, installed, tested versions then.

## Pinned and installed in Phase 1 (`backend/pyproject.toml` + `backend/uv.lock`, Python 3.12.11)

| Runtime | Version | | Dev | Version |
|---|---|---|---|---|
| fastapi | 0.162.5 | | pytest | 9.2.0 |
| starlette (transitive) | 1.11.1 | | pytest-asyncio | 1.5.0 |
| uvicorn | 0.54.0 | | pytest-cov | 7.1.0 |
| pydantic | 2.14.4 | | httpx2 (Starlette test client) | 2.14.0 |
| pydantic-settings | 2.15.0 | | ruff | 0.17.8 |
| sqlalchemy[asyncio] | 2.0.59 | | mypy | 2.5.0 |
| asyncpg | 0.32.0 | | import-linter | 2.15 |
| structlog | 26.1.0 | | bandit | 1.9.4 |
| alembic (Phase 2) | 1.20.1 | | | |
| argon2-cffi (Phase 2, seed hashing) | 25.1.0 | | | |
| PyJWT (Phase 3) | 2.15.1 | | | |
| pyotp (Phase 3) | 2.12.5 | | | |
| cryptography (Phase 3, Fernet for MFA secret) | 51.0.1 | | | |
| mako, markupsafe (transitive) | 1.4.3, 3.0.4 | | | |
| httpx | 0.29.0 | | pip-audit | 2.10.1 |

Tools outside Python: uv 0.8.10, make 4.4.1, gitleaks 8.30.1, Docker 29.9.3, image `postgres:17-alpine`, `python:3.12-slim`, `nginx:1.27-alpine` (placeholder frontend).

## Runtime and tooling on this machine

| Item | Found | Needed | Note |
|---|---|---|---|
| Python (default) | 3.10.8 | 3.12+ | venv built with `uv venv --python 3.12` (3.12.11) — D-15 |
| Node | v24.22.1 | current LTS+ for Vite | OK |
| Docker CLI | 29.9.3 | any current | daemon was stopped; Docker Desktop started in Phase 1 (D-17) |
| git | 2.47.1 | any | `git init` done in Phase 1, nothing committed |

## Backend candidates

| Package | Latest seen | Purpose | Doc review needed? |
|---|---|---|---|
| fastapi | 0.162.5 | web framework (lifespan, deps) | Phase 1 |
| uvicorn | 0.54.0 | ASGI server | — |
| pydantic | 2.14.4 | validation | — |
| pydantic-settings | 2.15.0 | env config | — |
| sqlalchemy | 2.0.59 | async ORM/Core | Phase 1–2 |
| asyncpg | 0.32.0 | Postgres driver | — |
| alembic | 1.20.1 | migrations (async env) | Phase 2 |
| argon2-cffi | 25.1.0 | Argon2id | Phase 3 |
| PyJWT | 2.15.1 | JWT (HS256 pinned; warns on short keys) | Phase 3 ✔ |
| pyotp | 2.12.5 | TOTP | Phase 3 ✔ |
| cryptography | 51.0.1 | Fernet encryption of the TOTP secret | Phase 3 ✔ |
| structlog | 26.1.0 | logging | Phase 1 |
| httpx | 0.29.0 | backend client / tests | Phase 6 |
| slowapi | — | **not used**: small in-process sliding-window limiter instead (`core/ratelimit.py`, no extra dependency, per-user keys) | Phase 3 |
| XlsxWriter | 3.3.7 | XLSX write | Phase 8 |
| openpyxl | 3.1.5 | XLSX verify (tests) | Phase 8 |

## AI / MCP candidates — **must read official docs first**

| Package | Latest seen | Risk |
|---|---|---|
| mcp | **2.4.0 (pinned, Phase 6)** | Docs read 19 Dec 2026 (py.sdk.modelcontextprotocol.io: server, context, ASGI, migration) and every unverified point confirmed by experiment against the installed package. See "MCP SDK 2.4.0 APIs used" below. (D-18, D-45) |
| google-genai | **2.33.0** | Read official docs for function calling, streaming, context caching and the **current model names** in Phase 7. (D-19) |

## Quality tooling candidates

| Package | Latest seen |
|---|---|
| pytest | 9.2.0 |
| pytest-asyncio | 1.5.0 |
| pytest-cov | (check at Phase 1) |
| testcontainers | 4.15.0 |
| ruff | 0.17.8 |
| mypy | 2.5.0 |
| import-linter | 2.15 |
| bandit | 1.9.4 |
| pip-audit | 2.10.1 |
| gitleaks | (binary; install at Phase 1) |

## Frontend (Phase 9, not checked yet)
React, TypeScript, Vite, TanStack Query, React Router, `@tanstack/react-virtual`, Vitest, Testing Library, Playwright, axe — versions to be checked with `npm view` at Phase 9.

## Database
PostgreSQL current stable with `pg_trgm` and `citext` (Docker image tag to be chosen and pinned at Phase 1).
| tzdata | 2026.6 | IANA timezone data (Asia/Kolkata) for zoneinfo on Windows/slim images | Phase 4 |
| google-genai | 2.33.0 | Official Google Gen AI SDK (Gemini adapter, `app/agent/providers/gemini.py`) | Phase 7 |
| mcp | 2.4.0 | Official MCP Python SDK (also installs `mcp-types`, `sse-starlette`, `python-multipart`, `pywin32` on Windows) | Phase 6 |

## google-genai 2.33.0 APIs used (verified Phase 7 by introspecting the installed package; NOT run live)

| Need | API used | Note |
|---|---|---|
| Client / streaming | `genai.Client(api_key=...)`, `client.aio.models.generate_content_stream(model, contents, config)` | async iterator of chunks |
| Tools | `types.FunctionDeclaration(parameters_json_schema=...)`, `types.Tool(function_declarations=[...])` | our Pydantic JSON schema |
| No SDK-side tool execution | `types.AutomaticFunctionCallingConfig(disable=True)` | only the orchestrator runs tools (INV-5) |
| Timeout | `types.HttpOptions(timeout=<ms>)` | milliseconds |
| Tool results | `types.Part.from_function_response(...)` in `Content(role="tool")` | |
| Errors | `google.genai.errors.APIError` (`ClientError`, `ServerError`) | mapped to `ProviderError.kind` |
| **Unverified** | model names (D-19), real streaming/function-call behaviour, thought-signature round trip | needs a key: `make test-llm` |

## MCP SDK 2.4.0 APIs used (verified Phase 6)

| Need | API actually used | How verified |
|---|---|---|
| Server | `from mcp.server import Server, ServerRequestContext`; handlers are constructor kwargs `on_list_tools`, `on_call_tool` (low-level; `MCPServer`/`FastMCP` not used, see D-45) | `inspect.signature`, tests |
| Types | `from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool, ...` (snake_case fields: `input_schema`, `structured_content`, `is_error`) | tests |
| Per-call identity, in-process | `Client.call_tool(name, args, meta={...})` / `Client.list_tools(meta=...)`; arrives as `ctx.meta` (custom keys survive) | experiment, `tests/mcp` |
| Per-call identity, HTTP | `ctx.request.headers["authorization"]` | live smoke test (teacher token -> 10 tools, anonymous -> 0 tools) |
| In-process client | `from mcp import Client; Client(server, validate_tool_results=False)` (`create_connected_server_and_client_session` is removed) | tests |
| Why `validate_tool_results=False` | otherwise the client re-lists tools, without identity, on every call | observed log line |
| Streamable HTTP | `server.streamable_http_app(host=...)` served with uvicorn; stdio via `mcp.server.stdio.stdio_server` + `server.run(...)` | live smoke test for HTTP; stdio not exercised in tests |
| `extra=forbid` on tool inputs | **not** provided by the SDK: validated by our own Pydantic models (`ToolInput`, `extra="forbid"`) inside `on_call_tool` | tests `test_invalid_arguments_...` |
| Dynamic per-caller tool list | `on_list_tools` computes the list from the permissions the backend reports for the token | tests |

## Reporting libraries (Phase 8; pinned exactly in `backend/pyproject.toml`)

| Package | Version | Use | Notes |
|---|---|---|---|
| xlsxwriter | 3.3.7 | writes .xlsx (D-09) | `constant_memory` streaming; ships no type stubs, so mypy has `ignore_missing_imports` for it only |
| openpyxl | 3.1.5 | reads/verifies files in `verify_workbook` and tests | `read_only` mode in the verifier; refuses files without an `.xlsx` suffix, hence `tmp-<key>.xlsx` temp names |
| types-openpyxl (dev) | 3.1.5.20261216 | stubs for mypy strict | dev only |

pandas is deliberately **not** used (D-09): rows stream from the database in chunks of `REPORT_CHUNK_ROWS`.

## Frontend (Phase 9; `frontend/pyproject.toml` + `frontend/uv.lock`, separate virtualenv)

| Package | Version | Use |
|---|---|---|
| streamlit | 1.65.0 | the UI (ADR D-27); `streamlit.testing.v1.AppTest` for tests |
| httpx | 0.29.0 | API client incl. SSE streaming |
| pytest 9.2.0, ruff 0.17.8, mypy 2.5.0, pytest-cov 7.1.0 | | quality gates (mypy strict) |
| playwright | 1.66.1 | real-browser tests (Chromium headless shell 161, installed with `playwright install chromium`) |
| axe-playwright-python | 0.1.10 | accessibility scan (bundles axe-core) |

The frontend imports nothing from the backend package and never sees `DATABASE_URL` (a test greps for it).

