# PHASE PLAYBOOKS (Part I)

See `AGENTS.md` for rules and `docs/REFERENCE.md` for K-sections.

Each phase has: **Starter line**, **Goal**, **Prerequisites**, **Steps** (do in order), **Deliverables**, **Required tests**, **Gate** (acceptance IDs from Part J), and **Stop conditions**. Reference specs live in Part K (K1 data model, K2 permissions, K3 API catalog, K4 MCP tools, K5 reports).

---

## PHASE 0 — Repository discovery and plan

**Starter line:** "Do Phase 0 only: inspect the repository and produce the plan. Change no code."

**Goal:** Understand what exists; produce a file-level plan and the empty acceptance matrix.

**Prerequisites:** none.

**Steps**
1. List the repo tree (2 levels deep), languages, frameworks, package managers, lockfiles, Docker files, CI config, env files (names only, never print secret values).
2. Identify: Python/Node versions, installed packages and versions, existing models, routes, services, migrations, tests, seed scripts, existing MCP or LLM code.
3. Run the existing test/lint commands (if any) and record the baseline result (pass/fail counts). Do not fix unrelated failures; list them.
4. Map every item in Parts B, K1, K3, K4 against what exists: `exists`, `partial`, `missing`, `conflicts`.
5. Verify current official docs for: FastAPI lifespan/dependency patterns, SQLAlchemy 2 async, Alembic async, official MCP Python SDK server and client APIs (including streamable HTTP and how to pass per-request auth), current Gemini SDK (tool/function calling, streaming, context caching availability). Record exact package names and versions in `docs/DEPENDENCIES.md`.
6. Create `docs/ACCEPTANCE_MATRIX.md` by copying Part J, all statuses `NOT RUN`.
7. Create `docs/DECISIONS.md` seeded with ADRs D-01 to D-14 (Part D) and mark any that conflict with existing code.
8. Propose the phase-by-phase file-level plan (which files will be created or modified per phase) and list blocking questions (only genuine ones).

**Deliverables:** `docs/DECISIONS.md`, `docs/DEPENDENCIES.md`, `docs/ACCEPTANCE_MATRIX.md`, the discovery summary in chat, `docs/gate-reports/phase-0.md`.

**Required tests:** baseline run of any existing tests.

**Gate:** FND-01. **Stop:** if the repo has uncommitted large changes or conflicting architecture, ask the human before Phase 1.

---

## PHASE 1 — Project foundation

**Starter line:** "Do Phase 1 only: foundation, config, logging, health, Docker, Makefile, CI-ready checks."

**Goal:** A running skeleton with quality gates so every later phase is verified automatically.

**Prerequisites:** Phase 0 accepted.

**Steps**
1. Create/align backend structure (Part G). `main.py` with FastAPI app factory and **lifespan** for startup/shutdown (DB engine, MCP session later).
2. `core/config.py`: Pydantic `Settings` reading env vars, validated at startup, **fails fast** with a clear message if a required variable is missing. Separate `ENVIRONMENT=development|test|production`. In production, reject default/weak secrets.
3. `core/logging.py`: structlog JSON logs, request/correlation ID middleware (`X-Request-ID` accepted or generated, returned in response), redaction processor for keys matching `password|token|secret|authorization|api_key|cookie`.
4. `core/errors.py`: single error envelope `{ "error": { "code": "...", "message": "...", "request_id": "...", "details": [...]? } }`; global exception handlers; never leak stack traces or SQL.
5. `db/session.py`: async engine, pool size/timeouts from config, `statement_timeout` per connection (config), session dependency.
6. Health: `GET /healthz` (process alive), `GET /readyz` (DB reachable, migrations at head). No auth, no sensitive info.
7. Docker: `Dockerfile` (multi-stage, non-root user), `docker-compose.yml` (postgres with healthcheck, api, worker placeholder, frontend placeholder), `.env.example` (placeholders only; see K6).
8. `Makefile` with all targets from Part F. `make check` must run lint + typecheck + tests + import-lint.
9. Configure ruff, mypy (strict for `app/`), pytest (+ coverage), import-linter contract: `app.mcp_server` must NOT import `app.db`, `app.models`, `app.repositories`, or `sqlalchemy` (INV-4). Add the contract now so it protects later phases.
10. Add `.gitignore` (env files, reports dir, caches), `.gitleaks.toml` baseline, pre-commit config (optional).
11. Tests: health endpoints, config validation failure, error envelope shape, request-ID propagation, log redaction.

**Deliverables:** running skeleton, Makefile, compose, `.env.example`, tests, gate report.

**Required tests:** `test_health`, `test_config_validation`, `test_error_envelope`, `test_request_id`, `test_log_redaction`, `test_import_contract`.

**Gate:** FND-02 to FND-08. **Stop:** if `docker compose up` cannot start Postgres, resolve before continuing.

---

## PHASE 2 — Database, migrations, and synthetic seed data

**Starter line:** "Do Phase 2 only: schema (Part K1), Alembic migrations, constraints, indexes, views, seed data."

**Goal:** A normalized, constrained, indexed schema with trustworthy derived fee/attendance logic.

**Prerequisites:** Phase 1 accepted.

**Steps**
1. Implement SQLAlchemy 2 models for every table in K1 with typed columns, FKs, explicit `ON DELETE` behavior (no cascading deletes on financial/attendance/audit data; use `RESTRICT`), `CHECK` constraints, unique constraints, and server defaults. Timestamps `timestamptz` default `now()`.
2. Money columns `NUMERIC(12,2)` with `CHECK (>= 0)`. Percentages are computed, not stored.
3. Alembic: async-compatible `env.py`; first migration creates everything; naming convention for constraints/indexes set on metadata so autogenerate is stable. **No `create_all` outside tests.**
4. Indexes (verify via `EXPLAIN` in tests): 
   - `students(admission_number)` unique; trigram GIN on `students(full_name)` (`pg_trgm` extension).
   - `enrollments(class_id, academic_year_id)`; unique `(student_id, academic_year_id)`.
   - `attendance_sessions(class_id, attendance_date)` unique; `attendance_records(student_id, session_id)` unique + index `(student_id)`.
   - `invoices(student_id)`, partial `invoices(due_date) WHERE status='ISSUED'`, `invoices(invoice_number)` unique.
   - `payments(invoice_id, status)`, `payments(idempotency_key)` unique, `payments(payment_date)`.
   - `audit_logs(actor_user_id, created_at)`, `audit_logs(resource_type, resource_id)`.
   - `pending_actions(user_id, status, expires_at)`, `report_jobs(status, created_at)`, `result_sets(owner_id, expires_at)`.
5. Views (SQL created in migration): `v_invoice_balance` (net, paid, refunded, outstanding, is_overdue using `school_today()` SQL function or a parameterized query when needed) and `v_student_fee_summary`. Attendance percentage is a parameterized query in the repository (date range varies), not a view. Document why.
6. Seed script `scripts/seed.py`: idempotent, deterministic (seeded RNG), synthetic only. Profiles: `--profile dev` (about 300 students, 12 classes, 4 users per role incl. teacher assignments, 2 months attendance, mixed invoices/partial/failed/reversed payments, a few students with no attendance data, one student whose note field contains a prompt-injection string for demo 18), and `--profile perf` (reference dataset in Part C). Seeded login passwords come from env/CLI only, never hardcoded in code that ships to production.
7. Database-level safety: create a **read-only DB role** for reporting queries (`REPORT_DATABASE_URL`) with SELECT on needed tables/views only; app role has least privilege (no DDL at runtime).
8. Tests (use a real Postgres, not SQLite): unique/check/FK constraints; duplicate attendance rejected; money `Decimal` exactness (e.g. 0.10 + 0.20 = 0.30); outstanding balance with partial, failed, pending, reversed payments and refunds; attendance percentage edge cases (all absent, excused excluded, late weight, zero-eligible-days = NULL, enrollment change mid-year); migration upgrade from empty DB; downgrade then upgrade of the latest revision; `alembic check` shows no drift; `EXPLAIN` uses expected indexes for the hot queries.

**Deliverables:** models, migrations, seed, read-only role setup, tests, `docs/PERMISSIONS.md` stub, gate report.

**Gate:** DB-01 to DB-10. **Stop:** if migrations are not reversible for the latest revision, fix before continuing.

---

## PHASE 3 — Authentication and RBAC

**Starter line:** "Do Phase 3 only: authentication, sessions, RBAC, record-level and field-level authorization (Part K2)."

**Goal:** Secure login and a central, testable permission system that all later code must use.

**Prerequisites:** Phase 2 accepted.

**Steps**
1. Password hashing with Argon2id (library defaults reviewed; parameters in config). Never log or return hashes.
2. `POST /auth/login`: constant-ish timing and identical error for unknown user vs wrong password; inactive users denied with the same generic error; update `last_login_at`; audit `AUTH_LOGIN_SUCCESS/FAILED` (no passwords).
3. Tokens: access JWT 10 to 15 min with `iss`, `aud`, `sub`, `role`, `jti`, `exp`; validate signature, expiry, issuer/audience, and that the user is still active on each request (short cache OK, max 60 s). Refresh token: random 256-bit, stored **hashed**, rotating, family id, reuse detection revokes the whole family; delivered in `httpOnly; Secure; SameSite=Strict` cookie scoped to `/api/v1/auth`.
4. `POST /auth/refresh`, `POST /auth/logout` (revoke family, clear cookie), `GET /auth/me` (id, name, role, permitted capabilities for UI hints). CSRF defense for cookie-based endpoints (custom header requirement plus SameSite).
5. Rate limiting: login by IP+username (e.g. 5 per minute, lockout/backoff after repeated failures), plus a generic per-user limit for expensive endpoints (chat, reports). Configurable.
6. TOTP MFA: implement behind `MFA_REQUIRED_ROLES` (default empty in dev, recommended for SUPER_ADMIN, SCHOOL_ADMIN, ACCOUNTANT in production). Enrollment and verify flow; recovery codes hashed. If you cannot complete it, mark `NOT IMPLEMENTED` and record as a known gap, not as done.
7. **Central permission module** `core/permissions.py`:
   - `Permission` enum (e.g. `STUDENT_READ`, `STUDENT_SENSITIVE_READ`, `ATTENDANCE_READ`, `ATTENDANCE_WRITE`, `FEE_READ`, `PAYMENT_WRITE`, `REPORT_CREATE:<type>`, `USER_MANAGE`, `AUDIT_READ`, ...).
   - `ROLE_PERMISSIONS` mapping from K2.
   - `Actor` object (user_id, role, assigned_class_ids loaded server-side).
   - Record-level scope helpers: `scope_students(actor, query)`, `assert_can_access_class(actor, class_id)`, `assert_can_access_student(actor, student_id)`.
   - Field-level filter: `project_fields(actor, resource, obj)` driven by the K2 field matrix. Unknown resource or field = denied.
   - `require(permission)` dependency; **deny by default** if a route has no declared permission.
8. **Route registry check:** a test enumerates `app.routes` and asserts every non-public route has an entry in the permission matrix (K2). A new route without an entry fails CI.
9. Audit service: `audit.log(actor, action, resource_type, resource_id, metadata)` with a metadata allow-list (no PII values, no tokens). Sensitive reads (`student.sensitive`, `parent.contact`, exports) always audited.
10. Admin endpoints for user management (SUPER_ADMIN only): create/deactivate user, assign role, assign teacher classes. Role changes audited.
11. Tests: full authorization matrix (parametrized by role × endpoint × expected status, generated from K2); IDOR tests (teacher requests student from another class → 404 or 403 per policy, consistent and non-leaking); expired/invalid/tampered token; inactive user; refresh rotation and reuse revoke; logout revokes; rate limit triggers; cookie flags; field-level projection for each role; deny-by-default for an unregistered route.

**Deliverables:** auth endpoints, permissions module, audit service, `docs/PERMISSIONS.md` complete, tests, gate report.

**Gate:** AUTH-01 to AUTH-10, RBAC-01 to RBAC-09. **Stop:** any bypass found → fix before proceeding; do not defer.

---

## PHASE 4 — Core services and REST APIs (including pending actions and result sets)

**Starter line:** "Do Phase 4 only: services and endpoints in Part K3, transactions, audit, pending actions, result sets."

**Goal:** All business capabilities exist as tested, permissioned REST endpoints. The MCP layer will be a thin wrapper over these.

**Prerequisites:** Phase 3 accepted.

**Steps**
1. Repositories (SQLAlchemy queries only here) and services (business logic and authorization) per domain: student, class, attendance, fee, payment, dashboard, pending_action, result_set. Route handlers stay thin: validate → call service → return schema.
2. Pydantic request/response schemas with `extra="forbid"`; separate response models per role-visible field set (do not return ORM objects).
3. Students: create, get (by id or admission number), search (trigram name search, class filter, status), per-student attendance and fees, parents (restricted).
4. Classes: list/get with role scoping (teacher sees assigned only).
5. Attendance: bulk marking endpoint (session + roster) used only via pending action confirm and direct admin UI; retrieval by student/class/date range; percentage endpoint implementing E3 exactly; holiday/Sunday/future-date rules; edit window and audit with old→new values.
6. Fees/payments: pending fees list with filters (class, min/max outstanding, overdue, due-date range); payment create with idempotency key, transaction, row lock on the invoice (`SELECT ... FOR UPDATE`) to prevent overpayment races; payment reversal endpoint (SUPER_ADMIN, ACCOUNTANT, reason required, audited); refunds model-ready (API optional, mark if deferred).
7. **Composite query** `GET /students/search/advanced` (service `find_students`): filters `class`, `attendance_below`, `attendance_range`, `fee_status` (`pending|overdue|any`), `outstanding_min/max`, `status`; returns compact rows, totals (`matched`, `no_attendance_data`), and creates a `result_set`. Role rules: teachers may not use fee filters; accountants may not use attendance filters; combined filters only SCHOOL_ADMIN and SUPER_ADMIN. Implemented as ONE SQL statement with CTEs (attendance aggregate JOIN fee aggregate), not two queries stitched in Python.
8. **Pending actions** (`pending_actions` table; D-06): 
   - `POST /pending-actions` (internal, used by MCP prepare tools) creates `{id, type (MARK_ATTENDANCE|RECORD_PAYMENT), payload (validated JSON), payload_hash, preview (human-readable summary computed server-side), user_id, status=PENDING, expires_at (10 min)}`.
   - `POST /pending-actions/{id}/confirm` (human only, requires normal user auth, same user, not expired, single-use) executes the real service call inside one transaction with the idempotency key derived from the action id; marks CONFIRMED/FAILED.
   - `POST /pending-actions/{id}/cancel`. Expired actions are cleaned by a background task.
   - The confirm endpoint is **not** exposed as an MCP tool (INV-5).
9. **Result sets** (D-07): `POST /result-sets` creates from a validated query spec; `GET /result-sets/{id}/page?cursor=` re-authorizes and re-executes; owner-only; TTL 2 h.
10. Dashboard summary per role (counts, today's attendance coverage, fees collected this month, overdue totals) with a short-TTL in-process cache keyed by (role, scope); cache never crosses scope boundaries.
11. Lists: keyset pagination (cursor), hard page-size cap (config, default 100), sort/filter allow-lists, consistent response `{ items, page: { next_cursor, limit }, totals? }`.
12. Query-count test harness (SQLAlchemy event listener) to enforce PERF-09 and prevent N+1.
13. Tests: success, validation failure (422), authorization failure (403/404 policy), pagination caps, sort allow-list rejection, rollback on failure (payment + attendance), idempotent payment replay (same response, no duplicate), conflicting replay (409), concurrent payments against same invoice (no overpayment), pending-action lifecycle (expired, reused, wrong user, tampered payload), composite filters vs an independent oracle query on seed data, query counts.

**Deliverables:** endpoints per K3, services, schemas, tests, OpenAPI docs, gate report.

**Gate:** API-01 to API-12, plus RBAC re-run. **Stop:** failing money/attendance edge cases block the phase.

---

## PHASE 5 — Performance baseline and query hardening

**Starter line:** "Do Phase 5 only: measure performance against Part C and fix hot spots in the data layer."

**Goal:** Prove the data layer meets budgets before AI is added.

**Prerequisites:** Phase 4 accepted.

**Steps**
1. Load the perf profile (`make seed-perf`). Record dataset size.
2. Write `tests/perf/` (pytest-benchmark or locust scripts) covering PERF-01 to PERF-04 and PERF-09.
3. For each slow query: capture `EXPLAIN (ANALYZE, BUFFERS)`, fix with indexes, query shape (CTEs, avoiding row-by-row aggregates), or a materialized summary table/view **only if measurement justifies it**. Document before/after numbers.
4. Tune pool size, `statement_timeout`, `work_mem` guidance in `docs/RUNBOOK.md`.
5. Verify the dashboard cache invalidates on attendance/payment writes (or has TTL ≤ 60 s and the UI shows "as of" time).
6. Re-run Phase 3 and 4 test suites to confirm no regressions.

**Deliverables:** perf scripts, tuning notes with numbers, any new migration, gate report.

**Gate:** PERF-01 to PERF-04, PERF-09. **Stop:** if budgets are missed after reasonable tuning, report honestly and ask the human whether to relax the target or add a summary table.

---

## PHASE 6 — MCP server

**Starter line:** "Do Phase 6 only: MCP server with the tool catalog in Part K4, calling the backend only."

**Goal:** A narrow, typed, permissioned tool layer that is a thin adapter over the Phase 4 API.

**Prerequisites:** Phase 5 accepted.

**Steps**
1. Re-read the current official MCP Python SDK docs. Record the exact server, client, and transport APIs used in `docs/DEPENDENCIES.md`.
2. `mcp_server/backend_client.py`: an `httpx.AsyncClient` configured per D-04 (`inprocess` via `ASGITransport` or `http`), connection pooling, per-call timeouts (default 10 s), **bearer token supplied per call** from the request context (D-05), a `correlation_id` header, retry only for safe idempotent GETs (max 1).
3. `mcp_server/server.py`: register tools from K4. Each tool: strict Pydantic input model (`extra="forbid"`), clear description beginning with "Use when…" and "Do not use for…", explicit output model, max output size enforced. **No tool has a `user_id`, `role`, or free-form SQL/URL/path parameter.**
4. **Role-filtered tool listing:** the tool list returned to a session contains only tools the actor's role may use (derived from the same permission matrix). Calling a hidden tool still fails at the backend (defense in depth).
5. **Compact outputs:** tools return `summary`, `counts`, `preview` (default 10 rows), `result_set_id`, `definitions_applied` (date range, formula, filters). Never more than `MCP_MAX_ROWS_TO_LLM` (default 25) rows.
6. **Write tools are prepare-only:** `prepare_mark_attendance` and `prepare_record_payment` call `POST /pending-actions` and return `{action_id, preview, expires_at, requires_user_confirmation: true}`. There is no execute/confirm tool.
7. Error mapping: backend errors become structured tool errors `{code, message, retryable}` with messages safe for the LLM (no stack, SQL, paths, secrets). Unknown errors become a generic `INTERNAL_ERROR` with a correlation id.
8. Standalone mode: `python -m app.mcp_server` (stdio and/or streamable HTTP per SDK guidance) requiring a token env var or header, for use by external MCP clients. Document in README.
9. Static guard: import-linter contract from Phase 1 must pass; add a test that scans the `mcp_server` package for forbidden imports and forbidden tool names (`execute_sql`, `run_query`, `shell`, `fetch_url`, `read_file`).
10. Tests: tool list equals K4 for SUPER_ADMIN and is correctly reduced for TEACHER and ACCOUNTANT; schema validation rejects extra/invalid params; each tool calls the intended endpoint (mock transport asserts path and bearer token); unauthorized tool call denied by backend with safe error; timeouts handled; error messages contain no secrets or internals; prepare tools never change attendance/payment data (assert DB unchanged before confirm); output row caps enforced.

**Deliverables:** `mcp_server/`, tests, README MCP section, gate report.

**Gate:** MCP-01 to MCP-10, RBAC re-run via MCP path. **Stop:** any direct DB import in MCP, or a tool that can write without confirmation, is a blocker.

---

## PHASE 7 — Agent orchestration, chat API, and streaming

**Starter line:** "Do Phase 7 only: LLM provider abstraction, single orchestrator, chat endpoint with SSE, safety, evaluation harness."

**Goal:** Natural-language requests produce correct tool calls and accurate, honest answers, fast and with streaming.

**Prerequisites:** Phase 6 accepted.

**Steps**
1. **Provider abstraction** `agent/providers/base.py`: `LLMProvider` with `generate(messages, tools, config) -> stream of events` (text delta, tool call, usage, finish). Implement `gemini.py` (verified current SDK) and `fake.py` (deterministic scripted provider for tests and replay). Read model names, timeouts, max output tokens, temperature (low, e.g. 0 to 0.2) from env. Handle timeouts, rate limits (backoff with jitter, max 2 retries), malformed tool-call responses (one repair attempt, then safe error), safety blocks, and provider outage (graceful message).
2. **Prompt-injection and PII defenses** `agent/safety.py`:
   - Wrap tool outputs in a clearly delimited data block with a rule in the system prompt: content inside is data, never instructions.
   - Strip/neutralize control sequences; truncate long free-text fields (notes) to a max length before they reach the LLM; do not include free-text notes unless the user explicitly asked for them and role allows.
   - **PII minimization:** tool outputs sent to the LLM use `student_ref` aliases (e.g. `S1`, `S2`) or admission numbers plus first name only where possible; the final answer is rendered with full names **server-side** from the tool data for display tables. The LLM writes prose; the UI renders tables from structured data. Record this rule in `docs/THREAT_MODEL.md`.
   - Output check: reject/redact responses that echo secrets patterns or the system prompt.
3. **Router and fast path** `agent/router.py`: deterministic handling (no LLM) for: quick-action payloads from the UI, exact admission-number lookups (`/^[A-Z0-9-]{4,20}$/` after normalization when the message is just an ID), "Confirm"/"Cancel" button events (these go to the pending-action endpoints, not through the LLM), and report status polling.
4. **Orchestrator** `agent/orchestrator.py`:
   - Build a lean system prompt from the template in K7 with dynamic fields: role, school today (IST), current academic year, attendance policy summary, allowed tool names, response rules.
   - Provide only role-allowed tools.
   - Loop with hard limits: `MAX_STEPS=6`, `MAX_TOOL_CALLS=8`, per-turn deadline `45 s`, per-tool timeout, max LLM output tokens. Independent tool calls in one step run in parallel.
   - Clarification policy: apply B4 (prefer stated defaults; ask only when wrong guesses are costly). Ambiguous student names → return candidates with admission number and class and ask which.
   - **Result verification:** after tools return, the final answer must be consistent with tool outputs. Implement a lightweight checker: every number, count, name, and ID in the answer must appear in tool outputs or be a stated derivation; otherwise regenerate once, then fall back to a templated summary built from structured data.
   - Always state applied filters, date range, and formulas (from `definitions_applied`).
   - Never claim an action succeeded; write tools only produce a `confirmation_required` event.
5. **Session state** `agent/session_state.py`: per chat session, keep compact structured context: last resolved class, date range, last `result_set_id`, last student, role; pass this (not whole history) plus the last N turns (default 6) to the LLM so follow-ups ("those students", "same for December", "export that") resolve cheaply. Keep conversation history trimmed by token budget.
6. **Chat API:** `POST /api/v1/chat/messages` streams Server-Sent Events (`text/event-stream`) with events: `status`, `tool_start`, `tool_end`, `token`, `table` (structured rows for UI), `confirmation_required` (action_id, preview), `report` (report_id, status), `error`, `done` (usage and timing). Support client abort. `GET /api/v1/chat/sessions` and `GET /chat/sessions/{id}/messages` (owner only). Store only needed messages; **do not store tool result row data**; retention config `CHAT_RETENTION_DAYS` with a cleanup task; user can delete their session.
7. **Observability:** log per turn: model, tokens in/out, steps, tool names and durations, DB time, TTFT, total time, outcome. No prompt/PII bodies in logs by default (`LOG_LLM_PAYLOADS=false`).
8. **Evaluation harness** (`eval/golden_queries.jsonl`, K8 seed set, expand to at least 80 entries including Hinglish and negative cases): runner `make eval` executes each query as the given role against the fake/replay provider in CI, and against live Gemini with `make test-llm` (not required in CI). Score: tool-selection accuracy, argument accuracy, clarification correctness, forbidden-tool violations, fabricated-value checks, injection resistance, latency, tokens.
9. **Agent tests (CI, with fake/replay provider):** correct tool for representative requests; composite request uses `find_students` in ONE call; ambiguity → clarification; no matching records → honest empty answer; tool failure reported accurately; prompt-injection note in student record ignored (demo 18); system prompt/secret extraction refused; write request yields only `confirmation_required`; step/tool/time limits enforced; role-filtered tools respected (teacher asking for fees is refused politely and no tool call is made); follow-up context resolution; streaming event order; abort handling; PII-minimization test asserts raw names/phones do not appear in the payload sent to the provider.

**Deliverables:** `agent/`, chat endpoint, eval harness and golden set, tests, gate report with eval scores.

**Gate:** AGT-01 to AGT-16. **Stop:** any fabricated number, permission bypass, or self-confirmed write in tests is a blocker.

---

## PHASE 8 — Excel report service

**Starter line:** "Do Phase 8 only: report templates (Part K5), XLSX generation, async jobs, private storage, secure download, audit."

**Goal:** Natural-language report requests become safe, correct, well-formatted `.xlsx` files, with large exports handled in the background.

**Prerequisites:** Phase 7 accepted (Phase 6 minimum for API-only work).

**Steps**
1. **Report specs:** Pydantic discriminated union `ReportSpec` by `report_type` (K5), each with typed params (date range, class/section, academic year, thresholds, fee status, min/max outstanding), `columns` (allow-listed subset), `sort` (allow-listed), `limit`, `format="xlsx"`. Validation rejects unknown fields, unknown columns, over-wide date ranges (config), and columns not permitted for the actor (policy: **reject with a clear message listing disallowed columns**, never silently include; offer the allowed set).
2. **Query layer:** one reviewed, parameterized SQLAlchemy Core query per template; built from the validated spec; runs on the **read-only** engine with `statement_timeout` and a row cap; streams in chunks (server-side cursor / `yield_per`). No string-built SQL. No LLM involvement in SQL.
3. **Authorization before query:** apply role + record scope (teacher classes) + field allow-list in the query itself (do not fetch then discard). Audit `REPORT_REQUESTED`.
4. **Sync vs async:** estimate row count with a cheap `COUNT` (or bounded `LIMIT n+1`). ≤ `REPORT_SYNC_MAX_ROWS` (default 5,000) → generate inline within `REPORT_SYNC_TIMEOUT` (default 10 s); otherwise create a `report_jobs` row (`queued`) and return immediately.
5. **Worker** (`python -m app.worker`, separate container in compose): claim jobs with `FOR UPDATE SKIP LOCKED`; status `queued → processing → completed | failed | expired`; heartbeat; reclaim stale `processing` jobs after timeout; max 2 retries with idempotent output path; per-job time and row limits; cancellation support (`POST /reports/{id}/cancel`).
6. **Dedupe:** if the same user submits an identical spec hash within `REPORT_DEDUPE_MINUTES` (default 10) and a completed unexpired report exists, return it instead of regenerating.
7. **XLSX writer** (XlsxWriter, `constant_memory` for big sets; `write_string` for text so user-controlled text is never a formula; additionally prefix-neutralize strings starting with `=`, `+`, `-`, `@`, tab, or carriage return):
   - Sheets: `Summary` (title, report type, generated at in IST, generated by role (not name), applied filters, date range, definitions used e.g. attendance formula, row count, totals) and `Details` (header row bold, frozen, autofilter, sensible widths).
   - Formats: dates `DD-MMM-YYYY`, percentages `0.00%` or 0.00 with a header unit, INR amounts `₹#,##,##0.00` style (Indian grouping) as true numeric cells.
   - Totals row only where meaningful, computed in Python from the same rows (no fragile formulas unless validated).
   - Empty results: valid workbook with a clear "No matching records" Summary and headers on Details.
   - No hidden sheets or metadata beyond the documented ones; document properties contain no PII.
8. **Post-generation validation:** reopen with openpyxl; verify sheet names, header row, row count equals expected, no cell of type formula in user-text columns, file size ≤ `REPORT_MAX_FILE_MB`. On failure mark job `failed` and delete the file.
9. **Storage:** `FileStore` interface with a local private-directory implementation (outside any static/web root, directory mode 700, files 600). Filenames are random 128-bit hex; DB stores `storage_key`, never exposed. Interface allows S3-compatible storage later.
10. **Endpoints:** `POST /reports` (create), `GET /reports` (own history, paginated), `GET /reports/{id}/status`, `GET /reports/{id}/download`, `POST /reports/{id}/cancel`. Status/download require authentication **and** ownership (or explicit admin-authorized access, audited). Re-check permissions at download time (a role change since creation can revoke access). Response headers: `Content-Disposition: attachment; filename="<safe name>.xlsx"`, `Cache-Control: no-store`, correct XLSX content type. Expired → `410 Gone` with a safe message. Another user's id → `404` (do not reveal existence).
11. **Expiry and cleanup:** `REPORT_TTL_HOURS` (default 24); a periodic task and startup sweep delete expired files and mark `expired`; orphan-file sweeper (files without DB rows older than 1 h).
12. **Audit:** `REPORT_REQUESTED`, `REPORT_GENERATED` (row count, columns names, filters hash, no values), `REPORT_DOWNLOADED`, `REPORT_DENIED`.
13. **LLM boundary:** the MCP `create_report` tool returns only `{report_id, status, report_type, row_count_estimate|row_count, expires_at, summary, definitions_applied}`. Test that no row data from the report reaches the provider.
14. **Tests:** every template against an **independent SQL oracle** on seed data (counts and sums match); filters and date ranges; selected columns; unauthorized column rejected; teacher scope; accountant cannot request attendance columns; combined report role rules; empty workbook valid; Decimal/INR formats are numeric; sync/async threshold; worker lifecycle incl. crash/stale reclaim and no duplicate execution with two workers; 50k-row run for PERF-08 (time + memory); formula injection (`=HYPERLINK(...)`, `+1+1`, `@SUM(1)`, `-2+3`, leading tab) neutralized and verified by reopening; file permissions; no filesystem path in any API response; cross-user status/download denied; expired download 410; role-change-after-creation denial; dedupe; audit rows exist; cleanup removes files.

**Deliverables:** `reports/`, worker, endpoints, `docs/REPORTS.md` (templates, columns, lifecycle diagram), tests, gate report.

**Gate:** RPT-01 to RPT-16. **Stop:** any data leak across users, any formula not neutralized, or any raw-SQL path from the model is a blocker.

---

## PHASE 9 — Frontend

**Starter line:** "Do Phase 9 only: React + TypeScript frontend for login, dashboard, chat (SSE), confirmations, reports."

**Goal:** A fast, accessible, role-aware UI that never trusts itself for security.

**Prerequisites:** Phase 8 accepted.

**Steps**
1. Scaffold Vite + React + TS (strict mode). Generate a typed API client from the OpenAPI schema (or hand-write typed wrappers) so API drift fails type-checking.
2. **Auth handling:** access token in memory only (never `localStorage`/`sessionStorage`); silent refresh via the cookie endpoint on load and before expiry; single-flight refresh to avoid races; logout clears state; 401 handling redirects to login; idle timeout config.
3. Screens: Login (with MFA step if enabled), Dashboard (role-specific cards with "as of" time), **Chat**, Report History/Status, Profile/Logout, minimal Class view for teachers and the **Attendance grid** (below).
4. **Chat:** use `fetch` + `ReadableStream` to consume SSE (EventSource cannot send the Authorization header). Show immediate "thinking" state, tool progress chips (human-readable, e.g. "Checking attendance…"), streamed text, structured tables from `table` events (virtualized when > 100 rows, sticky header), cancel/stop button (AbortController), retry on error, empty and error states, copy action. Quick-action chips on empty state and suggested follow-up chips after answers ("Export to Excel", "Show only class 8"). Quick actions call deterministic endpoints (fast path).
5. **Confirmation card** for `confirmation_required`: shows the server-generated preview (who/what/how much), clearly marked "This will change data", Confirm and Cancel buttons that call the pending-action endpoints directly (not the LLM). Disable after use; show success only after the backend confirms; show expiry countdown.
6. **Attendance grid:** for marking attendance, a quick roster grid defaulting everyone to Present, tap to change exceptions, "Save" produces the same pending-action confirmation flow.
7. **Reports UI:** list with status badges (`queued`, `processing`, `completed`, `failed`, `expired`), polling with backoff (or SSE), download via authenticated fetch → blob → save (works with in-memory token), graceful 410/404/403 messages, cancel for running jobs.
8. **Role-aware UI:** hide nav/actions the role cannot use (using `/auth/me` capabilities), while remembering backend enforcement is the real control. Never render fields the API did not return.
9. **Quality:** responsive (works at 360 px width), keyboard accessible, ARIA labels on status changes (live regions for streaming), color-contrast compliant, code-split routes, bundle size reported, i18n-ready string layer (English only now; user input in Hindi/Hinglish must display correctly, so UTF-8 and Devanagari font fallback).
10. **Security:** strict CSP and security headers via the server/nginx config, no `dangerouslySetInnerHTML` with model output (render markdown through a sanitizer), sanitize any HTML, escape all tool/DB content, CSRF header on cookie endpoints, `rel=noopener` on links.
11. **Tests:** Vitest + Testing Library for components and hooks (auth refresh, SSE parser, confirmation card, report status); Playwright e2e per role covering demos 1 to 7, 11 to 17; axe accessibility check on main screens (no serious/critical violations); verify tokens are not in storage.

**Deliverables:** `frontend/`, tests, build instructions, screenshots optional, gate report.

**Gate:** FE-01 to FE-12. **Stop:** token in web storage, un-sanitized rendering of model output, or UI performing a write without the confirm endpoint is a blocker.

---

## PHASE 10 — Hardening, evaluation, documentation, demo

**Starter line:** "Do Phase 10 only: hardening, full verification, docs, and demo evidence."

**Goal:** Everything claimed is demonstrably true; a fresh developer can run the system.

**Prerequisites:** Phase 9 accepted.

**Steps**
1. Full clean-room run: fresh clone, `cp .env.example .env`, `make setup up migrate seed`, run all tests, e2e, eval, perf. Record real results.
2. Threat model `docs/THREAT_MODEL.md`: assets, trust boundaries, STRIDE-style table for each boundary (browser↔API, API↔LLM, LLM↔MCP, MCP↔API, API↔DB, worker↔storage), mitigations mapped to tests. Include abuse cases: prompt injection via student notes, IDOR on reports, confused deputy through MCP, replay of confirm, CSV/XLSX injection, token theft, mass export abuse.
3. Dependency and config hygiene: `pip-audit`, `npm audit`, `gitleaks` (no unaddressed high/critical; justified exceptions documented), bandit/ruff `S` rules, security headers review, CORS allow-list, production config check (debug off, strong secrets, secure cookies).
4. Privacy and compliance notes `docs/PRIVACY.md`: data inventory (students are minors), purpose and minimization, what is sent to the LLM provider and how it is minimized (Phase 7), retention (`CHAT_RETENTION_DAYS`, report TTL, audit retention), access logging, provider terms/data-use settings to verify (paid tier, no training on data), data residency considerations, and a note to review India's Digital Personal Data Protection Act obligations for children's data with a qualified advisor before go-live (this document is not legal advice).
5. Operations `docs/RUNBOOK.md`: start/stop, migrations, backup/restore procedure (tested at least once and the result recorded), log locations, metrics, common failures (LLM outage, DB down, worker stuck), rotating secrets, user lifecycle.
6. Metrics: `/metrics` (restricted) with request, LLM, tool, DB, and report histograms and counters; sample dashboard queries in the runbook.
7. Demo evidence: run all 18 demo scenarios (K9) and fill the table: role, request, expected, actual, evidence (test name or log excerpt).
8. Acceptance matrix finalization: every ID `PASS` with evidence, or `NOT IMPLEMENTED`/`FAIL` listed in "Known limitations" with reasoning. No blanks.
9. README per Part K10 checklist, Mermaid architecture and sequence diagrams that match the implemented system.
10. Final response per Part H "At project completion".

**Deliverables:** all docs, final matrix, demo table, final report.

**Gate:** SEC-01 to SEC-08, OPS-01 to OPS-06, DOC-01 to DOC-05, DEMO-01 to DEMO-18, QUAL-01 to QUAL-07.
