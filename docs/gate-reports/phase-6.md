# PHASE 6 GATE REPORT — MCP server

## 1. Implemented
- `backend/app/mcp_server/`: `BackendClient` (ASGI in-process or HTTP, token per call, hard 10 s deadline, GET-only single retry), low-level MCP `Server` with role-filtered `list_tools` and validated `call_tool`, 15 tools, standard envelope with row/size caps, structured safe errors, `McpGateway` (one persistent in-process session), standalone `python -m app.mcp_server` (stdio and streamable HTTP).
- Backend addition: `GET /invoices?invoice_number=` (exact lookup needed by `prepare_record_payment`); settings `MCP_BACKEND_URL`, `MCP_TIMEOUT_SECONDS`.
- Docs: `docs/MCP.md`, D-45/D-46, MCP API table in `docs/DEPENDENCIES.md`.

## 2. Files
New: `app/mcp_server/{backend_client,envelope,errors,gateway,server,__main__}.py`, `app/mcp_server/tools/{__init__,base,read,write}.py`, `tests/mcp/{conftest,test_tools,test_resilience_and_static}.py`, `docs/MCP.md`. Modified: `core/config.py`, `repositories/fees.py`, `services/fees.py`, `api/v1/core.py`, `pyproject.toml` (mcp pin, E501 ignore for tool descriptions), docs.

## 3. Commands and real output (trimmed)
```
make check -> exit 0: ruff clean, mypy clean (70 files), 633 passed, 6 skipped (perf), coverage 95%,
              import-linter: INV-4 MCP server never touches the database layer KEPT
make audit -> exit 0: pip-audit no known vulnerabilities; bandit clean; gitleaks no leaks
live smoke -> backend on :18000 + `python -m app.mcp_server --transport http --port 18765`:
              teacher token -> 10 tools, list_classes ok (30 classes); no token -> 0 tools and UNAUTHENTICATED.
              Both processes were started by me and stopped afterwards.
```

## 4. Acceptance IDs
| ID | Status | Evidence |
|---|---|---|
| MCP-01 | PASS | mcp 2.4.0 pinned; docs + experiments recorded |
| MCP-02 | NOT IMPLEMENTED (partial) | 15 of 17 K4 tools; `create_report`, `get_report_status` need Phase 8 |
| MCP-03 | PASS | import-linter + 3 AST/name tests |
| MCP-04 | PASS | schema test + token-decides-actor test + live HTTP smoke |
| MCP-05 | PASS | role lists 15/14/11/10; hidden calls denied by backend |
| MCP-06 | PASS | 28 invalid-argument cases, no backend call |
| MCP-07 | PASS | 5 leak-containment tests |
| MCP-08 | PASS | timeout, retry rule, single session |
| MCP-09 | PASS | DB unchanged before confirm; no confirm tool |
| MCP-10 | PASS | caps enforced and configurable |
| RBAC re-run via MCP | PASS (RBAC-03 already PASS; RBAC-09 stays NOT RUN for reports) | `tests/mcp/test_tools.py` |

## 5. Security checks
INV-1/INV-4 (no DB, shell, file, URL, process spawning; AST test), INV-2 (backend refuses hidden-tool calls), INV-3 (no identity params; unknown fields rejected; identity only from token), INV-5 (prepare-only, counts unchanged), INV-6 (caps), INV-7 (`data_notice`, text clipped; real prompt-injection handling is Phase 7), INV-9 (backend 5xx text never forwarded; correlation id only).

## 6. Performance
Not a Phase 6 gate. Note: each tool call costs one extra `/auth/me` request to derive permissions (in-process, cached actor lookup). Phase 7 will measure end-to-end (PERF-05/06/10).

## 7. Known gaps / assumptions
- Two K4 tools deferred (above).
- Stdio transport is implemented but not exercised by an automated test; HTTP was smoke-tested by hand, in-process is fully tested.
- The SDK does not provide `extra=forbid` for tool args, so we validate ourselves (D-45). A tool-list change notification is not sent when a user's role changes mid-session (token-based lists are recomputed per `list_tools`).
- Each call re-checks identity via `/auth/me` (small overhead, deliberate: role changes apply immediately).
- Tools accept `class`/`admission_number`/`invoice_number` in addition to K4's ids (D-45).

## 8. Why-this notes
1. Own validation instead of SDK type-hint schemas: the guarantee "unknown fields are rejected" is a security claim, so we test it directly.
2. Visibility from the backend's permissions: one permission matrix, never a second copy that can drift.
3. A gateway task owns the session: avoids a real anyio bug (cancel scope exited from another task) that would otherwise appear in the app lifespan.

## 9. Recommended next phase
Phase 7 — LLM provider, orchestrator, SSE chat.
