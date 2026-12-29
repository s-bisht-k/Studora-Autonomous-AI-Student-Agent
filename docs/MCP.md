# MCP server — setup and contract

The MCP server (`backend/app/mcp_server/`) is a thin, role-filtered adapter over the backend REST API. It never imports the database layer (INV-4, enforced by import-linter and an AST test).

## Modes
| Mode | When | How |
|---|---|---|
| In-process (default, `MCP_BACKEND_MODE=inprocess`) | the chat agent (Phase 7) | `BackendClient(asgi_app=app)` + `McpGateway`: one persistent MCP session, token passed per call in request meta |
| Standalone HTTP | external MCP clients | `python -m app.mcp_server --transport http --port 8765`; send `Authorization: Bearer <access token>`; needs `MCP_BACKEND_URL` (default `http://localhost:8000/api/v1`) |
| Standalone stdio | local MCP clients | `MCP_ACCESS_TOKEN=<access token> python -m app.mcp_server --transport stdio` |

Access tokens are the same 15-minute JWTs the API issues (`POST /api/v1/auth/login`). The server does not log in on anyone's behalf.

## Tools (all 17 in K4; `create_report` and `get_report_status` were added in Phase 8)
Read: `list_classes`, `search_students`, `get_student_details`, `find_students`, `get_attendance`, `get_attendance_summary`, `get_fee_details`, `get_pending_fees`, `get_collection_summary`, `get_parent_details` (audited), `get_school_summary`, `get_class_summary`, `get_result_page`.
Reports (status only, never rows): `create_report`, `get_report_status`.
Prepare-only writes: `prepare_mark_attendance`, `prepare_record_payment` (create a pending action; **there is no confirm tool**).

Visibility per role (from the backend permission matrix): SUPER_ADMIN 17; SCHOOL_ADMIN 16 (no payment recording unless enabled); ACCOUNTANT 13; TEACHER 12 (computed from `ROLE_PERMISSIONS` and the tool registry on 2026-12-20).

## Output envelope
`{ok, summary, counts, preview[], result_set_id?, definitions_applied, warnings[], next_step_hint?, data_notice}` — preview rows never exceed `MCP_MAX_ROWS_TO_LLM` (default 25), strings are clipped to 200 chars. Errors: `{ok:false, error:{code, message, retryable, correlation_id?}}`.

## Guarantees and where they are tested (`backend/tests/mcp/`)
| Guarantee | Test |
|---|---|
| Tool set = K4 (15 now) | `test_tool_set_equals_k4_for_super_admin` |
| Role-filtered list; hidden tool still denied by backend | `test_tool_list_is_filtered_by_role`, `test_hidden_tool_called_anyway_is_denied_by_the_backend` |
| No identity/free-form inputs; `extra=forbid` | `test_no_tool_accepts_identity_or_free_form_inputs`, `test_invalid_arguments_are_rejected_before_any_backend_call` |
| Token forwarded on every backend call | `test_every_backend_call_carries_the_callers_token_and_a_correlation_id` |
| No DB/shell imports | `test_mcp_package_has_no_database_or_dangerous_imports` |
| Safe errors, timeouts, one retry for GET only, reuse | `test_resilience_and_static.py` |
| Prepare does not write | `test_prepare_*_changes_nothing_until_*` |
