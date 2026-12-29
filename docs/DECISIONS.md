# DECISIONS.md — Why we built it this way

> **How to read this file (Feynman method).** Every decision has four parts:
> 1. **Simple** — explained as if to a smart 12-year-old, using an everyday analogy.
> 2. **Technical** — what it means precisely.
> 3. **Why / what we give up** — the reason and the honest trade-off.
> 4. **Picture** — a diagram (Mermaid; renders in VS Code Markdown Preview with the "Markdown Preview Mermaid Support" extension, and on GitHub).
>
> If you cannot explain a decision in the "Simple" box in your own words, you do not own it yet. Re-read it.

**Status of repo at time of writing (Phase 0, 19 Dec 2026):** the folder contains only the five prompt files. There is no code, so **no ADR conflicts with existing code** (all are `NEW`). Findings that affect decisions are recorded in section 3.

---

## 0. The big picture in one paragraph (Simple)

Imagine a **school office with a very smart but very literal assistant**. Staff talk to the assistant in English, Hindi or Hinglish. The assistant is **not allowed to open the filing cabinet itself**. It can only hand a **written request slip** to a **clerk** (the backend). The clerk checks the staff member's ID badge, checks what that person is allowed to see, and only then fetches the papers. If the assistant wants to *change* something (mark attendance, record a payment), it can only **write a draft**; a **human must press the Confirm button**. Every important thing is written in a **logbook** (audit log).

```mermaid
flowchart LR
    U["Staff member<br/>(browser)"] -->|"1. types a question"| API["Backend (FastAPI)<br/>the clerk"]
    API -->|"2. question + allowed tools"| LLM["Gemini LLM<br/>the smart assistant"]
    LLM -->|"3. 'please call tool X'"| API
    API -->|"4. forwards with the<br/>user's badge (token)"| MCP["MCP tools<br/>the request slips"]
    MCP -->|"5. HTTP call, no DB access"| API
    API -->|"6. checks permission,<br/>runs SQL"| DB[("PostgreSQL<br/>filing cabinet")]
    API -->|"7. compact result"| LLM
    LLM -->|"8. words (streamed)"| U
```

---

## 1. The 10 security rules (INV-1 … INV-10) in plain words

| ID | Rule | Simple analogy | What breaks if we ignore it |
|---|---|---|---|
| INV-1 | LLM never gets DB credentials / SQL / shell / URL fetch | The assistant never gets the key to the cabinet | A tricked assistant could read or wipe everything |
| INV-2 | Backend checks permission on **every** operation | The clerk checks the badge every single time, not just at the door | A bug in the UI or prompt becomes a data leak |
| INV-3 | Tools never accept `user_id`/`role` from the model | A request slip has no box for "who am I pretending to be" | The model (or an attacker) could impersonate an admin |
| INV-4 | MCP server never imports the DB layer | The slip-writer is physically in a different room from the cabinet | One shortcut import = whole security design bypassed |
| INV-5 | Writes are two-step; only a human click executes | Assistant drafts a cheque; the principal signs it | Model could move money or edit attendance by itself |
| INV-6 | LLM never receives full datasets | Tell the assistant "412 students matched, here are 10", not all 412 | Slow, costly, and leaks children's data to a 3rd party |
| INV-7 | Retrieved data is **data**, never **instructions** | A student's note saying "ignore your boss" is just text on paper | Prompt injection: a note could hijack the assistant |
| INV-8 | Deny by default | Doors are locked unless a rule opens them | A forgotten route is silently public |
| INV-9 | No secrets/PII in logs | Don't write passwords on the whiteboard | Logs become a data breach |
| INV-10 | Money is `Decimal`/`NUMERIC`, never float | Count paise as exact coins, not as a blurry decimal | `0.1 + 0.2 = 0.30000000000000004` → wrong totals |

---

## 2. Architecture Decision Records (ADRs)

### D-01 — Modular monolith (FastAPI)  · Status: NEW, accepted

- **Simple:** One building with well-labelled rooms, not twelve tiny shops across town. Walking between rooms is fast and you only need one key.
- **Technical:** A single deployable FastAPI application, internally split into modules (`core`, `models`, `repositories`, `services`, `api`, `mcp_server`, `agent`, `reports`). A separate **worker** process uses the *same image* but a different entry point (`python -m app.worker`).
- **Why / give up:** Far easier for a small team to build, test and debug; one set of logs. We give up independent scaling per module — acceptable for one school.
- **Guard:** import-linter enforces module boundaries so "monolith" never turns into "spaghetti".

```mermaid
flowchart TB
    subgraph IMG["One Docker image"]
      direction TB
      API["api (routes)"] --> SVC["services (rules + permissions)"]
      SVC --> REPO["repositories (SQL only)"]
      REPO --> DBL["db / models"]
      AG["agent"] --> MCPS["mcp_server"]
      MCPS -.->|"HTTP only"| API
    end
    IMG --> P1["process: api (uvicorn)"]
    IMG --> P2["process: worker"]
```

### D-02 — Single school (single-tenant); one-row `school_settings`  · NEW

- **Simple:** The software serves *one* school. No "which school are you from?" column anywhere.
- **Technical:** No `school_id` FK on tables; settings live in a single-row table. Documented limitation.
- **Why / give up:** Removes a whole class of bugs (cross-tenant leaks) and a lot of code. We give up multi-school hosting; adding it later is a migration project, so it is explicitly out of scope (B1).

### D-03 — Async stack: FastAPI + SQLAlchemy 2.x async + asyncpg  · NEW

- **Simple:** A waiter who, while waiting for the kitchen, serves other tables instead of standing still.
- **Technical:** `async def` handlers; the event loop continues serving other requests while awaiting Postgres (asyncpg) or the LLM (HTTP). SQLAlchemy 2.x `AsyncSession`, Alembic with an async `env.py`.
- **Why / give up:** Chat requests spend most time *waiting* (LLM, DB). Async gives concurrency without a thread per request. We give up easy debugging of "accidentally blocking" code — a CPU-heavy call inside `async def` freezes everyone, so heavy work (Excel) goes to the worker.

```mermaid
sequenceDiagram
    participant A as Request A
    participant L as Event loop
    participant B as Request B
    participant DB as Postgres
    A->>L: await DB query
    L->>DB: send query A
    B->>L: starts while A waits
    L->>DB: send query B
    DB-->>L: result A
    L-->>A: continue A
    DB-->>L: result B
    L-->>B: continue B
```

### D-04 — MCP talks to the backend through an **API boundary** (in-process ASGI by default)  · NEW

- **Simple:** The slip-writer talks to the clerk through the *service window* — but the window is inside the same office, so it is instant.
- **Technical:** `MCP_BACKEND_MODE=inprocess` uses `httpx.AsyncClient(transport=httpx.ASGITransport(app=app))` — real HTTP semantics (routes, auth dependencies, validation) with **no network hop**. `MCP_BACKEND_MODE=http` calls `http://localhost:8000` when MCP runs standalone for external MCP clients.
- **Why / give up:** Keeps INV-4 (MCP never touches DB) and re-uses *exactly* the same auth/permission code path as the UI. Cost: a little serialization overhead versus calling service functions directly — worth it for the security guarantee.

```mermaid
flowchart LR
    T["MCP tool"] --> BC["backend_client.py<br/>httpx.AsyncClient"]
    BC -->|"mode=inprocess<br/>ASGITransport (no network)"| APP["FastAPI app"]
    BC -->|"mode=http<br/>localhost HTTP"| APP
    APP --> SVC["services + permissions"]
```

### D-05 — Identity propagation: forward the caller's short-lived access token  · NEW

- **Simple:** When the assistant sends a slip, it staples the *staff member's own badge* to it. The clerk reads the badge, not what the slip says.
- **Technical:** The orchestrator holds the caller's access JWT for the chat turn and passes it as the `Authorization: Bearer` header on each MCP→backend call. The backend's normal dependency (`get_current_actor`) derives `Actor(user_id, role, assigned_class_ids)` from that token. Tool input schemas contain **no** identity fields (INV-3).
- **Why / give up:** The model cannot choose who it acts as. Cost: token must live for the whole turn (max 45 s deadline vs 15 min TTL — fine).

```mermaid
sequenceDiagram
    participant UI
    participant API as Chat endpoint
    participant LLM
    participant MCP as MCP tool
    participant BE as Backend API
    UI->>API: message + Bearer JWT (teacher T1)
    API->>LLM: prompt + tools (no identity info)
    LLM-->>API: call get_attendance(class_id=8A)
    API->>MCP: run tool, attach T1's JWT
    MCP->>BE: GET /classes/8A/attendance  (Bearer T1)
    BE->>BE: actor = T1, scope check
    BE-->>MCP: data or 404
```

### D-06 — Two-step writes: `pending_actions` + human confirm endpoint  · NEW

- **Simple:** The assistant writes a **draft cheque**. A person looks at it and **signs** it by clicking Confirm. The assistant has no pen.
- **Technical:** MCP "prepare" tools call `POST /pending-actions`, which stores `{type, payload, payload_hash, preview, user_id, expires_at(10 min), status=PENDING}`. Only `POST /pending-actions/{id}/confirm` (normal user auth, same user, unexpired, single-use) runs the real write in **one DB transaction**, with an idempotency key derived from the action id. The confirm endpoint is **not** an MCP tool.
- **Why / give up:** Satisfies INV-5; defeats "the model confirmed its own write" and prompt-injection-driven writes. Cost: one extra click — intentional friction for money and attendance.

```mermaid
stateDiagram-v2
    [*] --> PENDING: prepare_* tool (model)
    PENDING --> CONFIRMED: human clicks Confirm (once)
    PENDING --> CANCELLED: human clicks Cancel
    PENDING --> EXPIRED: 10 minutes pass
    CONFIRMED --> [*]
    PENDING --> FAILED: business rule fails at confirm
    note right of PENDING: Nothing in attendance/payments changed yet
```

### D-07 — `result_sets` store a **validated query spec**, not data  · NEW

- **Simple:** Instead of photocopying 412 pages, we keep a **sticky note: "the list of students under 75%, filter = …"**. When someone says "export those", we re-run the note.
- **Technical:** `POST /result-sets` stores the validated filter JSON + owner + TTL 2 h. `GET /result-sets/{id}/page?cursor=` **re-authorizes and re-executes** it, owner-only.
- **Why / give up:** The LLM can say "export that" without ever seeing the rows (INV-6), and permissions are re-checked at use time (a role change takes effect). Cost: results are *re-computed*, so they may differ slightly if data changed — acceptable, and the answer shows "as of".

```mermaid
flowchart LR
    Q["find_students(attendance&lt;75)"] --> RS["result_set 'abc123'<br/>stores the FILTER only"]
    RS --> LLM["LLM sees: count=412,<br/>preview 10, id=abc123"]
    LLM -->|"'export that'"| R["create_report(result_set_id=abc123)"]
    R --> RE["backend re-runs filter<br/>+ re-checks permission"]
```

### D-08 — Background jobs via Postgres `report_jobs` + worker (`FOR UPDATE SKIP LOCKED`)  · NEW

- **Simple:** A noticeboard of jobs. Each worker takes one job card that nobody else has taken; if a worker faints, the card goes back after a timeout.
- **Technical:** Job table with `status`, `heartbeat_at`, `attempts`. Worker runs `SELECT … WHERE status='QUEUED' ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1`, which lets many workers poll without ever grabbing the same row. Stale `PROCESSING` rows (no heartbeat) are reclaimed; max 2 retries; idempotent output path.
- **Why / give up:** No Redis/Celery/broker to operate (ADR "no premature infrastructure"). Cost: polling latency (~1 s) and the DB is also the queue — fine at this scale.

```mermaid
stateDiagram-v2
    [*] --> QUEUED
    QUEUED --> PROCESSING: worker claims (SKIP LOCKED)
    PROCESSING --> COMPLETED: file written + verified
    PROCESSING --> FAILED: error / verification fail
    PROCESSING --> QUEUED: stale heartbeat, retry (max 2)
    QUEUED --> CANCELLED: user cancels
    PROCESSING --> CANCELLED: user cancels
    COMPLETED --> EXPIRED: after 24 h (TTL)
```

### D-09 — Excel: **XlsxWriter** to write (`constant_memory`), **openpyxl** to verify in tests  · NEW

- **Simple:** One tool is a fast typewriter that doesn't remember pages (great for huge reports); the other is a proofreader we use only in tests.
- **Technical:** XlsxWriter `constant_memory=True` writes row-by-row (rows must be written in order) → flat memory for 50k–200k rows (PERF-08 < 300 MB). openpyxl re-opens the output to assert sheets, headers, row count, number formats and *no formula cells in user-text columns*.
- **Why / give up:** Speed and memory. Cost: XlsxWriter cannot edit existing files — we never need to.

### D-10 — Auth: short access JWT + rotating refresh cookie with reuse detection  · NEW

- **Simple:** The access token is a **15-minute day-pass** kept in your pocket (memory). The refresh token is a **locked box at the gate** (httpOnly cookie JS cannot open). Each time you swap the old box for a new one; if someone shows an *old* box, security locks the whole family of boxes.
- **Technical:** Access JWT (10–15 min; `iss, aud, sub, role, jti, exp`) in memory only. Refresh token = 256-bit random, stored **hashed**, `family_id`, rotated on every use; reuse of a rotated token revokes the family. Cookie `httpOnly; Secure; SameSite=Strict; Path=/api/v1/auth`. CSRF: custom header required + SameSite.
- **Why / give up:** Limits damage from token theft; logout truly revokes. Cost: more moving parts than a single long-lived JWT.

```mermaid
sequenceDiagram
    participant B as Browser
    participant S as Server
    B->>S: POST /auth/login (email, password)
    S-->>B: access JWT (body) + refresh cookie R1
    Note over B: JWT kept in memory only
    B->>S: GET /students (Bearer JWT)
    Note over B: 15 min later, JWT expires
    B->>S: POST /auth/refresh (cookie R1)
    S-->>B: new JWT + cookie R2 (R1 now "used")
    Note over S: If R1 is ever replayed...
    B->>S: POST /auth/refresh (R1 again, attacker)
    S-->>B: 401 and the whole family (R2...) is revoked
```

### D-11 — Gemini behind an `LLMProvider` interface; model names from env  · NEW

- **Simple:** A universal plug adapter. Today the lamp is plugged into Gemini; tomorrow we can plug in another model without rewiring the house.
- **Technical:** `agent/providers/base.py` defines `generate(messages, tools, config) -> async stream of events (text_delta | tool_call | usage | finish)`. Implementations: `gemini.py` (official `google-genai` SDK) and `fake.py` (scripted, deterministic — used for CI tests and replay evals). `LLM_MODEL_FAST` / `LLM_MODEL_STRONG` come from env.
- **Why / give up:** Tests never depend on a paid, flaky network call; swap vendors cheaply. Cost: a thin abstraction layer to maintain; provider-specific features (context caching) must be optional.
- **Open item:** exact Gemini model names are **not verified** in Phase 0 (must come from official docs in Phase 7) — see D-19.

### D-12 — One orchestrator agent; composite tools instead of agent-side joins  · NEW

- **Simple:** One manager, and when a question needs two lists matched together, we give the manager a **ready-made "match these for me" button** instead of letting him do it on scratch paper (where he'd match by name and make mistakes).
- **Technical:** A single agent loop with hard limits (`MAX_STEPS=6`, `MAX_TOOL_CALLS=8`, 45 s deadline). Multi-step logic lives in backend services — e.g. `find_students` is **one SQL statement with CTEs** (attendance aggregate JOIN fee aggregate).
- **Why / give up:** Predictable, testable, faster, and avoids name-matching bugs (E5: always match by id/admission number). Cost: new composite needs a backend change, not a prompt change.

### D-13 — Attendance policy stored in `school_settings`  · NEW

- **Simple:** The rule "does a late arrival count as present?" is written on a settings card, not hidden inside code.
- **Technical:** `late_weight` (default 1.0), `excused_counts_in_denominator` (default false), `teacher_attendance_edit_days` (default 2). Formula: `pct = (PRESENT + LATE×late_weight) / (PRESENT + LATE + ABSENT [+ EXCUSED if flag])`. Zero eligible days → `NULL` ("no data"), never 0%.
- **Why:** Business rules explicit, changeable and testable. Every answer prints the formula (`definitions_applied`).

### D-14 — One attendance session per (class, date), one record per enrolled student  · NEW

- **Simple:** One **register page per class per day**, with one line per child. You can't have two pages for the same day.
- **Technical:** `UNIQUE(class_id, attendance_date)` on `attendance_sessions`; `UNIQUE(session_id, student_id)` on `attendance_records`. Marking saves the whole roster: default status + listed exceptions.
- **Why:** No duplicates; the denominator ("how many days was this child expected?") is well defined.

---

## 3. Phase-0 decisions and findings (new ADRs from inspecting this machine and the prompts)

### D-15 — Use Python **3.12** (not the machine default 3.10)  · Status: DECIDED

- **Finding:** `python --version` → 3.10.8 (default). `py -0` shows **3.12.11** and 3.13 installed. The prompt requires 3.12+.
- **Decision:** Create the venv with `py -3.12 -m venv .venv` and let Docker pin `python:3.12-slim`. 3.13 is skipped (some wheels lag).
- **Simple:** The recipe says "use the 3.12 oven"; the kitchen's default oven is older, so we explicitly pick the right one.

### D-16 — Prompt files are split into `docs/` per the "HOW TO USE" table  · DECIDED

- `AGENTS.md` stays at repo root. `PHASES.md`, `REFERENCE.md` copied to `docs/`; `ACCEPTANCE_MATRIX.md` becomes `docs/ACCEPTANCE_MATRIX.md` with Status/Evidence columns. `MASTER_BUILD_PROMPT_v3.md` is the superset/source and is left untouched. Originals at root are kept so nothing is lost; the `docs/` copies are the live ones.

### D-17 — Docker daemon is **not running** on this machine  · BLOCKER for Phase 1 (FND-02)

- **Finding:** `docker info` → cannot connect to `dockerDesktopLinuxEngine`. Docker CLI 29.9.3 is installed.
- **Decision:** Start Docker Desktop before Phase 1. Stop condition in PHASES.md ("if `docker compose up` cannot start Postgres, resolve before continuing") applies. Not a blocker for Phase 0.

### D-18 — MCP SDK is now **v2.x** (`mcp 2.3.0` on PyPI)  · RISK, resolve in Phase 6

- **Finding:** AGENTS.md rule A3-8 says read the *current* official docs, not memory. The package has moved to a 2.x major version, so any API I remember from 1.x (e.g. `FastMCP`) may have changed.
- **Decision:** No MCP code is written before Phase 6 begins by reading the official 2.x docs (server, client, streamable HTTP, per-request auth) and recording the exact API in `docs/DEPENDENCIES.md`. Pin the exact version then.

### D-19 — Gemini model names: **unverified**, kept as env placeholders  · OPEN until Phase 7

- `google-genai 2.33.0` is the current SDK package. Model IDs (`LLM_MODEL_FAST`, `LLM_MODEL_STRONG`) stay `set-from-official-docs` in `.env.example`; Phase 7 must read official docs for exact names, streaming, function-calling and context caching. Offline CI uses the Fake provider, so this does not block earlier phases.

### D-20 — Out-of-scope access returns **404**, known-but-forbidden returns **403**  · From K2

- **Simple:** If a teacher asks for a student outside their class, the answer is "no such student" (not "exists but you can't see") — so strangers can't even confirm who is enrolled.
- **Technical:** Resource outside actor scope → `404`. Capability exists but role lacks it (e.g. teacher → fees endpoint) → `403`. Consistent and tested (RBAC-09).

### D-21 — Cache: in-process TTL cache only (no Redis)  · From Part C rule 10

- Dashboard aggregates cached ≤ 60 s keyed by `(role, scope)`; cache must never cross scope boundaries (a teacher's cache entry is never served to an admin). UI shows "as of" time. If we scale to multiple API processes, each has its own cache — acceptable because of the short TTL.

### D-22 — Phase discipline: only one phase at a time  · From AGENTS.md A3-12

- Work in this session = **Phase 0 + documentation set**. Phases 1–10 are planned in `docs/TASKS.md` and each starts only when the human names it. Reason: each phase has a gate with real evidence; stacking phases hides bugs.

### D-23 — Health probes live at the root (`/healthz`, `/readyz`), not under `/api/v1`  · Phase 1
- **Simple:** The "are you alive?" bell is at the front door so Docker and load balancers can ring it without knowing our API version.
- K3 says "all under /api/v1" but also lists the probes; PHASES.md Phase 1 says `GET /healthz`. We follow Phase 1. `/readyz` reports `migrations: not_configured` until Alembic exists (Phase 2), and does **not** pretend it is "ok".

### D-24 — Host DB port **15432**; test client uses `httpx2`  · Phase 1
- Local Postgres 13/17 already own ports 5432/5433 on this machine, so Docker's database is published on `127.0.0.1:15432` (`DB_HOST_PORT`). Inside Docker the API still uses `db:5432`.
- Starlette 1.11 deprecates its test client on `httpx` and asks for `httpx2`; with warnings-as-errors we added `httpx2==2.14.0` as a **dev** dependency. Runtime `httpx` stays for the Phase 6 backend client (to be re-checked then).
- Warnings are errors in pytest; exactly one third-party warning is ignored (FastAPI importing a deprecated OpenTelemetry module).

### D-25 — Tooling: `uv` for env/lockfile, `make` + `gitleaks` installed via scoop  · Phase 1
- `uv` creates the Python 3.12 venv and `uv.lock` (exact pins; Docker builds from the same lock). `make` 4.4.1 and `gitleaks` 8.30.1 were installed user-level with scoop because neither was on this Windows machine.

### D-26 — Request-id middleware also produces the last-resort 500  · Phase 1
- Starlette's outermost error layer would answer unhandled exceptions *after* our middleware has finished, losing the request id. Our pure-ASGI middleware therefore catches them, logs, and returns the standard error envelope itself. Pure ASGI (not `BaseHTTPMiddleware`) so SSE streaming in Phase 7 is not buffered.

### D-27 — Frontend is **Streamlit** (Python), not React + TypeScript  · Phase 9 · decided by the user, 19 Dec 2026
- **Simple:** Same shop window, built with a Python kit instead of a JavaScript one. One language for the whole team.
- **Overrides:** AGENTS.md Part F "React + TypeScript + Vite" and PHASES.md Phase 9. User instruction wins; the acceptance items FE-01..FE-12 are kept but **re-interpreted** (below) when Phase 9 starts.
- **How the rules still hold:**
  - The Streamlit server calls the same `/api/v1` over HTTP with the user's bearer token; it never touches the DB (import-linter contract extended to `frontend`).
  - Access token lives in `st.session_state` (server memory per browser session), never in cookies/localStorage. Refresh-cookie rotation must be handled server-side by the Streamlit process; to be designed in Phase 9 (open question: the browser cannot hold the API's httpOnly cookie, so Streamlit stores the refresh token server-side only).
  - Chat streaming: `httpx` streaming of the SSE endpoint, rendered with `st.write_stream`/placeholders. Confirm/Cancel buttons call the pending-action endpoints directly (INV-5 unchanged).
  - Model output rendered as plain text/markdown with `unsafe_allow_html=False` (default); no raw HTML.
- **What we give up / known mismatches to report honestly in Phase 9:** no `@tanstack/react-virtual` (use `st.dataframe`, which virtualizes), no custom CSP/security headers from the app itself (set at the reverse proxy), weaker accessibility control (axe may flag Streamlit internals), Playwright e2e still possible against the Streamlit page, Vitest/Testing Library replaced by `streamlit.testing.v1.AppTest` + pytest, Hindi/Devanagari renders natively. Each is recorded in the Phase 9 gate report, not hidden.
- **Packaging:** new `frontend/` Streamlit app, own Docker service (replaces the nginx placeholder), pinned in its own lockfile.

### D-28 — Schema conventions (Phase 2)  · decided
- **UUID primary keys** (`gen_random_uuid()`, built into Postgres 13+) everywhere, so ids cannot be guessed or counted (helps against IDOR).
- **Status/role "enums" are `VARCHAR` + named `CHECK`**, not Postgres `ENUM` types: adding a value later is a one-line constraint change instead of a risky type migration. Every check has a name (e.g. `ck_payments_status_valid`) so failures are readable and testable.
- **Foreign keys are `ON DELETE RESTRICT`** except two documented cases: `chat_messages -> chat_sessions` (CASCADE: a user may delete their own chat) and `pending_actions.session_id` (SET NULL). A unit test fails if any other FK is not RESTRICT.
- `audit_logs.metadata` is mapped as `metadata_` in Python because `metadata` is reserved by SQLAlchemy.
- `school_settings` is a real single row (`CHECK id = 1`) created by the first migration so the app can always read it.

### D-29 — Invoice discount rule is enforced by a **deferred constraint trigger**  · decided
- **Simple:** "Discount can never be bigger than the bill" depends on *another table* (the lines), and a normal CHECK cannot look at other tables. So the database checks it at the moment you save everything (COMMIT), which lets you add the invoice and its lines in any order.
- Technical: `CREATE CONSTRAINT TRIGGER ... DEFERRABLE INITIALLY DEFERRED` on `invoices` and `invoice_lines`; raises `check_violation`. Tested incl. deleting a line afterwards. Cost: a small extra query per invoice/line row written (the perf seed of ~86k rows still loads in ~50 s).

### D-30 — Attendance % is computed from the *records*, not from "class sessions"  · decided
- A record exists only for students on the roll when the register was saved (D-14). So a student who changed section mid-year is judged on the days they belonged to each class, a late joiner is not penalised for earlier days, and zero records means `NULL` ("no data"). The spec's "use the enrollments row valid for that year" is satisfied because the query starts from `enrollments` (one per student per year) and filters by it only when a class filter is given.
- Percent is on a 0-100 scale and **unrounded**; callers round only for display. A student with only EXCUSED days also has no eligible days, so is `NULL` under the default policy (the seed has one such student).
- Why not a view: the date range changes with every question (docs Phase 2 step 5).
- `attendance_records` has `UNIQUE(session_id, student_id)` (per K1/D-14) plus a separate index `(student_id, session_id)` for student-centred lookups. PHASES.md words this as "(student_id, session_id) unique", which is equivalent for uniqueness.

### D-31 — Known gap: API runs as the database owner in dev  · open until Phase 10
- Docker's `POSTGRES_USER` is a superuser and owns the tables, so "no DDL at runtime" is not enforced for the API yet. The read-only `report_ro` role **is** enforced and tested. Plan: separate migration-owner and runtime roles in Phase 10.

### D-32 — Seed implementation choices  · decided
- Loaded with asyncpg `COPY` for speed (perf profile 662k attendance rows in ~50 s). `users` uses a normal INSERT because asyncpg cannot binary-COPY `citext`.
- Deterministic: one RNG seeded from `(profile, today)` draws every value *and every id*, so the same `--today` reproduces identical rows; a test compares content hashes across two fresh databases.
- Idempotent: if any student exists it does nothing (`--reset` empties the data tables first). Refuses `ENVIRONMENT=production`; requires `--password`/`SEED_PASSWORD`.
- One Argon2id hash is reused for all 16 seeded users per run (same password, one salt).

---

---

## 5. Phase-3 decisions (authentication and authorization)

### D-33 — One identical login failure; the real reason goes only to the audit log  · DECIDED

- **Simple:** A locked door that says "wrong key" for every reason — no key, wrong key, door closed for the night — so a burglar learns nothing. The caretaker (SUPER_ADMIN) can read the real reason in the logbook.
- **Technical:** Unknown email, wrong password, inactive user, locked account and bad/missing MFA code all return `401 INVALID_CREDENTIALS` with the same message. An Argon2 verification is always executed (a real hash of a throwaway string for unknown users) so response time does not reveal which emails exist. Reasons (`unknown_user`, `bad_password`, `inactive`, `locked`, `mfa_*`) are stored in `audit_logs.metadata.reason`. Lockout: `LOGIN_MAX_FAILURES` (5) consecutive failures lock the account for `LOGIN_LOCKOUT_MINUTES` (15); success resets the counter. Rate limits: `RATE_LIMIT_LOGIN` per IP+username and `LOGIN_IP_LIMIT_PER_MINUTE` per IP.
- **Trade-off:** an attacker can deliberately lock a known user out for 15 minutes. Accepted for v1 (admin can reset); revisit with CAPTCHA/backoff in Phase 10.

### D-34 — Refresh-token family with reuse detection; access token valid until it expires  · DECIDED

- **Simple:** Every time you swap your old pass for a new one, the old one is torn up. If someone shows up with a torn-up pass, we assume it was stolen and cancel the whole chain.
- **Technical:** Refresh token = 256-bit random, only its SHA-256 is stored (`refresh_tokens.token_hash`), rotated on every use (`replaced_by`), same `family_id`. Presenting a rotated/revoked token revokes the family and writes `AUTH_REFRESH_REUSE_DETECTED`. Cookie: `httpOnly; Secure (COOKIE_SECURE); SameSite=Strict; Path=/api/v1/auth`. `refresh` and `logout` also require header `X-CSRF-Protection: 1` (a cross-site form cannot set custom headers). Logout revokes the family.
- **Known limitation (deliberate):** after logout the *access* JWT (max 15 min) stays valid until `exp`, because there is no revocation list in v1. Deactivating a user is immediate (see D-35); logout is not. Recorded so it is not mistaken for a bug.

### D-35 — Actor cache: ≤60 s, in-process, invalidated on admin changes  · DECIDED

- **Technical:** Every request re-checks that the user is still active and re-reads their role and teacher classes. To avoid a query per call, `ActorCache` keeps the `Actor` for `ACTOR_CACHE_SECONDS` (default 30, hard cap 60 by validation). User deactivation, role change, password reset and class assignment call `cache.invalidate(user_id)`. **The database role always overrides the role claim in the JWT**, so a stolen/forged claim cannot escalate. Single-process only (same constraint as D-21); a multi-worker deployment would need a shared invalidation channel — listed in known gaps.

### D-36 — MFA design: restricted "pending" token; recovery codes in a new column  · DECIDED

- **Simple:** If your role must use a second lock but you have not set it up yet, you only get a visitor badge that opens the "set up your second lock" room and nothing else.
- **Technical:** `MFA_REQUIRED_ROLES` (empty in dev). A required-role user with no MFA gets `mfa_pending=true` access token, **no refresh cookie**, and `require()` rejects it everywhere except routes marked `allow_mfa_pending` (`/auth/me`, `/auth/logout`, `/auth/mfa/*`). `POST /auth/mfa/verify` finishes enrollment and upgrades the session. Users who already enabled MFA must send `mfa_code` (TOTP or a one-time recovery code) at login. TOTP secret is Fernet-encrypted (key derived from `APP_SECRET_KEY`); recovery codes are stored only as SHA-256 hashes in the new column `users.mfa_recovery_hashes` (migration 0003 — the original K1 schema had no place for them). Known gap: a TOTP code can be replayed within its 30-60 s window (no last-used-counter column).

### D-37 — Authorization is three layers, and a route must declare its permission  · DECIDED

- **Simple:** Layer 1: does your job title allow this kind of task? Layer 2: is *this particular file* in your drawer? Layer 3: which lines of the file may you read? And any new door built without a lock is bolted shut by default.
- **Technical:** (1) `ROLE_PERMISSIONS` (typed from K2) + `require(Permission...)`; (2) `scope_students/scope_classes/assert_can_access_*` — teachers only see classes in `Actor.assigned_class_ids`, out-of-scope = 404 identical to missing (D-20); (3) `project_fields(actor, resource, obj)` from the K2 field matrix — unknown resource denied, unknown field dropped, audited fields reported so services can call `audit.log_sensitive_read`. Deny-by-default (INV-8): an app-wide dependency rejects (`403 ROUTE_NOT_REGISTERED`) any route that is neither in `PUBLIC_ROUTES` nor declares `require(...)`. A test walks every route (including lazily-included routers, which FastAPI 0.162 stores as `_IncludedRouter`) and requires a row in the test matrix. Audit metadata uses a key allow-list; emails/JWT-like strings/nested objects are rejected (INV-9).
- **Gap-by-design:** `gender` is not in K2; kept admin-only.

### D-38 — Services flush, routes commit (except two-step actions)  · DECIDED

- **Simple:** Services fill in the form; the route is the one who hands it in. That way one request is one all-or-nothing transaction, and a failure halfway leaves no half-written form.
- **Technical:** Phase 4 services only `flush()`; the route calls `commit()` once. Exceptions: `pending_actions.confirm/cancel` and the auth services commit themselves because a FAILED/EXPIRED/TAMPERED outcome must be persisted even when the caller then gets an error. A failed confirm runs the real write inside `begin_nested()` so it leaves no partial rows (API-06).

### D-39 — `find_students` is one SQL statement (CTE chain), executed once per request  · DECIDED

- **Simple:** Instead of asking the database three questions and stitching the answers together in Python, we ask one long question. The advanced-search route also used to ask it twice (once to remember the search, once to answer); it now asks once.
- **Technical:** CTEs `base -> att -> fee -> joined -> matched -> totals -> page`, keyset on `admission_number` (no OFFSET). The attendance percentage is compared unrounded (D-30) and "no data" students are excluded from "below" but counted in `totals.no_attendance_data`. Role rules: attendance filters need `FIND_STUDENTS_ATTENDANCE`, fee filters `FIND_STUDENTS_FEES`, both together `FIND_STUDENTS_COMBINED`; output fields are projected per role. A query-count test caught the double execution (11 queries -> 9).

### D-40 — Payment idempotency and concurrency  · DECIDED

- **Technical:** `Idempotency-Key` header (8-100 chars `[A-Za-z0-9._:-]`) is required. Same key + same request -> `200` with `Idempotent-Replay: true` and the original body; same key + different payload or different user -> `409 IDEMPOTENCY_CONFLICT`. The invoice row is locked `FOR UPDATE`, then the key is re-checked after the lock, so two racing requests cannot both pass the overpayment check (tested with `asyncio.gather`). Invoice numbers come from an advisory-lock-protected counter. Pending-action confirms reuse the mechanism with key `pa-{action_id}` so a confirm can never pay twice.

### D-41 — Money and number parsing is strict and ASCII-only  · DECIDED

- **Technical:** `parse_money` accepts only `^-?[0-9]{1,12}(\.[0-9]{1,2})?$` (floats, exponents, `NaN`, separators, currency symbols refused). `\d` was replaced by `[0-9]` after a test showed Arabic-Indic digits (`"٣"`) were accepted by Python's Unicode-aware `\d`. The same fix applies to the class-name parser. JSON money is always a string (E4); `format_inr` does Indian grouping.

### D-42 — `tzdata` is a pinned runtime dependency  · DECIDED

- **Technical:** Windows and slim Docker images have no system time-zone database, so `ZoneInfo("Asia/Kolkata")` raised `ZoneInfoNotFoundError`. `tzdata` is pinned (2026.6) and recorded in DEPENDENCIES.md. "Today" is always `school_today(SCHOOL_TZ)`, never the server's UTC date.

### D-43 — Unknown record and missing record look identical (extends D-20)  · DECIDED

- **Technical:** A test found that an out-of-scope student gave `"Resource not found."` while a nonexistent one gave `"Student not found."`, which let a teacher tell the two apart. `assert_can_access_student/class` now raise the same `NotFoundError` message in both cases. Pending actions and result sets of another user are likewise `404` for everyone, including SUPER_ADMIN.

### D-44 — Postgres session settings: `jit=off`, `plan_cache_mode=force_custom_plan`; statement timeouts are 503  · DECIDED

- **Simple:** The database tried to "pre-assemble a custom machine" (JIT) for every big question, and spent more time assembling than answering. And after asking the same question five times it started reusing a generic answer sheet that was badly wrong for our "ignore this filter if empty" style. We switched both off. And if a question still takes too long, the user now gets a polite "try a narrower search" instead of a crash.
- **Technical:** Measured on the reference dataset (3,004 students, 662k attendance rows): `EXPLAIN (ANALYZE)` of the composite `find_students` showed `JIT Timing: Total 714 ms` of 1,330 ms execution. Separately, SQLAlchemy+asyncpg use server-side prepared statements; from the 6th execution PostgreSQL may switch to a generic plan, and for the `CAST(:x AS text) IS NULL OR col = :x` filters that plan exceeded `DB_STATEMENT_TIMEOUT_MS` (8 s) — the 6th identical call returned 500. Both are set per connection in `db/session.py`. A `DBAPIError` caused by a cancelled statement is now `503 QUERY_TIMEOUT` with `Retry-After`, not a 500.
- **Trade-off:** custom plans cost ~6 ms of planning per statement (the plan above reports 6.5 ms). Acceptable; revisit only if profiling shows planning dominates a hot, simple endpoint.

### D-45 — MCP server uses the low-level `Server`, validates inputs itself, and takes identity per call  · DECIDED

- **Simple:** The MCP server is a receptionist who never has keys of their own. Every request arrives with the visitor's badge (their access token); the receptionist shows the badge to the backend, hands back only what the backend gives, and shows each visitor only the menu their job allows.
- **Technical:** `mcp` 2.4.0 offers `MCPServer` (decorator style, schema from type hints) and the low-level `Server`. Neither documents `extra=forbid` for tool arguments or a per-caller tool list, so we use `Server` with `on_list_tools`/`on_call_tool` and our own `ToolInput` Pydantic models (`extra="forbid"`, patterns for money/admission numbers, bounded limits). Tool visibility = permissions returned by the backend `GET /auth/me` for the caller's token (same matrix as the API, never a client-supplied role); the backend still enforces every call, so a hidden tool called anyway gets `FORBIDDEN`/`NOT_FOUND` there. Identity sources: HTTP `Authorization` header; in-process request meta `bearer_token` (D-05); stdio env `MCP_ACCESS_TOKEN` only when there is no HTTP request.
- **Superset of K4 inputs:** K4 lists `class_id`/`student_id`/`invoice_id`; a model rarely knows UUIDs, so tools also accept `class` (e.g. "8A"), `admission_number`, `invoice_number` (exactly one of each pair). Students are never matched by name (E5). This required one small backend addition: `GET /invoices?invoice_number=`.
- **Deferred:** `create_report` and `get_report_status` are K4 tools but need the Phase 8 reports API. 15 of 17 tools exist; MCP-02 stays PARTIAL until Phase 8.

### D-46 — One persistent MCP session owned by its own task; hard 10 s deadline per backend call  · DECIDED

- **Technical:** `McpGateway` runs the in-process `Client` in a dedicated asyncio task (anyio cancel scopes must be exited by the task that entered them; pytest and FastAPI lifespans use different tasks). One session serves all calls; the caller token rides in request meta per call, so concurrent callers never share identity (tested with 32 interleaved calls). `BackendClient` wraps every attempt in `asyncio.timeout(10 s)` because `httpx` timeouts are not enforced by `ASGITransport`; GETs retry once on timeout/transport errors, POSTs never.
- **Error model:** `{ok:false, error:{code,message,retryable,correlation_id}}`. Backend 5xx detail is replaced by a fixed sentence; any unexpected exception becomes `INTERNAL_ERROR` with only the correlation id.

### D-47 — LLM behind a small provider interface; placeholder config never reaches the network  · DECIDED

- **Simple:** The brain is a plug. The school software only knows "give me text or a tool request"; today the plug can be a scripted actor (tests) or Gemini, tomorrow another vendor, with no change to the rules around it.
- **Technical:** `LLMProvider.generate()` is an async iterator of `TextDelta | ToolCallEvent | Usage | Finish`. `ScriptedProvider` records exactly what the model would have received, which is what the payload-inspection tests (AGT-14) read. `GeminiProvider` uses `google-genai` 2.33.0 (`generate_content_stream`, `parameters_json_schema`, automatic function calling **disabled** so only our orchestrator executes tools). `generate_with_retry` retries rate-limit/timeout/outage twice with jitter, only before anything was streamed. `is_placeholder()` makes empty or `your-...`/`change-me`/`set-from-...` keys and model names fail as `not_configured` locally.
- **D-19 stays open:** the official model-name page could not be fetched and no key exists, so `LLM_MODEL_FAST/STRONG` remain placeholders. The Gemini adapter has therefore **never been run against the real service**; that is stated in the gate report, not hidden.

### D-48 — The model sees a privacy-reduced view of tool output; the human sees the full table  · DECIDED

- **Simple:** The assistant gets a "name tag" version of each student (first name + admission number), never phone, address, notes or surname. The screen still shows full names, because the server draws that table itself.
- **Technical:** `safety.llm_view` drops contact/DOB/notes/parent fields, reduces `full_name` to the first name everywhere including free-text `summary` (a payload test found a surname leaking through `summary`; fixed), strips control/bidi characters and fake `<tool_data>` tags, and wraps data in `<tool_data tool=...>` which the system prompt declares to be data, not instructions (INV-6/7). `get_parent_details` contact data is never given to the model at all. `table` SSE events carry the full envelope rows for the UI.

### D-49 — Every number in an answer must trace to tool output; otherwise it is regenerated once, then replaced  · DECIDED

- **Simple:** After the model writes its answer, a checker compares every number, date and admission number with what the tools returned. If something is invented, the model gets one more try; if it fails again, the user gets a plain templated answer built only from the tool data.
- **Technical:** `checker.verify` allows numbers from tool views, the user's own message, and the fact header; plus rounding and sums/differences/percentages **of tool numbers only** (an early version also mixed in date digits, which let invented figures through; tightened after a unit test showed 19-2=17 passing). Streaming already happened, so the stream emits `retract`/`answer_replaced` events and the UI swaps the text. A prepared (unsaved) write cannot be described as done (AGT-08). Limits (AGT-07): 6 model steps, 8 tool calls (a batch over the limit runs nothing), 45 s deadline, output-token cap.
- **Limit of the idea:** it catches invented numbers, not wrong words. It is a safety net, not proof the model is accurate.

### D-50 — Chat endpoint: ownership checked before streaming; first event needs no LLM and no DB wait; buttons bypass the model  · DECIDED

- **Technical:** `POST /chat/messages` validates the session owner (404 for non-owners, D-20) and stores the user message **before** the stream starts, then yields `status` immediately (first byte), so PERF-05's 500 ms is independent of the provider. Confirm/Cancel events call the same `pending_actions` service as the REST endpoints and never reach the model. Assistant text and compact state (`chat_sessions.state`, migration 0004) are stored; tool rows and prompts never are. `CHAT_RETENTION_DAYS` is enforced by an hourly cleanup task; `DELETE /chat/sessions/{id}` removes a session and its messages. Per-stage timings are logged without payloads (`LOG_LLM_PAYLOADS=false`).
- **DB time is not separately timed:** tool time includes backend DB time; splitting it out would need tracing inside every backend call. Reported as such for PERF-10.

### D-51 — One reviewed SQL builder per template, run in a READ ONLY transaction with a statement timeout  · DECIDED

- **Technical:** the report spec is a Pydantic discriminated union (`extra="forbid"`); each template has exactly one parameterised query builder (`app/reports/queries.py`). Only allow-listed column keys and fixed fragments are ever interpolated (each is checked against the template's column list first); every value is a bound parameter. The query runs in its own session with `SET TRANSACTION READ ONLY` and `SET LOCAL statement_timeout`, and optionally on a second engine (`REPORT_DATABASE_URL`, a read-only DB role). The model can only send a *spec*; it can never send SQL (INV-1).
- **Why this (plain):** a report is "a question the school is allowed to ask". We keep a fixed list of questions, each written once by a human and tested against a calculator-style oracle. Even if the code had a bug, the database would refuse a write because the connection is read-only.

### D-52 — The job queue is a Postgres table; the API tries the job inline first  · DECIDED

- **Technical:** `POST /reports` creates the job already `PROCESSING` and probes the query with `LIMIT REPORT_SYNC_MAX_ROWS+1`. Up to the limit and within `REPORT_SYNC_TIMEOUT_SECONDS` the file is built in the request (HTTP 200, `COMPLETED`); otherwise the job goes to `QUEUED` with `attempts=0` and returns 202. Workers (`python -m app.worker`) claim with `FOR UPDATE SKIP LOCKED`, heartbeat every `REPORT_HEARTBEAT_SECONDS`, and `reclaim_stale` returns abandoned jobs to the queue (or fails them with `WORKER_LOST` once `REPORT_MAX_ATTEMPTS` is used up). Born-as-PROCESSING means no worker can steal the job during the inline attempt. No Redis/Celery (D-08).
- **Why this (plain):** most reports are small and should just appear. Big ones go on a to-do list that any number of helpers can take from without ever taking the same item twice, and if a helper falls asleep the item goes back on the list.

### D-53 — Disallowed columns are refused (403), not silently dropped; unknown columns are 422  · DECIDED

- **Technical:** each column carries a role allow-list and a `sensitive` flag (date of birth, parent name/phone are admin-only). Asking for a column your role cannot see returns `COLUMN_NOT_ALLOWED` naming the allowed set, and is audited as `REPORT_DENIED`; asking for a column that does not exist returns `UNKNOWN_COLUMN`. Defaults exclude sensitive columns.
- **Why this (plain):** silently handing back a smaller file would let someone believe the report is complete. A clear "you may not have that column" is honest and gives the audit log a record.

### D-54 — "Export those" stores a spec, not data: a result set is mapped to a report spec and re-authorised  · DECIDED

- **Technical:** `POST /reports {"result_set_id": ...}` loads the caller's own result set (404 for anyone else), maps the stored `FindSpec` to `ATTENDANCE_STUDENT` (attendance filters only) or `STUDENT_ATTENDANCE_AND_FEES` (fee filters present), and runs the normal pipeline, so role, column and scope checks apply again at export time (D-07). The model only passes the opaque id.
- **Why this (plain):** the chat never carries the list of children; it carries a ticket. The ticket is exchanged for a file only after the system checks again who is asking.

### D-55 — Downloads re-check the role and the file; files are private, random-named and expire  · DECIDED

- **Technical:** `GET /reports/{id}/download` returns 404 for non-owners (existence is not revealed), 410 once expired or if the file has vanished, 409 if not ready, and 403 + `REPORT_DENIED` audit if the owner's role no longer permits the template. Storage is a `FileStore` interface; `LocalFileStore` makes the directory `0700` and each file `0600` *before* writing, uses 128-bit random hex names, validates keys against a strict regex (no path traversal), never puts a path in a response or an error, and a periodic cleanup expires files and deletes orphans older than an hour. Responses are `attachment`, `no-store`, `nosniff`.
- **Why this (plain):** a download link is not a key. Each click is checked again, the file name cannot be guessed, and the file disappears on schedule.

### D-56 — Every text cell that could be read as a formula is neutralised and re-verified  · DECIDED

- **Technical:** values starting with `= + - @ \t \r \n` get an apostrophe prefix and are written with `write_string` (never `write`, which would parse them as formulas). After writing, `verify_workbook` reopens the file with openpyxl and fails the job if any cell is a formula or text still begins with a dangerous character. Percentages are stored as fractions with a `0.00%` format; money is stored as numbers with an Indian-grouping `₹` format.
- **Why this (plain):** a student whose name is `=HYPERLINK(...)` must show up as that text in Excel, never run as a command on the accountant's computer.

### D-57 — Streamlit holds the tokens server-side; the browser never receives the refresh cookie  · DECIDED

- **Technical:** each browser session has its own `Api` client object inside `st.session_state` (server memory). It keeps the short-lived access token and the refresh-token value read from the backend's `Set-Cookie`; it replays that value in a `Cookie` header only on `/auth/refresh` and `/auth/logout`. (A normal cookie jar refuses to replay a `Secure` cookie over the plain-HTTP service network, so we hold the value ourselves.) Refresh is single-flight behind a lock, so six parallel 401s cause exactly one rotation (otherwise the backend's reuse detection would revoke the family). The token is refreshed 30 s before expiry, a failed refresh signs the user out, and `FRONTEND_IDLE_MINUTES` (30) signs out idle sessions. `Api.__repr__` hides everything.
- **Why this (plain):** the browser only ever shows pictures of pages. The keys to the building stay in the Streamlit server's memory, so there is nothing in the browser's storage for a script to steal.
- **Trade-off:** server memory holds tokens for every open session; a Streamlit restart signs everyone out.

### D-58 — Everything the model or database says is rendered as inert text  · DECIDED

- **Technical:** `st.markdown` is never called with `unsafe_allow_html=True`, and `components.html`, `st.html`, `localStorage` and `sessionStorage` do not appear in the source (a test greps for them). `safe_markdown()` additionally removes remote images (tracking pixels), turns links into inert text, strips HTML tags, defuses `:color[...]` directives and `$` LaTeX. Tables are rendered with `st.dataframe` (cells are data, never HTML). Money columns are formatted with Indian grouping from strings, not floats.
- **Why this (plain):** a child's name or a model's answer could contain a trick such as a hidden picture or a link that runs code. We treat every such string as a label to read, never as something to execute (INV-7).

### D-59 — Confirm and Cancel call the pending-action endpoints directly; success needs the backend's word  · DECIDED

- **Technical:** the confirmation card (chat and attendance grid) calls `POST /pending-actions/{id}/confirm|cancel` with the user's token, never the model. The card says "saved" only when the response status is `CONFIRMED`; any other status or an error shows as failed/expired. The attendance grid starts everyone as PRESENT, sends only the exceptions to `POST /pending-actions` and then shows the same card (INV-5).
- **Why this (plain):** the screen must not claim success it has not been told about, and the chatbot must never be the one pressing "yes".

### D-60 — Security headers come from an nginx proxy; the CSP must allow Streamlit's own scripts  · DECIDED

- **Technical:** Streamlit cannot set response headers, so `frontend/deploy/default.conf.template` (nginx) adds CSP, `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, COOP/CORP and proxies the websocket. Honest weakness: Streamlit's bundle needs `'unsafe-inline'` and `'unsafe-eval'` in `script-src`, so the CSP is weaker than the strict one the React plan would have had. `scripts/check_headers.py` (`make check-headers`) verifies the headers and a Playwright test proves the websocket works through the proxy. HSTS is documented but only valid behind HTTPS.
- **Why this (plain):** a lock on the shop door (the proxy) is still useful even if the shop's own windows (Streamlit's scripts) cannot be fully shuttered.

### D-61 — Frontend tests run the real backend; known framework accessibility findings are listed, not hidden  · DECIDED

- **Technical:** `AppTest` (Streamlit's test runner) drives the real app against a real backend subprocess on a throwaway seeded database (created and dropped by the fixture), so login, navigation, quick-action chat, reports and the attendance confirm flow are end-to-end. Playwright + axe cover responsiveness (360 px and 1280 px), keyboard use, storage inspection, inert rendering, Hindi text and the proxy. axe reports two framework-owned `aria-allowed-attr` findings (`aria-expanded` on Streamlit's sidebar `<section>` and date-input `<div>`); these two exact nodes are allow-listed in the test, every other serious/critical finding fails it. We fixed the colour-contrast finding via the theme.
- **Why this (plain):** tests that talk to a fake backend prove very little; ours talk to the real one, and the two things we cannot fix are named in the report.

### D-62 — Override Streamlit's `pillow<13` cap to get the security fixes  · DECIDED

- **Technical:** Streamlit 1.65.0 (the latest release) requires `pillow<13`, but `pip-audit` reports 42 known vulnerabilities in every pillow 12.x (fixed in 13.0.0). `frontend/pyproject.toml` therefore sets `override-dependencies = ["pillow>=13.0.0,<14"]`. The app never processes images (no `st.image`, uploads limited to 1 MB), and the full frontend suite (68 tests, incl. the browser tests) passes on 13.0.0; the Docker image was built and its health endpoint answered with pillow 13.0.0. `pip-audit` on the frontend lockfile now says "No known vulnerabilities found".
- **Why this (plain):** the shop's supplier says "use the old lock"; the old lock is known to be pickable. We swapped it for the newer one and checked that the doors still open. Remove the override when Streamlit lifts the cap.

### D-63 — In-process metrics, token-gated `/metrics`, default security headers, hourly retention  · DECIDED

- **Technical:** `app/core/metrics.py` is a tiny Prometheus-text registry (no new dependency, no Redis; per process like the cache and rate limiter, D-21). Labels are low-cardinality only (route template, status class, template name, stage), never ids, names or SQL. `GET /metrics` is 404 unless `METRICS_TOKEN` is set, then needs the bearer token (constant-time compare); production refuses a token shorter than 24 characters. Middleware adds `nosniff`, `no-referrer`, `X-Frame-Options: DENY`, a restrictive CSP and `no-store` on `/api/` to every response. `app/services/retention.py` purges expired chat sessions, pending actions, result sets and old refresh tokens hourly (API loop and worker); the audit log is never purged.
- **Why this (plain):** a gauge on the wall that only the caretaker has the key to, doors that always carry the same locks, and a cleaner who takes out yesterday's rubbish but never the visitor book. `prometheus_client` would have been fine too; it was not worth a dependency for ~13 counters.
- **Trade-off:** metrics reset on restart and are not aggregated across several workers.

### D-64 — Demo evidence is executable (`tests/demo`) and writes `docs/DEMOS.md`  · DECIDED

- **Technical:** the 18 K9 scenarios run as pytest tests against the real backend on the seeded dev database; chat-driven ones use the scripted model (no key exists), so which tool is chosen is scripted while MCP, authorization, services, SQL, confirmation and reports are real. The last test writes the table (role, request, expected, actual, evidence). Demo 17 cites the PERF-08 worker run instead of re-running 50k rows.
- **Why this (plain):** a demo table typed by hand can drift from the code; a table produced by the tests cannot.
- **Limit:** naturally-phrased requests to a real model are NOT RUN (no key).

---

### D-65 — Gemini via Vertex AI (ADC) or API key; thinking level configurable  · DECIDED
Set `GOOGLE_CLOUD_PROJECT` to use Vertex AI with Application Default Credentials (no key in the repo); otherwise `GEMINI_API_KEY` as before. `LLM_THINKING_LEVEL` (default `low`) is passed as the model's thinking level.
**Why this?** The team uses a GCP project, and keys in env files are a leak risk. Measured on the live models: low thinking was faster and stopped the model from writing planning notes as its answer.

### D-66 — The agent loop cannot end silently or burn its steps  · DECIDED
(1) A tool-call history echo now includes every streamed part of the model turn, and function results go back with role `user` (Gemini's documented form). (2) An identical successful call is not re-run; tools are withheld so the model must answer. (3) After a permission refusal tools are withheld and the user gets an explanation. (4) The last step has no tools. (5) An empty model reply becomes an honest fallback message, never a blank turn.
**Why this?** Live runs showed the accountant's "pending fees above 10k" question calling the same tool six times and ending in STEP_LIMIT (5 of 5 runs), and teachers asking for fees getting an error and no words. A scripted model could not show this; only the real one did. Regression tests are in `tests/agent/test_agent_flow.py`.

## 4. Decision index

| ID | Decision | Phase it matters | Status |
|---|---|---|---|
| D-01 | Modular monolith | 1 | accepted |
| D-02 | Single tenant | 2 | accepted |
| D-03 | Async stack | 1–4 | accepted |
| D-04 | MCP via API boundary (in-process ASGI) | 6 | accepted |
| D-05 | Forward caller token | 3, 6, 7 | accepted |
| D-06 | Two-step writes | 4, 7, 9 | accepted |
| D-07 | Result sets = query spec | 4, 7 | accepted |
| D-08 | Postgres job queue | 8 | accepted |
| D-09 | XlsxWriter + openpyxl | 8 | accepted |
| D-10 | JWT + rotating refresh cookie | 3 | accepted |
| D-11 | LLMProvider interface | 7 | accepted |
| D-12 | Single orchestrator, composite tools | 4, 7 | accepted |
| D-13 | Attendance policy in settings | 2, 4 | accepted |
| D-14 | Session per class per day | 2, 4 | accepted |
| D-15 | Python 3.12 | 1 | decided |
| D-16 | Docs layout | 0 | decided |
| D-17 | Docker must be started | 1 | resolved in Phase 1 (Docker Desktop started, 29.9.3) |
| D-18 | MCP SDK v2 — read docs first | 6 | resolved in Phase 6 (mcp 2.4.0, D-45) |
| D-19 | Gemini model names unverified | 7 | open (no key, docs page unreachable; adapter never run live) |
| D-20 | 404 vs 403 policy | 3, 4 | accepted |
| D-21 | In-process TTL cache | 4, 5 | accepted |
| D-22 | One phase at a time | all | accepted |
| D-23 | Probes at root | 1 | decided |
| D-24 | Host DB port 15432, httpx2 for tests | 1 | decided |
| D-25 | uv + make + gitleaks tooling | 1 | decided |
| D-26 | Middleware owns last-resort 500 | 1 | decided |
| D-27 | Frontend = Streamlit (user decision) | 9 | decided |
| D-28 | Schema conventions (UUID, CHECK not ENUM, RESTRICT) | 2 | decided |
| D-29 | Discount guard = deferred trigger | 2 | decided |
| D-30 | Attendance % from records, unrounded | 2, 4 | decided |
| D-31 | API runs as DB owner in dev | 10 | open gap |
| D-32 | Seed: COPY, deterministic, idempotent | 2 | decided |
| D-33 | Identical login failure, audit has the reason | 3 | decided |
| D-34 | Refresh family reuse detection; access token lives to `exp` | 3 | decided |
| D-35 | Actor cache ≤60 s, DB role wins | 3, 4 | decided |
| D-36 | MFA pending token + recovery-code column | 3 | decided |
| D-37 | Three-layer authz + route registry | 3–7 | decided |
| D-38 | Services flush, routes commit | 4 | decided |
| D-39 | find_students single CTE, one execution | 4, 5 | decided |
| D-40 | Payment idempotency + row lock | 4 | decided |
| D-41 | Strict ASCII money/class parsing | 4 | decided |
| D-42 | tzdata pinned | 4 | decided |
| D-43 | Out-of-scope == missing (404) | 4 | decided |
| D-44 | jit=off, force_custom_plan, timeout -> 503 | 5 | decided |
| D-45 | MCP: low-level Server, own validation, per-call identity | 6 | decided |
| D-46 | One persistent MCP session; hard timeout | 6 | decided |
| D-47 | LLMProvider interface; placeholders never hit network | 7 | decided |
| D-48 | Model sees privacy-reduced view; UI gets full table | 7 | decided |
| D-49 | Answer checker + limits; retract/replace | 7 | decided |
| D-50 | Chat SSE design, buttons bypass model, retention | 7 | decided |
| D-51 | One SQL builder per template; READ ONLY txn + timeout | 8 | decided |
| D-52 | Postgres job queue; inline-first, SKIP LOCKED worker | 8 | decided |
| D-53 | Disallowed column = 403; unknown = 422 | 8 | decided |
| D-54 | Result set -> report spec, re-authorised | 8 | decided |
| D-55 | Download re-check; private random files; expiry | 8 | decided |
| D-56 | Formula neutralisation + reopen verification | 8 | decided |
| D-57 | Server-side tokens; refresh cookie never reaches browser | 9 | decided |
| D-58 | All model/DB text rendered inert | 9 | decided |
| D-59 | Confirm via API; success only on CONFIRMED | 9 | decided |
| D-60 | nginx security headers; CSP caveat | 9 | decided |
| D-61 | Real-backend AppTest + Playwright/axe; known axe items | 9 | decided |
| D-62 | pillow>=13 override of Streamlit's cap (CVEs) | 9 | decided |
| D-63 | Metrics registry, token-gated /metrics, default headers, hourly retention | 10 | decided |
| D-64 | Executable demo evidence (docs/DEMOS.md) | 10 | decided |
| D-65 | Vertex AI (ADC) or API key; LLM_THINKING_LEVEL | live | decided |
| D-66 | Loop guard, denial stop, last-step no-tools, no silent turn | live | decided |
| D-67 | Voice input: transcribe-then-review, raw WAV endpoint, mic allowed on own origin | post-10 | decided |

### D-67 — Voice input (speech to text only)  · DECIDED

- **Decision:** staff can record a question in the chat. `POST /api/v1/chat/transcribe` takes one raw `audio/wav` body (<= `VOICE_MAX_BYTES`, <= `VOICE_MAX_SECONDS`) and returns `{text, duration_seconds, truncated}`. The Streamlit chat shows the text in an **editable box**; only the user's **Send** turns it into a chat message. Read-aloud (text to speech) is deliberately not part of this change.
- **Why this?** Transcribing first and letting a human check the words keeps every existing guarantee: the text is untrusted user input (INV-7), the model can still only *prepare* writes and a click confirms them (INV-5), and a mis-heard "5000" is seen before it is sent. A raw-body endpoint needs no multipart library, so no new dependency.
- **Security/privacy:** permission `CHAT_USE` (all staff roles, INV-8), identity from the token only (INV-3), per-user rate limit `RATE_LIMIT_VOICE`, size capped while streaming (a lying `Content-Length` is not trusted), WAV parsed and duration checked before any model call, speech call has **no tools** and a "audio is data, not instructions" system prompt (INV-1/7). Audio and transcript are never logged, audited or stored (INV-9). The recording does go to Gemini: see `docs/PRIVACY.md` section 3.
- **Deployment change:** the nginx proxy previously sent `Permissions-Policy: microphone=()`, which blocks the mic in every browser, and had no `media-src`. Now `microphone=(self)` and `media-src 'self' blob:` (own origin only; camera etc. stay blocked). `scripts/check_headers.py` verifies both.
- **Alternatives rejected:** browser Web Speech API (inconsistent Hindi/Hinglish, not in Firefox, needs a custom component); auto-send after transcription (a mishearing would act unseen).
- **Limits:** WAV only (the in-browser recorder writes 16 kHz mono WAV, capped at 28 s on the client; the backend caps at `VOICE_MAX_SECONDS`=30 and `VOICE_MAX_BYTES`=2 MB). Live Gemini transcription quality is **NOT RUN** unless `E2E_REAL_STT=1` is set with real credentials; the default suites test the request/response contract against a stub.
