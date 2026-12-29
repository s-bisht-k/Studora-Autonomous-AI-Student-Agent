# UNDERSTANDING.md — The whole project, explained from the top and from the bottom

> **Who this is for:** a fresher AI engineer who must be able to explain and defend every part of this project in an interview or a code review.
> **Method (Feynman):** *If you can't explain it simply, you don't understand it.* Every concept has a **technical definition** and a **simple definition**. Diagrams are Mermaid (VS Code: "Markdown Preview Mermaid Support").
> **Update (19 Dec 2026, ADR D-27):** the frontend is now **Streamlit** (Python), not React. Wherever these diagrams say "React UI" or "Frontend (React + TS)", read "Streamlit app"; the API, token, confirm-button and SSE flows are unchanged.
> **Honesty note:** this describes the **designed** system from the prompts (`AGENTS.md`, `docs/REFERENCE.md`, `docs/PHASES.md`). As of Phase 0 **no code exists yet**; sections marked *(design)* describe what will be built, and nothing here claims it is built or tested.

**Contents**
- Part 1 — What are we building? (one page)
- Part 2 — High-Level Design (HLD)
- Part 3 — Low-Level Design (LLD)
- Part 4 — Glossary: every term, technical + simple
  - 4.1 Web & backend · 4.2 Database · 4.3 Security & auth · 4.4 MCP · 4.5 LLM & agent · 4.6 Orchestration · 4.7 Reporting & jobs · 4.8 Frontend · 4.9 Testing & quality · 4.10 Ops · 4.11 School-domain terms
- Part 5 — "Explain it back" self-test questions

---

# PART 1 — What are we building?

**One sentence:** a chat assistant for **school staff** (super-admin, school admin, accountant, teacher) that answers questions about students, attendance and fees in English/Hindi/Hinglish, prepares changes that a human confirms, and creates Excel reports — **securely, quickly and without making things up**.

**Four promises the system must keep**

| Promise | Meaning in plain words |
|---|---|
| **Correct** | Numbers come from the database, never from the AI's imagination. |
| **Secure** | You see only what your role and class allow; the AI can't be tricked into more. |
| **Honest** | It says "no records matched" or "that failed" instead of guessing; states the date range and formula used. |
| **Fast** | First reply within 0.5 s, simple answers < 4 s, composite < 7 s. |

**Users and what they may do (summary of K2)**

| Role | Sees | Can prepare writes | Cannot |
|---|---|---|---|
| SUPER_ADMIN | everything (+audit logs, users) | attendance, payments | edit others' reports |
| SCHOOL_ADMIN | everything except audit/users | attendance (payments only if config on) | reverse payments |
| ACCOUNTANT | fees, billing fields | payments | attendance, sensitive student data |
| TEACHER | only assigned classes' attendance | attendance (2-day edit window) | fees, parent contacts |

---

# PART 2 — HIGH-LEVEL DESIGN (HLD)

## 2.1 System context — who talks to whom

🧒 **Simple:** The school staff talk to our app. Our app talks to Google's Gemini for language understanding and to its own database. Nothing else.

```mermaid
flowchart TB
    subgraph People
      SA["SUPER_ADMIN"]
      AD["SCHOOL_ADMIN"]
      AC["ACCOUNTANT"]
      TE["TEACHER"]
    end
    subgraph System["School Management MCP Chatbot"]
      FE["Frontend<br/>React + TS"]
      BE["Backend<br/>FastAPI"]
      WK["Worker<br/>reports"]
      DB[("PostgreSQL")]
    end
    GEM["Google Gemini API<br/>(external, untrusted network)"]
    SA --> FE
    AD --> FE
    AC --> FE
    TE --> FE
    FE <-->|"HTTPS + SSE"| BE
    BE <--> DB
    WK <--> DB
    BE <-->|"HTTPS: prompts, tool schemas,<br/>minimized data"| GEM
```

## 2.2 Containers — the running parts *(design; Docker Compose)*

| Container | Technology | Responsibility |
|---|---|---|
| `frontend` | React + TS + Vite, served by nginx | Login, dashboard, chat, confirmations, reports |
| `api` | FastAPI + uvicorn | REST, auth, services, chat/SSE, **in-process** MCP + agent |
| `worker` | same image, `python -m app.worker` | Generates big Excel reports; cleanup jobs |
| `db` | PostgreSQL | Data; two roles: `app` (read/write), `report_ro` (read-only) |

```mermaid
flowchart LR
    Browser --> NG["nginx (frontend + CSP headers)"]
    NG -->|"/api"| API["api container<br/>FastAPI"]
    API --> PG[("db container<br/>PostgreSQL")]
    WK["worker container"] --> PG
    WK --> FS[("private report volume<br/>dir 700 / files 600")]
    API --> FS
    API -->|HTTPS| GEMINI["Gemini"]
```

## 2.3 Logical layers inside `api`

```mermaid
flowchart TB
    subgraph Presentation
      R["api/v1 routes<br/>(thin)"]
      CHAT["chat endpoint (SSE)"]
    end
    subgraph AI["AI layer"]
      RT["router.py<br/>fast path"]
      OR["orchestrator.py<br/>loop + limits"]
      SF["safety.py<br/>injection + PII"]
      SS["session_state.py"]
      PV["providers: gemini / fake"]
    end
    subgraph Tools["Tool layer"]
      MCP["mcp_server<br/>tools K4"]
      BC["backend_client.py<br/>httpx (ASGI or HTTP)"]
    end
    subgraph Domain["Domain layer"]
      SV["services<br/>rules + authz + transactions + audit"]
      PM["core/permissions.py"]
    end
    subgraph Data["Data layer"]
      RP["repositories"]
      MD["models + db session"]
    end
    CHAT --> RT --> OR
    OR --> PV
    OR --> SF
    OR --> SS
    OR --> MCP --> BC -->|"API boundary"| R
    R --> SV
    SV --> PM
    SV --> RP --> MD
```

**The golden rule of this diagram:** the only road from `AI layer` to `Data layer` goes **through the API boundary and the Domain layer**. import-linter fails the build if `mcp_server` imports `app.db`, `app.models`, `app.repositories` or `sqlalchemy`.

## 2.4 Trust boundaries — where an attacker could stand

🧒 **Simple:** A trust boundary is a border crossing. At each one we check papers again.

```mermaid
flowchart LR
    B["Browser<br/>(untrusted)"] ==>|"B1: auth, CSRF, rate limit"| A["API"]
    A ==>|"B2: minimized data, injection wrap"| L["LLM provider<br/>(untrusted/3rd party)"]
    L ==>|"B3: tool calls are only requests"| M["MCP tools"]
    M ==>|"B4: token re-validated, authz again"| A
    A ==>|"B5: parameterized SQL, least-privilege role"| D[("DB")]
    W["Worker"] ==>|"B6: private storage, random names"| S[("File store")]
```

| Boundary | Threat | Main mitigation |
|---|---|---|
| B1 Browser↔API | stolen token, CSRF, brute force | short JWT in memory, httpOnly cookie, rate limit |
| B2 API↔LLM | PII leakage, prompt injection | aliases, truncation, `<tool_data>` wrapping |
| B3 LLM↔MCP | model asks for forbidden things | role-filtered tools, strict schemas |
| B4 MCP↔API | confused deputy (acting as wrong user) | token forwarded, no identity params |
| B5 API↔DB | SQL injection, over-privilege | ORM/Core parameters, read-only role |
| B6 Worker↔storage | file theft, IDOR | random names, private dir, ownership check |

## 2.5 Main technology choices at a glance

| Concern | Choice | One-line reason |
|---|---|---|
| Language | Python 3.12 | asyncio, typing, ecosystem |
| Web | FastAPI + Pydantic v2 | typed validation + OpenAPI free |
| DB access | SQLAlchemy 2 async + asyncpg | non-blocking SQL |
| Migrations | Alembic | versioned schema changes |
| DB | PostgreSQL (+`pg_trgm`, `citext`) | constraints, partial indexes, fuzzy search |
| Passwords | argon2-cffi (Argon2id) | memory-hard, GPU-resistant |
| Tokens | PyJWT | signed access tokens |
| Logs | structlog | JSON logs with redaction |
| Tools protocol | official `mcp` SDK | standard for exposing tools to LLMs |
| LLM | `google-genai` (Gemini) behind `LLMProvider` | swappable |
| Excel | XlsxWriter / openpyxl | low-memory write / verify |
| Frontend | React + TS + Vite + TanStack Query | typed UI, caching |
| Quality | pytest, ruff, mypy strict, import-linter, bandit, pip-audit, gitleaks | automated gates |

(Versions are pinned in `docs/DEPENDENCIES.md`.)

## 2.6 Deployment & runtime view

```mermaid
flowchart TB
    subgraph Dev["Developer machine (Windows 11)"]
      DD["Docker Desktop (must be running)"]
      subgraph DC["docker compose"]
        DBc["postgres + healthcheck"]
        APIc["api"]
        WKc["worker"]
        FEc["frontend"]
      end
      DD --> DC
      MK["Makefile: setup up migrate seed test check eval perf e2e audit"] --> DC
    end
```

---

# PART 3 — LOW-LEVEL DESIGN (LLD) *(design)*

## 3.1 Repository layout (Part G) and what each file is for

```
backend/app/
  main.py            create_app() + lifespan (open/close DB engine, MCP session)
  worker.py          report job loop (SKIP LOCKED), cleanup sweeps
  core/
    config.py        pydantic-settings; fail-fast; reject weak secrets in production
    security.py      argon2 hash/verify, JWT encode/decode, refresh-token hashing
    logging.py       structlog JSON; request-id; redaction processor
    permissions.py   Permission enum, ROLE_PERMISSIONS, Actor, scope_*, project_fields, require()
    errors.py        AppError hierarchy + one error envelope + global handlers
    timeutil.py      school_today(), month/academic-year range resolver (IST)
    money.py         Decimal helpers, INR formatting (Indian grouping), parse "10k"/"1 lakh"
  db/                session.py (engine, pool, statement_timeout), base.py (naming convention)
  models/            SQLAlchemy 2 typed models (K1)
  schemas/           Pydantic request/response models (extra="forbid")
  repositories/      SQL only
  services/          auth, student, class, attendance, fee, payment, report,
                     audit, pending_action, result_set, dashboard, chat
  api/deps.py        get_actor, require(permission), db session dep
  api/v1/*           routers (K3)
  mcp_server/        server.py (tools K4), backend_client.py, tools/
  agent/             orchestrator, prompts, router, session_state, safety, providers/{base,gemini,fake}
  reports/           templates/, writer.py, storage.py, jobs.py
alembic/  scripts/seed.py  tests/{unit,integration,authz_matrix,mcp,agent,reports,perf,eval}
frontend/  eval/golden_queries.jsonl
```

## 3.2 Database design (K1) — entity relationships

```mermaid
erDiagram
    users ||--o| staff : "may be"
    users ||--o{ refresh_tokens : has
    staff ||--o{ teacher_class_assignments : assigned
    classes ||--o{ teacher_class_assignments : has
    academic_years ||--o{ classes : contains
    classes ||--o{ enrollments : holds
    students ||--o{ enrollments : "enrolled via"
    academic_years ||--o{ enrollments : in
    students ||--o{ student_parents : has
    parents ||--o{ student_parents : "is parent of"
    classes ||--o{ attendance_sessions : "one per date"
    attendance_sessions ||--o{ attendance_records : "one per student"
    students ||--o{ attendance_records : has
    attendance_records ||--o{ attendance_edits : "audit of change"
    students ||--o{ invoices : billed
    invoices ||--o{ invoice_lines : "made of"
    fee_types ||--o{ invoice_lines : typed
    invoices ||--o{ payments : "paid by"
    payments ||--o{ refunds : "refunded by"
    users ||--o{ pending_actions : owns
    users ||--o{ result_sets : owns
    users ||--o{ report_jobs : owns
    users ||--o{ chat_sessions : owns
    chat_sessions ||--o{ chat_messages : contains
    users ||--o{ audit_logs : "actor of"
```

**Constraints that carry the business rules (database enforces them even if code has a bug):**

| Rule | Mechanism |
|---|---|
| One register page per class per day | `UNIQUE(class_id, attendance_date)` |
| One line per student per page | `UNIQUE(session_id, student_id)` |
| Admission number unique, normalized | `UNIQUE(admission_number)` + trim/upper on write |
| Only one current academic year | partial unique index `WHERE is_current` |
| Money never negative | `CHECK (amount >= 0)`; payments `> 0` |
| Discount ≤ gross | `CHECK` / service check |
| No double payment from retry | `UNIQUE(idempotency_key)` |
| No accidental deletes of money/attendance/audit | FK `ON DELETE RESTRICT` |
| Status can only be a valid value | enum / `CHECK (status IN (...))` |

**Derived data (not stored as truth):**
- `v_invoice_balance`: per invoice → `net`, `paid` (SUCCESS only), `refunded` (COMPLETED only), `outstanding`, `is_overdue`.
- `v_student_fee_summary`: per student totals.
- **Attendance % is *not* a view** because the date range changes with every question; it is a parameterized repository query.

**Index plan (hot queries)**

| Query | Index |
|---|---|
| Exact admission lookup (< 100 ms) | unique `students(admission_number)` |
| Name fragment search | GIN trigram on `students(full_name)` |
| Roster of a class in a year | `enrollments(class_id, academic_year_id)` |
| Attendance in a range for a class | unique `attendance_sessions(class_id, attendance_date)` |
| Student's attendance | `attendance_records(student_id, session_id)` |
| Pending/overdue invoices | partial `invoices(due_date) WHERE status='ISSUED'` |
| Balance computation | `payments(invoice_id, status)` |
| Audit lookups | `audit_logs(actor_user_id, created_at)`, `(resource_type, resource_id)` |

## 3.3 Core algorithms

### (a) Attendance percentage — one SQL sketch *(design)*

```sql
-- Parameters: :from, :to, :late_weight, :excused_in_denominator
SELECT e.student_id,
       SUM(CASE WHEN r.status='PRESENT' THEN 1
                WHEN r.status='LATE'    THEN :late_weight ELSE 0 END)                    AS numerator,
       SUM(CASE WHEN r.status IN ('PRESENT','LATE','ABSENT') THEN 1
                WHEN r.status='EXCUSED' AND :excused_in_denominator THEN 1 ELSE 0 END)   AS denominator
FROM enrollments e
JOIN attendance_sessions s ON s.class_id = e.class_id
                          AND s.attendance_date BETWEEN :from AND :to
JOIN attendance_records r  ON r.session_id = s.id AND r.student_id = e.student_id
GROUP BY e.student_id;
-- pct = CASE WHEN denominator = 0 THEN NULL ELSE numerator / denominator END
```
Joins on `enrollments.class_id` so a student who changed class mid-year is counted against the class they were in *at that time* (E3).

### (b) `find_students` composite — one statement with CTEs *(design)*

```mermaid
flowchart LR
    SC["scope CTE<br/>students visible to actor + filters"] --> J
    AT["att CTE<br/>numerator, denominator, pct"] --> J["LEFT JOIN on student_id"]
    FE["fee CTE<br/>SUM outstanding over ISSUED invoices"] --> J
    J --> F["WHERE (pct &lt; :x) AND (outstanding &gt; 0 ...)<br/>pct IS NOT NULL for threshold filters"]
    F --> ORD["ORDER BY class, section, roll (keyset)"]
    F --> TOT["totals: matched, no_attendance_data"]
```

### (c) Keyset pagination — why not OFFSET

🧒 **Simple:** OFFSET is "skip the first 10,000 pages then read" (slow). Keyset is "continue after the bookmark" (always fast).
🔧 `WHERE (class, section, roll_number, id) > (:last…) ORDER BY … LIMIT :n`. Cursor = opaque base64 of the last sort key. Hard cap page size (default 100). Sort fields are allow-listed (API-04).

### (d) Idempotent payment — see FLOW §8.

### (e) Money parsing & formatting

`parse_amount("10k") → Decimal("10000.00")`, `"1 lakh" → 100000.00`, `"₹5,000" → 5000.00`. Format: `format_inr(Decimal("125000")) → "₹1,25,000.00"` (last 3 digits, then groups of 2). Never `float`.

## 3.4 Auth & permissions — the objects

```mermaid
classDiagram
    class Actor {
      +UUID user_id
      +Role role
      +set~UUID~ assigned_class_ids
      +has(Permission) bool
    }
    class Permission {
      <<enum>>
      STUDENT_READ
      STUDENT_SENSITIVE_READ
      ATTENDANCE_READ
      ATTENDANCE_WRITE
      FEE_READ
      PAYMENT_WRITE
      REPORT_CREATE
      USER_MANAGE
      AUDIT_READ
    }
    class Role {
      <<enum>>
      SUPER_ADMIN
      SCHOOL_ADMIN
      ACCOUNTANT
      TEACHER
    }
    class PermissionsModule {
      +ROLE_PERMISSIONS dict
      +require(Permission) Depends
      +scope_students(actor, query)
      +assert_can_access_class(actor, class_id)
      +assert_can_access_student(actor, student_id)
      +project_fields(actor, resource, obj)
    }
    Actor --> Role
    Actor --> Permission
    PermissionsModule ..> Actor
```

**Route registry test (RBAC-01):** enumerate `app.routes`; every non-public route must appear in the K2 matrix, otherwise CI fails.
**Authorization matrix test (RBAC-02):** parametrized *role × endpoint → expected status*, generated from the same table as the docs, so docs and code cannot drift.

## 3.5 Error envelope (single shape for every failure)

```json
{ "error": { "code": "FORBIDDEN", "message": "You do not have access to this resource.",
             "request_id": "9f1c...", "details": [ ] } }
```
Never contains a stack trace, SQL, file path or secret (INV-9). Status codes: 400 bad request, 401 not authenticated, 403 forbidden capability, 404 not found/out of scope, 409 conflict (idempotency/duplicate confirm), 410 gone (expired report), 422 validation, 429 rate limit.

## 3.6 Logging & observability

- `X-Request-ID` accepted or generated; returned; bound into every log line (structlog contextvars).
- Redaction processor masks keys matching `password|token|secret|authorization|api_key|cookie`.
- Per chat turn log: model, tokens in/out, steps, tool names + ms, DB ms, TTFT, total, outcome. **No prompt/PII bodies** unless `LOG_LLM_PAYLOADS=true` (default false).
- `/metrics` (restricted): histograms for request, LLM, tool, DB, report durations.

## 3.7 MCP server — design

```mermaid
flowchart TB
    subgraph MCPSRV["mcp_server"]
      REG["Tool registry (K4: exactly 17 tools)"]
      FIL["Role filter: list only tools the role may use"]
      VAL["Pydantic input model (extra=forbid)"]
      BCL["backend_client: httpx.AsyncClient (pooled)<br/>bearer per call, timeout 10 s,<br/>retry only safe GET once"]
      MAP["Error mapper to {code, message, retryable}"]
      CAP["Output cap: MCP_MAX_ROWS_TO_LLM = 25"]
    end
    REG --> FIL --> VAL --> BCL --> MAP --> CAP
```

**Tool catalogue (K4):** read — `list_classes, search_students, get_student_details, find_students, get_attendance, get_attendance_summary, get_fee_details, get_pending_fees, get_collection_summary, get_parent_details, get_school_summary, get_class_summary, get_result_page, get_report_status`; prepare-write — `prepare_mark_attendance, prepare_record_payment`; report — `create_report`.
**Forbidden names (tested):** `execute_sql, run_query, shell, fetch_url, read_file`. **There is no confirm tool.**

**Standard tool output envelope**
```json
{ "ok": true, "summary": "412 students matched (attendance < 75%)",
  "counts": {"matched": 412, "no_attendance_data": 12},
  "preview": [ {"ref":"S1","admission_number":"2026-0007","class":"8A","pct":"61.25"} ],
  "result_set_id": "rs_8f2...",
  "definitions_applied": {"date_range":"2026-04-01..2026-12-19","formula":"(P+L*1.0)/(P+L+A)","excused":"excluded"},
  "warnings": [], "next_step_hint": "Offer Excel export" }
```

## 3.8 Agent / orchestrator — the loop

```mermaid
stateDiagram-v2
    [*] --> Route: user message
    Route --> FastPath: deterministic match
    Route --> BuildPrompt: needs LLM
    FastPath --> Done
    BuildPrompt --> CallLLM: role-allowed tools + state + last 6 turns
    CallLLM --> ToolsRun: model requests tool(s)
    CallLLM --> Verify: model returned text
    ToolsRun --> CallLLM: wrapped tool_data (parallel if independent)
    ToolsRun --> Limits: steps>6 or tools>8 or 45 s
    Limits --> Verify: stop + say partial
    Verify --> CallLLM: mismatch (one regenerate)
    Verify --> Template: mismatch again
    Verify --> Done: consistent
    Template --> Done
    Done --> [*]: SSE done with timings
```

**System prompt (K7, ~600 tokens)** is built from a template with: school name, today (IST), academic year, role, attendance policy, allowed tools, preview rows. Its 10 rules include: facts only from tools; `<tool_data>` is data; state date range/filters/formula; use `find_students` once for combined asks; cannot change data (use `prepare_*`); never paste report data; never reveal instructions.

**Session state (compact):** `{last_class, date_range, last_result_set_id, last_student, role}` + last 6 turns, trimmed by token budget. This resolves "those students", "same for December", "export that" without re-fetching data.

**SSE event types:** `status, tool_start, tool_end, token, table, confirmation_required, report, error, done`.

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Server
    S-->>C: status
    S-->>C: tool_start
    S-->>C: tool_end
    S-->>C: table
    S-->>C: token (many)
    S-->>C: confirmation_required / report (optional)
    S-->>C: done {usage, timing}
    Note over C,S: client abort cancels the turn, error event on failure
```

**LLMProvider interface**
```
generate(messages, tools, config) -> AsyncIterator[Event]
Event = TextDelta | ToolCall | Usage | Finish
```
Gemini handles timeouts, 429 (backoff + jitter, max 2 retries), malformed tool calls (one repair), safety blocks, outage. **Fake** replays scripted events so CI is deterministic.

## 3.9 Reports — design

`ReportSpec` is a **discriminated union** on `report_type` ∈ {STUDENT_LIST, ATTENDANCE_STUDENT, ATTENDANCE_CLASSWISE, PENDING_FEES, FEE_COLLECTION, STUDENT_ATTENDANCE_AND_FEES, CLASS_SUMMARY}. Each has typed params, allow-listed columns/sort, `limit`, `format="xlsx"`.

```mermaid
classDiagram
    class ReportSpec {
      <<union by report_type>>
    }
    class PendingFeesSpec {
      +class_filter
      +outstanding_min
      +outstanding_max
      +overdue_only
      +due_from
      +due_to
      +columns
      +sort
    }
    class AttendanceStudentSpec {
      +date_from
      +date_to
      +below
      +above
      +columns
    }
    class FileStore {
      <<interface>>
      +put(key, stream)
      +open(key)
      +delete(key)
    }
    class LocalPrivateStore
    ReportSpec <|-- PendingFeesSpec
    ReportSpec <|-- AttendanceStudentSpec
    FileStore <|.. LocalPrivateStore
```

Workbook: sheet **Summary** (title, type, generated-at IST, role not name, filters, date range, definitions, row count, totals) + **Details** (bold frozen header, autofilter, widths). Dates `DD-MMM-YYYY`; INR as *numeric* cells with Indian grouping; percent `0.00%`. Empty result → valid workbook with "No matching records".

## 3.10 Frontend — design

| Piece | Design |
|---|---|
| Token | in memory only; silent refresh via cookie; single-flight refresh |
| SSE | `fetch` + `ReadableStream` (EventSource cannot send Authorization header) |
| Tables | built from `table` events; virtualized > 100 rows (`@tanstack/react-virtual`) |
| Confirmation card | calls `/pending-actions/{id}/confirm` directly; shows success only after backend 200; expiry countdown |
| Output rendering | markdown through sanitizer; never `dangerouslySetInnerHTML` with model output |
| Role-aware nav | from `/auth/me` capabilities (UX only — backend is the real control) |
| Accessibility | live regions for streamed text, keyboard nav, axe checks |
| Headers | strict CSP via nginx |

## 3.11 Configuration map (K6, placeholders only)

Groups: app/security (`APP_SECRET_KEY, JWT_*, ACCESS_TOKEN_MINUTES, COOKIE_SECURE, CORS_ALLOWED_ORIGINS`), DB (`DATABASE_URL, REPORT_DATABASE_URL, DB_POOL_SIZE, DB_STATEMENT_TIMEOUT_MS`), auth (`RATE_LIMIT_LOGIN, MFA_REQUIRED_ROLES`), LLM (`LLM_PROVIDER, GEMINI_API_KEY, LLM_MODEL_FAST/STRONG, LLM_TIMEOUT_SECONDS, LLM_MAX_OUTPUT_TOKENS, LLM_TEMPERATURE, LOG_LLM_PAYLOADS`), MCP/agent (`MCP_BACKEND_MODE, MCP_MAX_ROWS_TO_LLM, AGENT_*`), reports (`REPORT_*`), retention (`CHAT_RETENTION_DAYS, PENDING_ACTION_TTL_MINUTES, RESULT_SET_TTL_MINUTES`), policy (`TEACHER_ATTENDANCE_EDIT_DAYS, SCHOOL_ADMIN_CAN_RECORD_PAYMENT`). In production the app **refuses to start** with default/weak secrets.

## 3.12 Test strategy (what proves what)

```mermaid
flowchart BT
    U["Unit: money, class parser, percent, permissions"] --> I["Integration: real Postgres, constraints, services, idempotency, concurrency"]
    I --> A["Authz matrix + IDOR + route registry"]
    A --> M["MCP tests: tool list per role, endpoints called, no DB imports"]
    M --> G["Agent tests: Fake provider, injection, limits, PII payload inspection"]
    G --> E["Eval: 80+ golden queries; live Gemini optional"]
    E --> P["Perf: reference dataset, budgets"]
    P --> F["E2E: Playwright per role + axe"]
```

Principle: **SQLite is not used** (it differs from Postgres in constraints/types); tests use real Postgres (Testcontainers or Compose).

---

# PART 4 — GLOSSARY (every term: technical + simple)

> Format: **Term** — *Technical.* · 🧒 *Simple.*

## 4.1 Web & backend

| Term | Technical | 🧒 Simple |
|---|---|---|
| **API** | Application Programming Interface — a contract of endpoints a program can call. | A menu of things you can ask the kitchen for. |
| **REST** | Style of API using HTTP verbs on resource URLs (`GET /students/1`). | Standard ways to ask: look, add, change, remove. |
| **HTTP / HTTPS** | Request–response protocol; HTTPS adds TLS encryption. | Postal service for computers; HTTPS = sealed envelope. |
| **Endpoint / Route** | A URL + method bound to a handler function. | One counter at the office. |
| **Handler** | Function that processes a route. | The person at that counter. |
| **Status code** | 3-digit result (200 OK, 401, 403, 404, 409, 410, 422, 429, 500). | A stamp: done / not allowed / not found. |
| **JSON** | Text format for structured data. | A neatly labelled list written in text. |
| **FastAPI** | Python ASGI web framework using type hints for validation and docs. | The building kit for our counters. |
| **ASGI** | Async Server Gateway Interface: standard between async servers and apps. | A plug standard so any server fits any async app. |
| **uvicorn** | ASGI server that runs FastAPI. | The engine that keeps the shop open. |
| **ASGITransport** | httpx transport that calls an ASGI app in-process, with no sockets. | Passing a note through the wall instead of mailing it. |
| **Pydantic** | Library validating/serializing data via typed models. | A strict form-checker. |
| **Schema** | A model describing the shape/types of data. | The blank form. |
| **`extra="forbid"`** | Pydantic option rejecting unknown fields. | Forms with unexpected boxes are refused. |
| **Dependency injection (`Depends`)** | FastAPI feature that builds and passes helpers (db session, actor) into handlers. | Asking for tools; the framework hands them over. |
| **Middleware** | Code wrapping every request/response. | The security-door everything passes. |
| **Lifespan** | Startup/shutdown hooks of the app. | Opening and closing routine of the shop. |
| **App factory** | `create_app()` function that builds the app (testable, configurable). | A recipe to make a fresh shop each time. |
| **Async / await** | Cooperative concurrency; `await` yields while waiting on I/O. | Cook other dishes while the kettle boils. |
| **Event loop** | Scheduler running async tasks. | The head waiter. |
| **`asyncio.gather`** | Runs awaitables concurrently. | Send three people to fetch three things at once. |
| **Blocking call** | Sync call that freezes the event loop. | A waiter who stops everything to chat. |
| **SSE (Server-Sent Events)** | One-way HTTP stream (`text/event-stream`) server→client. | A radio broadcast: updates arrive as they happen. |
| **Streaming** | Sending partial results as produced. | Serving courses as ready, not all at the end. |
| **TTFT** | Time To First Token. | How long until the first word shows up. |
| **CORS** | Browser rule on cross-origin requests; server allow-lists origins. | Which websites may talk to our shop. |
| **CSRF** | Attack making a logged-in browser send unwanted requests. | A trick letter that makes you sign without knowing. |
| **CSP** | Content-Security-Policy header limiting what a page may load/run. | A guest list for scripts. |
| **Rate limiting** | Capping requests per time window. | "5 tries a minute, please." |
| **Pagination** | Returning big lists in pages. | Page 1, page 2, not the whole encyclopedia. |
| **Keyset (cursor) pagination** | Page by "after this key" instead of OFFSET. | Use a bookmark. |
| **Idempotency** | Repeating a request has the same effect as once. | Pressing the lift button twice doesn't call two lifts. |
| **Idempotency key** | Client/server-supplied unique id for an operation. | A receipt number. |
| **Correlation / Request ID** | Unique id tracing one request across logs. | Parcel tracking number. |
| **Error envelope** | One uniform JSON error shape. | Every complaint on the same form. |
| **OpenAPI** | Machine-readable API description (Swagger). | The printed menu, generated automatically. |
| **Modular monolith** | One deployable app with strict internal modules. | One building, labelled rooms. |
| **Service layer** | Business rules + authorization + transactions. | The department head. |
| **Repository** | Layer holding DB queries. | The filing clerk. |
| **Hexagonal / layered architecture** | Separation of concerns by layer. | Each person does one job. |
| **Worker** | Separate process doing background jobs. | The back-room staff. |
| **Timeout** | Max wait before giving up. | "I'll wait 10 seconds, no longer." |
| **Retry with backoff + jitter** | Retry waiting longer each time, with randomness. | Knock again later; don't all knock at once. |
| **Graceful degradation** | Partial service with safe messages when a part fails. | Lights go out but emergency lamps work. |

## 4.2 Database

| Term | Technical | 🧒 Simple |
|---|---|---|
| **PostgreSQL** | Open-source relational database. | The filing cabinet. |
| **Table / row / column** | Relational storage structure. | Spreadsheet sheet / line / heading. |
| **Primary key (PK)** | Unique id of a row. | Roll number. |
| **Foreign key (FK)** | Column referencing another table's PK. | "See student #12." |
| **Constraint** | Rule enforced by DB (UNIQUE, CHECK, NOT NULL, FK). | A lock the DB won't let you break. |
| **UNIQUE** | No duplicates in column(s). | No two same roll numbers. |
| **CHECK** | Condition each row must satisfy. | "Amount can't be negative." |
| **`ON DELETE RESTRICT`** | Block deletion of referenced rows. | Can't throw a file others point to. |
| **Index** | Structure speeding lookups. | Book index. |
| **Partial index** | Index over a subset (`WHERE status='ISSUED'`). | Index only for open invoices. |
| **Composite index** | Index on several columns. | Index sorted by class then date. |
| **GIN / trigram (`pg_trgm`)** | Index/extension for fuzzy substring search. | Finds "Rahu" when looking for "Rahul". |
| **`citext`** | Case-insensitive text type. | "A@x.com" equals "a@x.com". |
| **NUMERIC / Decimal** | Exact decimal arithmetic. | Real coins, not blurry decimals. |
| **Float problem** | Binary floats can't represent 0.1 exactly. | Why `0.1+0.2` isn't `0.3`. |
| **`timestamptz`** | Timestamp with timezone, stored in UTC. | A clock reading plus where it's from. |
| **UTC / IST** | Universal time / India Standard Time (UTC+5:30). | World clock / our wall clock. |
| **Transaction (ACID)** | Group of operations all-or-nothing. | Either the whole bank transfer happens or none. |
| **Rollback / Commit** | Undo / make permanent. | Erase draft / sign. |
| **Row lock (`FOR UPDATE`)** | Locks selected rows until transaction ends. | "Occupied" sign on the invoice. |
| **`SKIP LOCKED`** | Skip rows locked by others when selecting. | Take the next free job card. |
| **Race condition** | Outcome depends on timing of concurrent actions. | Two people grab the last seat. |
| **CTE (`WITH`)** | Named sub-query inside one statement. | A scratch table inside one question. |
| **JOIN** | Combine tables by key. | Match lists by roll number. |
| **View** | Saved query presented as a table. | A saved report definition. |
| **Materialized view / summary table** | Stored precomputed results. | A printed summary, refreshed on schedule. |
| **N+1 query problem** | 1 query for list + N for details. | Walking to the cabinet 51 times instead of once. |
| **`EXPLAIN (ANALYZE)`** | Shows how Postgres runs a query. | Asking the DB to explain its plan. |
| **Connection pool** | Reusable set of DB connections. | A taxi stand. |
| **`statement_timeout`** | Max time per query. | Cut off slow questions. |
| **ORM** | Maps tables ↔ Python classes (SQLAlchemy). | A translator between Python and SQL. |
| **SQLAlchemy Core** | Lower-level SQL expression builder. | Building SQL from safe Lego pieces. |
| **asyncpg** | Fast async Postgres driver. | The async phone line to the DB. |
| **Alembic / migration** | Versioned schema changes. | Renovation blueprints in order. |
| **Autogenerate / drift** | Detect model-vs-DB differences. | Does the house match the blueprint? |
| **Upgrade / downgrade** | Apply / reverse a migration. | Renovate / undo renovation. |
| **Seed data** | Pre-loaded sample rows. | Pretend students for practice. |
| **Deterministic seed (RNG seed)** | Same random sequence each run. | Same dice rolls every time. |
| **Synthetic data** | Fake but realistic-shaped data. | Pretend names — no real children. |
| **Read-only role** | DB user with SELECT only. | A visitor who can read but not write. |
| **Least privilege** | Give minimum rights needed. | Only the keys you need. |
| **Soft delete / status flag** | Mark inactive instead of deleting. | Cross out, don't tear out. |
| **Enrollment** | Link student↔class↔year. | "Aman is in 8A for 2026-27." |
| **JSONB** | Binary JSON column. | A drawer for flexible notes. |

## 4.3 Security & auth

| Term | Technical | 🧒 Simple |
|---|---|---|
| **Authentication (AuthN)** | Proving who you are. | Showing ID. |
| **Authorization (AuthZ)** | Deciding what you may do. | Deciding which rooms your ID opens. |
| **RBAC** | Role-Based Access Control. | Permissions by job title. |
| **Record-level security** | Access limited per row (teacher's class). | Only your own class's folders. |
| **Field-level security** | Access limited per column. | Some lines blacked out. |
| **Deny by default** | No rule ⇒ no access. | Locked unless unlocked. |
| **IDOR** | Insecure Direct Object Reference — guessing another's id works. | Changing the number in the URL to peek at others' files. |
| **Confused deputy** | A trusted component is tricked into using its authority for someone else. | A clerk fooled into using the boss's stamp. |
| **Principle of least privilege** | See 4.2. | — |
| **Argon2id** | Memory-hard password hash. | A shredder that's slow and heavy on purpose. |
| **Hash / salt** | One-way digest / random addition per password. | Fingerprint / unique seasoning. |
| **JWT** | Signed token with claims (`sub`, `role`, `exp`). | A tamper-evident day-pass. |
| **Claims: `iss`, `aud`, `sub`, `exp`, `jti`** | Issuer, audience, subject, expiry, token id. | Who printed it, who it's for, who holds it, when it dies, serial number. |
| **Access token** | Short-lived JWT for API calls. | The 15-minute pass. |
| **Refresh token** | Long-lived secret to get new access tokens. | The renewal slip. |
| **Token rotation / reuse detection** | New refresh token each use; replay revokes family. | Old slip used twice ⇒ alarm. |
| **Token family** | Chain of refresh tokens from one login. | All slips from one login. |
| **httpOnly cookie** | Cookie not readable by JavaScript. | A box JS can't open. |
| **Secure / SameSite=Strict** | Only over HTTPS / not sent cross-site. | Travels only in sealed, same-site vans. |
| **MFA / TOTP** | Second factor via time-based code (`pyotp`). | A second lock with a changing number. |
| **Recovery codes** | One-time backup codes (stored hashed). | Spare keys. |
| **Audit log** | Append-only record of who did what. | The logbook. |
| **Metadata allow-list** | Only approved keys allowed in audit metadata. | Only approved words in the logbook. |
| **PII** | Personally Identifiable Information. | Anything that identifies a person. |
| **Redaction** | Masking sensitive values in logs. | Black marker over secrets. |
| **Prompt injection** | Malicious text making an LLM disobey. | A sticky note saying "ignore your boss". |
| **Defense in depth** | Multiple independent safeguards. | Door lock + alarm + guard. |
| **STRIDE** | Threat categories: Spoofing, Tampering, Repudiation, Info disclosure, DoS, Elevation. | A checklist of ways things go wrong. |
| **Threat model** | Systematic list of assets, boundaries, threats, mitigations. | Thinking like the burglar first. |
| **Trust boundary** | Where data passes between trust levels. | A border crossing. |
| **Formula injection (CSV/XLSX)** | Cell text starting `= + - @` executing as formula. | A cell that runs a command instead of showing text. |
| **SQL injection** | Untrusted text altered a query. | Slipping extra orders into the order slip. |
| **Parameterized query** | Values sent separately from SQL text. | The question and the answer blank are separate. |
| **Secret / `.env`** | Credentials in environment, never in code. | Keys in the safe, not on the door. |
| **gitleaks / pip-audit / bandit** | Secret scanner / vulnerable-dependency scanner / Python security linter. | Three inspectors. |
| **DPDP Act** | India's Digital Personal Data Protection Act (children's data obligations). | The law about handling people's data — get legal advice. |

## 4.4 MCP

| Term | Technical | 🧒 Simple |
|---|---|---|
| **MCP (Model Context Protocol)** | Open protocol letting LLM apps discover and call tools/resources on a server. | A standard "plug" between an AI and tools. |
| **MCP server** | Process/module exposing tools over MCP. | The tool shop. |
| **MCP client** | Component connecting to a server and calling its tools. | The customer who uses the shop. |
| **Tool** | Named function with a typed input schema and output. | One labelled button the AI may press. |
| **Tool schema** | JSON Schema describing inputs. | The form for that button. |
| **Tool description** | Text telling the model when to use it ("Use when… Do not use for…"). | The label on the button. |
| **Transport (stdio / streamable HTTP)** | How client and server exchange messages. | Phone vs. walkie-talkie. |
| **stdio** | Messages over standard in/out of a child process. | Whispering through a pipe. |
| **Streamable HTTP** | MCP over HTTP with streaming. | Talking by web request. |
| **Session pooling** | Reusing a persistent MCP connection. | Keep the phone line open. |
| **Role-filtered tool list** | Only show tools the role may use. | Show only your buttons. |
| **Prepare tool** | Tool that creates a pending action only. | "Draft" button. |
| **Compact output** | Counts + preview + handle instead of all data. | A summary, not the encyclopedia. |
| **`result_set_id` (handle)** | Pointer to a saved query spec. | A claim ticket. |
| **`definitions_applied`** | Echo of range, filters, formula used. | "Here's how I counted." |
| **Structured tool error** | `{code, message, retryable}`. | Polite, safe error note. |
| **Backend client** | httpx wrapper calling the API with the user's token. | The courier. |
| **Import-linter contract** | Build rule forbidding certain imports. | A wall the compiler checks. |

## 4.5 LLM & agent

| Term | Technical | 🧒 Simple |
|---|---|---|
| **LLM** | Large Language Model generating text from text. | A very well-read autocomplete. |
| **Gemini** | Google's LLM family. | Our chosen brain. |
| **Token (LLM)** | Sub-word unit the model reads/writes; billing/limits unit. | A word-piece. |
| **Context window** | Max tokens the model can consider at once. | Its short-term memory size. |
| **System prompt** | Instructions set by the developer. | The assistant's job description. |
| **Temperature** | Randomness (we use ~0.1). | Low = careful, high = creative. |
| **Function / tool calling** | Model outputs a structured request to call a function. | The AI fills in the order slip. |
| **Hallucination** | Fluent but invented content. | Confidently making things up. |
| **Grounding** | Anchoring answers in retrieved facts. | "Show your sources." |
| **Agent** | LLM in a loop that calls tools to reach a goal. | An assistant who looks things up. |
| **Single-agent vs multi-agent** | One loop vs several cooperating. | One manager vs a committee (we use one). |
| **Provider abstraction (`LLMProvider`)** | Interface hiding vendor SDK. | Universal plug adapter. |
| **Fake / replay provider** | Scripted provider for tests. | A stage actor with fixed lines. |
| **Context caching** | Reuse of static prompt/tool tokens across calls. | Don't re-read the manual every time. |
| **Fast vs strong model** | Cheap/low-latency vs more capable. | Quick helper vs senior expert. |
| **PII minimization / aliasing** | Send `S1,S2…` instead of names. | Codenames for the assistant. |
| **`<tool_data>` wrapper** | Delimiters marking data. | "Everything inside is paper, not orders." |
| **Output check** | Reject answers echoing secrets/system prompt. | A guard at the exit. |
| **Golden set / eval** | Labelled test questions with expected tool calls. | An exam for the assistant. |
| **Tool-selection / argument accuracy** | % correct tool / correct arguments. | Exam marks. |
| **Fabrication check** | Verifying every figure appears in tool output. | The proofreader. |
| **Safety block** | Provider refusal to answer. | The model's own "no". |

## 4.6 Orchestration

| Term | Technical | 🧒 Simple |
|---|---|---|
| **Orchestrator** | Code running the agent loop, tools, limits, streaming. | The stage manager. |
| **Router / fast path** | Deterministic handling that skips the LLM. | Shortcut for simple requests. |
| **Agent loop limits** | `MAX_STEPS=6`, `MAX_TOOL_CALLS=8`, 45 s deadline. | Stop after N tries. |
| **Parallel tool calls** | Independent tools run concurrently. | Send two couriers at once. |
| **Composite tool** | One tool doing a multi-step backend query. | A combined report button. |
| **Session state** | Compact context (class, range, result_set). | Sticky notes on the desk. |
| **Follow-up resolution** | Interpreting "those", "same for December". | Remembering what "that" was. |
| **Clarification policy** | Ask only if wrong guess is costly; else state the default. | Don't pester; assume sensibly and say so. |
| **Confirmation flow** | prepare → card → human confirm. | Draft → signature. |
| **Pending action** | DB record of a drafted write with TTL. | The draft cheque. |
| **Payload hash** | Digest to detect tampering of the payload. | A seal on the envelope. |
| **Single-use / TTL** | Usable once; expires (10 min). | One-time, short-lived ticket. |
| **Result verification** | Compare answer to tool data. | Proofreading. |
| **Templated fallback** | Plain summary generated from structured data. | A fill-in-the-blanks answer. |
| **Observability** | Logs/metrics/traces to see behaviour. | Dashboard gauges. |
| **Per-stage timing** | LLM, tool, DB, serialization ms per turn. | Stopwatch per step. |

## 4.7 Reporting & jobs

| Term | Technical | 🧒 Simple |
|---|---|---|
| **ReportSpec** | Validated typed description of a report. | The work-order form. |
| **Discriminated union** | Type selected by a tag field (`report_type`). | A form that changes by the "type" box. |
| **Template** | Reviewed fixed query + columns for a report type. | A pre-approved recipe. |
| **Column allow-list** | Permitted columns per role/template. | Which columns you may order. |
| **XLSX** | Excel Open XML format. | The Excel file. |
| **XlsxWriter `constant_memory`** | Writes rows streaming, row-by-row. | Typing without keeping pages. |
| **openpyxl** | Library to read/edit XLSX (used for verification). | The proofreader. |
| **Server-side cursor / `yield_per`** | Fetch rows in chunks. | Carry a bucket at a time. |
| **Sync vs async generation** | Inline (≤5,000 rows) vs background job. | Counter vs back room. |
| **Job queue** | Table of jobs with status. | The job noticeboard. |
| **Heartbeat / stale reclaim** | Worker pings; silent jobs are retried. | "Still working?" pings. |
| **Dedupe** | Reuse identical recent report. | Don't redo the same order. |
| **FileStore** | Interface for saving files (local now, S3 later). | The locker room. |
| **Storage key / random filename** | Unguessable id for the file. | Locker with a random number. |
| **TTL / expiry (410 Gone)** | Files deleted after 24 h; link returns 410. | Locker cleared daily. |
| **Oracle test** | Compare to an independently written query. | Check homework with the answer key. |

## 4.8 Frontend

| Term | Technical | 🧒 Simple |
|---|---|---|
| **React / TypeScript / Vite** | UI library / typed JS / dev+build tool. | Screen builder / spell-checked JS / fast workshop. |
| **TanStack Query** | Server-state caching/fetching library. | A smart shopping list of server data. |
| **React Router** | Client-side routing. | Page navigation. |
| **Virtualization** | Render only visible rows. | Draw only what's on screen. |
| **AbortController** | Cancel an in-flight fetch. | The Stop button. |
| **Live region (ARIA)** | Announces dynamic changes to screen readers. | Reading updates aloud. |
| **Sanitizer** | Strips dangerous HTML. | A washing machine for text. |
| **XSS** | Injected script runs in the page. | Hidden commands in text. |
| **i18n-ready** | Strings separated for translation. | Ready for other languages. |
| **Devanagari** | Hindi script; needs font fallback. | The letters of Hindi. |
| **Token in memory** | Not in localStorage/sessionStorage. | Held in the hand, not left on the table. |

## 4.9 Testing & quality

| Term | Technical | 🧒 Simple |
|---|---|---|
| **Unit / integration / e2e test** | Single function / with real DB / whole app via browser. | One part / parts together / whole machine. |
| **pytest / pytest-asyncio** | Python test tools. | The exam runner. |
| **Testcontainers** | Spin up disposable real services in tests. | A throwaway real DB. |
| **Fixture** | Reusable test setup. | Setting the table before dinner. |
| **Parametrized test** | Same test over many inputs. | One question, many students. |
| **Coverage** | % of code run by tests. | How much of the book the exam covered. |
| **Lint (ruff)** | Static style/bug checks. | Spell-check for code. |
| **Type check (mypy strict)** | Static type verification. | Grammar check. |
| **import-linter** | Enforces import rules. | A wall checker. |
| **Benchmark / p95** | Timing / 95% of requests faster than this. | Typical-worst-case speed. |
| **Query-count test** | Assert max queries per request. | Counting trips to the cabinet. |
| **Flaky test** | Sometimes passes, sometimes fails. | A moody test. |
| **Gate report** | Phase summary with IDs, status, evidence. | The report card. |
| **Acceptance matrix** | Table of requirements with status. | The checklist. |
| **PASS / FAIL / NOT RUN / NOT IMPLEMENTED** | The only four allowed statuses. | Honest ticks. |
| **Severity B / M / m** | Blocker / Major / minor. | How serious. |
| **ADR** | Architecture Decision Record. | Diary of "why we chose this". |

## 4.10 Operations

| Term | Technical | 🧒 Simple |
|---|---|---|
| **Docker / image / container** | Packaging/ blueprint / running instance. | Shipping box / its design / opened box. |
| **Multi-stage build** | Build in one stage, run in a slim one. | Cook in a big kitchen, serve in a small one. |
| **Non-root user** | Container runs without admin rights. | Work without the master key. |
| **Docker Compose** | Define multi-container apps in YAML. | The orchestra score. |
| **Healthcheck / `/healthz` / `/readyz`** | Alive vs ready (DB ok + migrations at head). | "Breathing?" vs "Ready for work?" |
| **Makefile** | Named command shortcuts (`make check`). | Speed-dial buttons. |
| **Environment variable** | Config outside code. | Settings dial. |
| **Fail fast** | Refuse to start on bad config. | Don't open the shop with the till missing. |
| **Runbook** | Ops how-to for failures. | The emergency handbook. |
| **Backup / restore** | Save and recover DB. | Photocopy of the register. |
| **Retention / cleanup job** | Delete old data on schedule. | Throwing out old files. |
| **Metrics (histogram, counter)** | Numeric time-series. | Gauges and tallies. |
| **CI** | Automated checks on every change. | A robot reviewer. |

## 4.11 School-domain terms

| Term | Definition | 🧒 Simple |
|---|---|---|
| **Academic year** | 1 Apr – 31 Mar; one `is_current`. | School's year, April to March. |
| **Class / grade / section** | `8A` = grade 8, section A. | Standard 8, division A. |
| **Roster** | Enrolled students of a class. | The class list. |
| **Attendance session** | One class's register for one date. | One register page. |
| **Statuses** | PRESENT, ABSENT, LATE, EXCUSED. | Here, away, came late, away with permission. |
| **Eligible days** | Days counted in the denominator. | Days the child was expected. |
| **Attendance %** | Formula in E3. | Share of expected days attended. |
| **No data (NULL)** | Zero eligible days ⇒ not 0 %. | Unknown, not zero. |
| **Edit window** | Teachers may back-fill 2 days; older needs admin + reason. | Correction deadline. |
| **Holiday override** | Admin-audited exception to mark on holidays/Sundays. | Special permission slip. |
| **Invoice / line / discount** | A bill / its items / reduction. | The bill. |
| **Payment status** | SUCCESS, PENDING, FAILED, REVERSED. | Only SUCCESS counts as received. |
| **Refund** | Money returned (COMPLETED counts). | Money given back. |
| **Outstanding** | `net − paid + refunded`. | What is still owed. |
| **Pending / overdue** | Outstanding > 0 / and past due date. | Owed / owed and late. |
| **Collection summary** | SUCCESS payments by `payment_date` minus completed refunds. | Money received in a period. |
| **Admission number** | Unique normalized student id (e.g. 2024-0153). | Student's permanent code. |
| **INR formatting (lakh)** | ₹1,25,000.00 grouping. | Indian comma style. |

---

# PART 5 — "Explain it back" self-test (answer aloud before opening the answer)

| # | Question | Short answer |
|---|---|---|
| 1 | Why can't the LLM run SQL? | INV-1: a tricked or mistaken model could read/destroy anything; tools + backend authz limit it to approved, scoped queries. |
| 2 | Who decides which user a tool acts as? | The JWT in the Authorization header forwarded by the orchestrator (D-05); tools have no identity parameters (INV-3). |
| 3 | Why does MCP call HTTP instead of the service directly? | Keeps INV-4 and reuses identical auth; in-process ASGI avoids network cost (D-04). |
| 4 | How is a write prevented from happening by the model alone? | Only `prepare_*` exists; execution is the human-only confirm endpoint (D-06, INV-5). |
| 5 | What if the user double-clicks Confirm? | Single-use status + idempotency key ⇒ second call returns 409/original; no duplicate write. |
| 6 | Why is attendance 0 days "no data" not 0%? | A child with no expected days hasn't been absent; treating as 0% would falsely flag them (E3). |
| 7 | Why are matches made by admission number, never name? | Names collide (two Rahuls) (E5). |
| 8 | How do we stop two cashiers overpaying one invoice? | `SELECT … FOR UPDATE` on the invoice inside a transaction. |
| 9 | How does "export those" work without sending data to the LLM? | `result_set_id` stores the filter; re-run and re-authorized at export (D-07). |
| 10 | How is a malicious student note neutralised? | Excluded/truncated, wrapped as data, role-filtered tools, backend authz, human confirm (FLOW §11). |
| 11 | Why XlsxWriter `constant_memory`? | Flat memory for 50k–200k rows (PERF-08). |
| 12 | Why 404 not 403 for out-of-scope students? | Avoids revealing that the record exists (D-20). |
| 13 | What does the LLM see instead of names? | Aliases (`S1…`), counts, aggregates, ≤ 25 preview rows; the UI table is built server-side. |
| 14 | Where does the money rule live? | `NUMERIC(12,2)`/`Decimal`, string JSON, DB CHECKs (INV-10). |
| 15 | What proves a phase is done? | `make check` passes and every acceptance ID has PASS + reproducible evidence in the gate report. |
