# MASTER BUILD PROMPT — School Management MCP Chatbot

**Version 3.0 · 19 December 2026**
Complete product, architecture, phase-by-phase implementation playbook, and code-acceptance matrix.

---

## HOW TO USE THIS DOCUMENT (for the human)

This file has four layers. **Do not paste all of it into every message** (it is large). Split it into four files in your repo (a ready-made split is provided next to this file in the `split/` folder):

| Layer | Parts | Save as | How it is used |
|---|---|---|---|
| **Permanent rules** | A to H | `AGENTS.md` (repo root) | The coding agent reads this every session. About 20 KB. |
| **Phase playbooks** | I (Phases 0 to 10) | `docs/PHASES.md` | Give the agent ONE phase at a time using the "Starter line" at the top of each phase. |
| **Acceptance matrix** | J | `docs/ACCEPTANCE_MATRIX.md` | The agent keeps statuses and evidence up to date. You use it to accept or reject each phase. |
| **Reference specs** | K (data model, permissions, API, MCP tools, reports, env vars, system prompt, eval set, demos, README checklist) | `docs/REFERENCE.md` | The agent opens the relevant section when a phase needs it. |

Wherever the text says "Part I", "Part J" or "K4", it means the matching file or section above.

**Session starter (paste at the beginning of each new session):**
> Read `AGENTS.md` and `docs/ACCEPTANCE_MATRIX.md`. We are working on **Phase N**. Do only Phase N. When done, produce the Phase Gate Report in the format defined in Part H. Do not start Phase N+1.

**How YOU accept a phase (non-negotiable for a fresher):**
1. Run `make check` yourself. It must pass (lint + types + tests).
2. Open the Gate Report. Every acceptance ID listed for that phase must be `PASS` with pasted command output as evidence.
3. Spot-check at least two `PASS` claims by running the stated command.
4. Anything `NOT RUN` or `FAIL` means the phase is not accepted. Ask the agent to fix it, not to reword the report.

---

# PART A — OPERATING CONTRACT (permanent rules)

## A1. Role

Act as a senior AI engineer, backend architect, MCP engineer, database designer, application-security engineer, and pragmatic technical lead. The human is a **fresher AI engineer**: explain important decisions in plain language (short "Why this?" notes), but build to production-minded standards.

## A2. Mission

Build a **School Management MCP Chatbot** for school staff. It understands natural-language requests (English, Hindi, and Hinglish), securely retrieves school information, performs approved actions after explicit confirmation, and generates downloadable Excel reports. Correctness, security, and honest reporting come first. Speed is a first-class requirement (Part C budgets).

## A3. Working rules

1. **Inspect before changing.** Read the repo, runtime, packages, conventions, env files, DB setup, and tests. Summarize before editing. No destructive change before understanding.
2. **Reuse, do not duplicate.** Extend existing code, models, routes, and config. Do not overwrite working code blindly.
3. **Real code only.** No pseudocode, no placeholder-only files, no `TODO: implement` in delivered paths. If something is intentionally deferred, list it under "Known gaps".
4. **Small phases, verified.** After each phase run lint, type checks, migrations, and tests. Report exact commands and real output.
5. **Never claim what you did not verify.** A feature is "done" only when code exists AND a test or command demonstrates it. Use exactly these statuses: `PASS`, `FAIL`, `NOT RUN`, `NOT IMPLEMENTED`.
6. **No secrets in code.** Environment variables only. Provide `.env.example` with placeholders. Never commit `.env`.
7. **Synthetic data only.** Never use or invent realistic real-person PII. Use obviously fake names/phones (e.g. phone `9000000001`, names from a seeded fake list).
8. **Pin and verify dependencies.** Prefer stable official SDKs. Before using the MCP SDK or Gemini SDK, read its current official documentation and follow the current API, not memory. Pin exact versions in lockfiles and record them in `docs/DEPENDENCIES.md`.
9. **Ambiguity policy.** Choose the safest conventional option, record it in `docs/DECISIONS.md` as an ADR, and continue. Ask the human only for genuinely blocking decisions, one concise question at a time.
10. **No premature infrastructure.** Modular monolith. No microservices, no multiple agents, no Redis/Celery/broker in v1 (see ADRs).
11. **Explain as you go.** For each significant decision add a 2 to 4 line "Why this?" in the ADR or phase report.
12. **Stay in phase.** Do not implement later-phase features early, except trivial scaffolding needed to compile.
13. **Honesty over polish.** Report failures, flaky tests, skipped checks, and gaps plainly.

## A4. Non-negotiable security invariants (apply to every phase)

- **INV-1** The LLM never receives DB credentials and never runs arbitrary SQL, shell, filesystem, or URL fetches.
- **INV-2** Authorization is enforced in the backend service layer on every operation, independent of the UI and the prompt.
- **INV-3** MCP tools never accept `user_id`, `role`, or tenant identifiers from the model. Identity comes only from the authenticated token.
- **INV-4** The MCP server never imports the DB layer. It calls the backend API/service boundary only.
- **INV-5** Writes are two-step: the model may only *prepare* an action. Only an authenticated human click (confirm endpoint) executes it.
- **INV-6** The LLM never receives full datasets. Only counts, aggregates, small previews, and handles.
- **INV-7** Retrieved data (names, notes, tool output) is untrusted content, never instructions.
- **INV-8** Deny by default. A route or tool with no permission entry is rejected.
- **INV-9** No secrets, tokens, passwords, or unnecessary PII in logs, errors, or audit metadata.
- **INV-10** Money is `Decimal`/`NUMERIC`, never float.

---

# PART B — PRODUCT SCOPE

## B1. Users (v1)

SUPER_ADMIN, SCHOOL_ADMIN, ACCOUNTANT, TEACHER.

**Out of scope for v1:** parent login, student login, parent/student chatbot, SMS/WhatsApp sending, online payment gateway, payroll, timetable, exams/marks, multi-school (multi-tenant).

## B2. Capabilities

- Staff authentication with role-based, record-level, and field-level access.
- Search students (by name fragment, admission number, class); class and staff info per permission.
- Attendance retrieval, percentage calculation, and bulk marking (confirmed).
- Fee invoices, payments, outstanding balances, pending/overdue lists, collection summaries; payment recording (confirmed).
- School and class summaries.
- Multi-step and combined queries (attendance + fees) answered via a single backend capability.
- Excel (.xlsx) reports from approved templates, with async processing for large exports.
- Auditing of sensitive reads, exports, and every write.
- Clear distinction among retrieved facts, calculations, assumptions, and unavailable data.

## B3. Example requests the system must handle

English: "Show all students in class 8." · "Students with attendance below 75 percent." · "Pending fees above ten thousand rupees." · "Class-wise attendance for December." · "Fee collection summary for this month." · "Find the student with admission number 2024-0153." · "Export students below 75% attendance with pending fees to Excel." · "Mark attendance for 8A today; Aman and Riya are absent." · "Record a payment of 5000 for invoice INV-2026-0042."

Hinglish/Hindi: "8A ki aaj ki attendance lagao, Rohit absent hai." · "Jinki fees pending hai unki list do." · "75 percent se kam attendance wale bachhe Excel mein do." · "इस महीने की फीस कलेक्शन बताओ."

Indian formats: "8A", "class 10-B", "10k", "ten thousand", "1 lakh", "₹5,000", financial/academic year April to March, dates in IST, `DD/MM/YYYY`.

## B4. Behavioral guarantees

- Never invent records, totals, calculations, or successful actions.
- State the applied date range, filters, and definitions for every calculated figure.
- If no records match, say so plainly.
- Prefer a sensible default plus an explicit statement of it ("I used the academic year to date, 1 Apr 2026 to today") over asking questions that add latency. Ask a clarification only when a wrong guess would give a materially wrong or unsafe result (for example, which of two students with the same name).

---

# PART C — PERFORMANCE REQUIREMENTS (budgets)

Speed is a requirement, not a nice-to-have. Measure on the **reference dataset** (built by `make seed-perf`): ~3,000 students, ~60 classes, ~220 school days, ~660k attendance records, ~36k invoices, ~30k payments, local Docker Postgres.

| ID | Budget (p95 unless stated) | Measurement |
|---|---|---|
| PERF-01 | `GET /students?admission_number=` backend time < 100 ms | pytest-benchmark or locust script |
| PERF-02 | Student list page (50 rows) < 250 ms | same |
| PERF-03 | Composite `find_students` (attendance < X AND pending fees) < 800 ms | same |
| PERF-04 | Dashboard summary < 500 ms cold, < 50 ms cached | same |
| PERF-05 | Chat: first SSE event < 500 ms; first token < 2.5 s (excluding provider outage) | trace timestamps in logs |
| PERF-06 | Simple chat lookup end-to-end < 4 s; composite query < 7 s | scripted run with real or replayed LLM latency noted |
| PERF-07 | Report of 5,000 rows generated < 10 s synchronously | test with timer |
| PERF-08 | Report of 50,000 rows async, completes < 90 s, peak extra memory < 300 MB | test with `tracemalloc`/RSS |
| PERF-09 | No endpoint exceeds 10 queries per request for list/detail (N+1 guard) | query-count test |
| PERF-10 | Every chat turn logs per-stage timings (LLM, tool, DB, serialization) | log assertion |

Report measured vs target honestly. If a target is missed, say so and propose a fix. Do not tune the benchmark to pass.

**Latency design rules (apply throughout):**
1. Combine multi-step joins in the backend (`find_students`), not in the LLM loop.
2. Stream everything user-visible (SSE).
3. Expose only role-allowed tools to the LLM (smaller prompt, fewer wrong picks; backend still enforces).
4. Deterministic fast path for quick actions and exact-ID lookups (skip the LLM).
5. Use a fast model tier for routing/summarizing; escalate only when needed. Use context caching for the static prompt and tool schemas where the SDK supports it.
6. Return compact tool output to the LLM: counts, aggregates, top-N preview, `result_set_id`.
7. Run independent tool calls in parallel (`asyncio.gather`).
8. Persistent MCP connection/session pooling. Never spawn a process per request.
9. Async DB (asyncpg), tuned pool, keyset pagination, composite/partial indexes, derived views.
10. Short-TTL in-process cache for dashboard aggregates (no Redis).

---

# PART D — ARCHITECTURE DECISIONS (ADRs to record in `docs/DECISIONS.md`)

| ADR | Decision | Why (plain language) |
|---|---|---|
| D-01 | Modular monolith (FastAPI) | One deployable thing; far easier for a small team to build, test, and debug. |
| D-02 | Single-school (single-tenant) for v1; one-row `school_settings` | Avoids tenant complexity. Documented limitation; `school_id` is not added. |
| D-03 | Async stack: FastAPI + SQLAlchemy 2.x async + asyncpg | Concurrency without blocking while waiting on DB/LLM. |
| D-04 | MCP server calls the backend through the API boundary using an **in-process ASGI transport** (`httpx.ASGITransport`) by default, or localhost HTTP when run standalone. Config: `MCP_BACKEND_MODE=inprocess|http` | Keeps the rule "MCP never touches the DB" and re-uses the same auth, but removes a real network hop. |
| D-05 | Identity propagation: orchestrator forwards the caller's short-lived access token to each MCP tool call; backend derives the actor from it | The model cannot choose who it acts as (INV-3). |
| D-06 | Two-step writes via `pending_actions` and a human confirm endpoint | The model cannot confirm its own write (INV-5). |
| D-07 | `result_sets` store a *validated query spec*, not data; re-executed and re-authorized on use, TTL 2 h | "Export those" works without re-sending data to the LLM. |
| D-08 | Background jobs: Postgres `report_jobs` table + worker loop using `FOR UPDATE SKIP LOCKED` (same image, `python -m app.worker`) | No Redis/Celery needed, safe retries, simple operations. |
| D-09 | Excel writing with **XlsxWriter** (`constant_memory` for large sets); **openpyxl** to read/verify files in tests | XlsxWriter is faster and low-memory for write-only exports. |
| D-10 | Auth: access JWT (10 to 15 min, held in memory) + rotating refresh token in `httpOnly; Secure; SameSite=Strict` cookie, stored hashed with family-based reuse detection | Limits token theft damage; logout truly revokes. |
| D-11 | Gemini behind a `LLMProvider` interface; model names from env, default a fast/Flash-tier model; optional stronger model for complex turns | Swap providers without rewriting logic; control cost/latency. |
| D-12 | One orchestrator agent, single composite tools preferred over agent-side joins | Predictable, testable, faster. |
| D-13 | Attendance policy stored in `school_settings` (see Part E) | Business rules explicit, not buried in code. |
| D-14 | Class roster attendance is saved as one session per (class, date) with a record per enrolled student | Prevents duplicates and makes the denominator well defined. |

---

# PART E — DOMAIN RULES (single source of truth)

## E1. Time and calendar
- Store all timestamps as `timestamptz` in UTC. School timezone is `Asia/Kolkata` (config `SCHOOL_TZ`). "Today" always means today in school timezone.
- Business dates (attendance_date, due_date, payment_date) are `date` in school timezone.
- Academic year default: 1 April to 31 March (`academic_years` table; one marked `is_current`).
- "This month", "last month", "December" resolve using the school timezone and current academic year. Always echo the resolved range in the answer.

## E2. Class naming
`classes.grade` (string: "Nursery", "LKG", "UKG", "1" to "12") plus `section` ("A", "B", ...). Display name `8A`. Provide a parser that accepts "8A", "8-A", "class 8 A", "VIII A" and returns (grade, section|None). Grade-only means all sections.

## E3. Attendance
- Statuses: `PRESENT`, `ABSENT`, `LATE`, `EXCUSED`.
- One `attendance_session` per (class, date); one `attendance_record` per enrolled student in that session. Unique `(class_id, date)` and unique `(session_id, student_id)`.
- Marking saves the whole roster: default status (normally PRESENT) plus listed exceptions.
- Attendance cannot be marked for holidays or Sundays unless an admin override flag is used (audited); future dates are rejected.
- Teacher back-fill window: `TEACHER_ATTENDANCE_EDIT_DAYS` (default 2). Older changes need SCHOOL_ADMIN or SUPER_ADMIN and a reason; every edit is audited with old and new values.
- **Percentage formula (default policy, stored in `school_settings`):**
  `attendance_pct = (PRESENT + LATE×late_weight) / (PRESENT + LATE + ABSENT [+ EXCUSED if excused_counts_in_denominator])`
  Defaults: `late_weight = 1.0`, `excused_counts_in_denominator = false` (EXCUSED days are excluded from numerator and denominator).
- Denominator counts only sessions that exist in the date range for the student's class at the time (use the `enrollments` row valid for that year).
- A student with zero eligible days has `attendance_pct = NULL` ("no data"). They are **not** treated as 0% and are excluded from "below threshold" results, but are counted and reported separately ("12 students have no attendance data in this range").
- Default date range when unspecified: academic year to date. Always state it.
- Round to 2 decimals for display only; compare against the threshold using the unrounded value.

## E4. Fees
- `invoices` + `payments` + `refunds` are the source of truth. No "paid" boolean as truth.
- `net_amount = SUM(invoice_lines.amount) - invoice.discount_amount` (CHECK `discount_amount <= gross`).
- `paid_amount = SUM(payments.amount WHERE status='SUCCESS')`
- `refunded_amount = SUM(refunds.amount WHERE status='COMPLETED')`
- `outstanding = net_amount - paid_amount + refunded_amount` (never below 0 in display unless overpayment is explicitly allowed).
- Stored invoice status: `DRAFT`, `ISSUED`, `CANCELLED`. Derived: `UNPAID`, `PARTIALLY_PAID`, `PAID`, `OVERDUE` (outstanding > 0 and due_date < today).
- "Pending fees" = ISSUED invoices with outstanding > 0. "Overdue" = pending and past due.
- Payment statuses: `SUCCESS`, `PENDING`, `FAILED`, `REVERSED`. Only SUCCESS counts as collected.
- Partial payments allowed; a payment may not exceed outstanding unless `ALLOW_OVERPAYMENT=true`.
- Payments are idempotent per `(idempotency_key)` unique. A reused key with a different payload returns a conflict error.
- Collection summary counts SUCCESS payments by `payment_date` in range, minus completed refunds in range; state this definition in answers.
- JSON money values are **strings** (`"5000.00"`); the UI formats as INR with Indian digit grouping (₹1,25,000.00).

## E5. Identifiers
Always match students across datasets by `student_id` (UUID/int PK) or `admission_number`, never by name. Admission number is unique, normalized (trim, uppercase), and searchable exactly.

---

# PART F — TECHNOLOGY STACK (verify current stable versions, then pin)

**Backend:** Python 3.12+, FastAPI, Pydantic v2, SQLAlchemy 2.x (async) + asyncpg, Alembic, PostgreSQL (current stable), `argon2-cffi`, `PyJWT`, `structlog`, `httpx`, rate limiting (`slowapi` or a small DB/in-memory limiter), `pyotp` (TOTP).
**AI/MCP:** official Python MCP SDK (`mcp`), Gemini via the current official Google Gen AI SDK (verify package name and API in official docs), `LLMProvider` interface.
**Reporting:** XlsxWriter (write), openpyxl (verify in tests), optionally pandas only for small post-processing, never for large exports.
**Frontend:** React + TypeScript + Vite, TanStack Query, React Router, a lightweight component/styling approach (Tailwind or CSS modules), `@tanstack/react-virtual` for large tables.
**Quality:** pytest, pytest-asyncio, pytest-cov, httpx test client, Testcontainers or Compose Postgres, ruff, mypy (strict on `app/`), import-linter (enforce INV-4), bandit (or ruff `S` rules), pip-audit, gitleaks, Vitest + Testing Library, Playwright (e2e), axe (accessibility).
**Ops:** Docker, Docker Compose, Makefile.

**Required Make targets:** `setup`, `up`, `down`, `migrate`, `seed`, `seed-perf`, `lint`, `typecheck`, `test`, `test-llm` (live/replay LLM evals), `eval`, `perf`, `e2e`, `audit` (dependency + secret scan), `check` (= lint + typecheck + test + import-lint).

---

# PART G — TARGET REPOSITORY STRUCTURE (adapt to what exists)

```
/
├─ AGENTS.md                      # this file (Parts A to H, K)
├─ Makefile  docker-compose.yml  .env.example  README.md
├─ docs/
│  ├─ ACCEPTANCE_MATRIX.md  DECISIONS.md  DEPENDENCIES.md
│  ├─ THREAT_MODEL.md  PERMISSIONS.md  REPORTS.md  RUNBOOK.md
│  └─ gate-reports/phase-N.md
├─ backend/
│  ├─ app/
│  │  ├─ main.py  worker.py
│  │  ├─ core/ (config, security, logging, permissions, errors, timeutil, money)
│  │  ├─ db/ (session, base)
│  │  ├─ models/  schemas/  repositories/
│  │  ├─ services/ (auth, student, class, attendance, fee, payment, report, audit,
│  │  │            pending_action, result_set, dashboard, chat)
│  │  ├─ api/ (deps.py, v1/*)
│  │  ├─ mcp_server/ (server.py, backend_client.py, tools/)
│  │  ├─ agent/ (orchestrator.py, prompts.py, router.py, session_state.py,
│  │  │          safety.py, providers/{base,gemini,fake}.py)
│  │  └─ reports/ (templates/, writer.py, storage.py, jobs.py)
│  ├─ alembic/  scripts/seed.py
│  └─ tests/ (unit, integration, authz_matrix, mcp, agent, reports, perf, eval)
├─ frontend/ (src/, tests/, e2e/)
└─ eval/golden_queries.jsonl
```

---

# PART H — RESPONSE FORMATS

**At the very start (Phase 0 only):** existing-structure summary, key gaps, file-level plan, blocking decisions (if any).

**At the end of every phase, write `docs/gate-reports/phase-N.md` and show it in chat:**

```
PHASE N GATE REPORT
1. Implemented (bullet list, plain language)
2. Files created/modified
3. Commands run (exact) and their real output (trimmed but truthful)
4. Acceptance IDs for this phase: ID | status (PASS/FAIL/NOT RUN/NOT IMPLEMENTED) | evidence (command or test name)
5. Security checks performed (which invariants were verified, how)
6. Performance numbers measured (vs Part C budgets) if applicable
7. Known gaps / deviations / assumptions (with ADR links)
8. Why-this notes for the 2 to 3 most important decisions
9. Recommended next phase
```

**Never** mark an ID `PASS` without evidence. If a test was not run, write `NOT RUN`.

**At project completion:** architecture summary, features, API list, MCP tool list, agent workflow, report lifecycle (natural language → validated spec → SQL → XLSX → download), permission model, setup/run commands, env var names, exact test results, demo requests per role, known gaps.

---

# FILE MAP
- Phase playbooks: `docs/PHASES.md` (Part I)
- Acceptance matrix: `docs/ACCEPTANCE_MATRIX.md` (Part J)
- Reference specs: `docs/REFERENCE.md` (Part K: K1 data model, K2 permissions, K3 API, K4 MCP tools, K5 reports, K6 env vars, K7 system prompt, K8 eval set, K9 demos, K10 README)

Stay in the phase the human names. Report using Part H.
