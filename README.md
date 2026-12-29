# School Management MCP Chatbot

A staff-only assistant for a school. Staff ask in English, Hindi or Hinglish; the system looks up students, attendance and fees,
prepares changes that a human must confirm, and builds Excel reports. **All data in this repository is synthetic.**

## 1. Purpose and scope
Users (v1): SUPER_ADMIN, SCHOOL_ADMIN, ACCOUNTANT, TEACHER. Out of scope: parent/student login, SMS/WhatsApp, payment gateway, payroll, timetable, exams, multi-school.
Rules that never bend: the model never sees the database, never confirms its own writes, never receives full datasets, and the backend (not the prompt or the UI) decides who may do what (`AGENTS.md`, INV-1..10).

## 2. Architecture and request flow

```mermaid
flowchart LR
    B[Browser] -->|HTTPS| N[nginx proxy<br/>security headers]
    N --> S[Streamlit frontend]
    S -->|REST + SSE, user's bearer token| A[FastAPI backend<br/>routes -> deps -> services -> repositories]
    A --> DB[(PostgreSQL 17)]
    A --> O[Chat orchestrator<br/>one agent, scripted limits]
    O -->|reduced data only| L[Gemini via LLMProvider]
    O -->|same user token| M[MCP server<br/>17 tools, role-filtered]
    M -->|ASGI in-process or HTTP| A
    W[Worker<br/>python -m app.worker] --> DB
    W --> F[(Report files 0700/0600)]
    A -->|enqueue report_jobs| DB
```

```mermaid
sequenceDiagram
    participant U as Staff user
    participant UI as Streamlit
    participant API as Backend
    participant AG as Orchestrator
    participant LLM as Gemini
    participant MCP as MCP tools
    U->>UI: "8A ki aaj ki attendance lagao, Rohit absent hai"
    UI->>API: POST /chat/messages (bearer token) - SSE
    API->>AG: turn(actor from token)
    AG->>LLM: message + role-visible tool schemas
    LLM-->>AG: call prepare_mark_attendance(...)
    AG->>MCP: tool call + the same token
    MCP->>API: POST /pending-actions (backend re-authorises)
    API-->>MCP: pending action id + preview
    AG-->>UI: confirmation_required (SSE)
    U->>UI: clicks Confirm
    UI->>API: POST /pending-actions/{id}/confirm (human click)
    API-->>UI: CONFIRMED (audited)
```

Details: `docs/FLOW.md`, `docs/UNDERSTANDING.md` (plain-language), `docs/DECISIONS.md` (64 ADRs).

## 3. Stack and pinned versions
Python 3.12, FastAPI 0.162.5, SQLAlchemy 2.0.59 (async) + asyncpg 0.32.0, Alembic, PostgreSQL 17, `mcp` 2.4.0, `google-genai` 2.33.0, XlsxWriter 3.3.7 (write) / openpyxl 3.1.5 (verify), Streamlit 1.65.0, httpx 0.29.0, Playwright 1.66.1 + axe-playwright-python 0.1.10 (browser tests). Full pinned list and why: `docs/DEPENDENCIES.md`; lockfiles `backend/uv.lock`, `frontend/uv.lock`.
The frontend is **Streamlit (Python)**, not React (ADR D-27).

## 4. Repository structure
```
AGENTS.md  Makefile  docker-compose.yml  .env.example  README.md
backend/app/{core,db,models,schemas,repositories,services,api/v1,mcp_server,agent,reports}  worker.py  main.py
backend/{alembic,scripts,tests}      frontend/{app,tests,deploy}      eval/golden_queries.jsonl
scripts/{backup.sh,restore_check.sh}  docs/  (matrix, ADRs, threat model, privacy, runbook, gate reports, openapi.json)
```

## 5. Prerequisites
Docker (with Compose), `make`, [`uv`](https://docs.astral.sh/uv/), Python 3.12 (uv fetches it), Git Bash on Windows. Optional: a Gemini API key.

## 6. Environment variables
Copy `.env.example` to `.env` (`make setup` does it). **Placeholders only live in the example; `.env` is never committed.** Groups (names only):
* Core: `ENVIRONMENT`, `APP_SECRET_KEY`, `JWT_ISSUER`, `JWT_AUDIENCE`, `ACCESS_TOKEN_MINUTES`, `REFRESH_TOKEN_DAYS`, `COOKIE_SECURE`, `CORS_ALLOWED_ORIGINS`, `SCHOOL_TZ`, `LOG_LEVEL`, `METRICS_TOKEN`
* Database: `POSTGRES_USER/PASSWORD/DB`, `DB_HOST_PORT`, `DATABASE_URL`, `REPORT_DATABASE_URL`, `DB_POOL_SIZE`, `DB_STATEMENT_TIMEOUT_MS`
* Security: `RATE_LIMIT_LOGIN`, `RATE_LIMIT_EXPENSIVE`, `MFA_REQUIRED_ROLES`, `SCHOOL_ADMIN_CAN_RECORD_PAYMENT`
* LLM/MCP/agent: `LLM_PROVIDER`, `GEMINI_API_KEY`, `LLM_MODEL_FAST`, `LLM_MODEL_STRONG`, `LLM_TIMEOUT_SECONDS`, `LLM_MAX_OUTPUT_TOKENS`, `LLM_TEMPERATURE`, `LOG_LLM_PAYLOADS`, `MCP_BACKEND_MODE`, `MCP_BACKEND_URL`, `MCP_TIMEOUT_SECONDS`, `MCP_MAX_ROWS_TO_LLM`, `AGENT_MAX_STEPS`, `AGENT_MAX_TOOL_CALLS`, `AGENT_TURN_DEADLINE_SECONDS`
* Reports: `REPORT_STORAGE_DIR`, `REPORT_TTL_HOURS`, `REPORT_SYNC_MAX_ROWS`, `REPORT_SYNC_TIMEOUT_SECONDS`, `REPORT_MAX_ROWS`, `REPORT_MAX_FILE_MB`, `REPORT_DEDUPE_MINUTES`, `REPORT_QUERY_TIMEOUT_SECONDS`, `REPORT_STALE_SECONDS`, `REPORT_HEARTBEAT_SECONDS`, `REPORT_MAX_ATTEMPTS`, `REPORT_POLL_SECONDS`, `REPORT_CLEANUP_MINUTES`, `REPORT_CHUNK_ROWS`
* Retention/business: `CHAT_RETENTION_DAYS`, `PENDING_ACTION_TTL_MINUTES`, `RESULT_SET_TTL_MINUTES`, `TEACHER_ATTENDANCE_EDIT_DAYS`, `SEED_PASSWORD`
* Frontend: `API_BASE_URL`, `FRONTEND_IDLE_MINUTES`
In `ENVIRONMENT=production` the app refuses to start with placeholder secrets, `COOKIE_SECURE=false`, wildcard/localhost CORS, `LOG_LLM_PAYLOADS=true` or a weak `METRICS_TOKEN`.

## 7. Database creation and migrations
`make migrate` starts the Postgres container (host port `DB_HOST_PORT`, default 15432), runs `alembic upgrade head` (head `0004`) and (re)creates the read-only reporting role.

## 8. Seed data
* `make seed` - dev data (~300 students, 12 classes, staff accounts `super1@school.test`, `admin1@`, `accountant1@`, `teacher1@school.test`; password = `SEED_PASSWORD` from your `.env`). Safe to repeat.
* `make seed-perf` / `make perf-db` - reference dataset (~3,000 students, ~660k attendance rows) in the separate `school_perf` database.

## 9. Backend startup
Docker: `make up` (migrate + db + api + worker, waits for health). Local: `cd backend && uv run --env-file ../.env uvicorn app.main:create_app --factory --port 8000`. Docs at `/docs` (development), health at `/healthz`, `/readyz`. OpenAPI snapshot: `docs/openapi.json` (`cd backend && uv run python -m scripts.export_openapi`).

## 10. Worker startup
`python -m app.worker` (compose service `worker`). Needed for reports above `REPORT_SYNC_MAX_ROWS`; several workers may run safely.

## 11. Frontend startup
`make run-frontend` (Streamlit on :8501, `API_BASE_URL` defaults to `http://localhost:8000`) or `docker compose --profile frontend up --build` for the nginx-fronted app on :8080.

## 12. MCP server setup
* In-process (default): nothing to start; the chat orchestrator calls the MCP tools over an ASGI transport (`MCP_BACKEND_MODE=inprocess`).
* Standalone: `cd backend && uv run python -m app.mcp_server --transport http --port 8765` (send `Authorization: Bearer <access token>`; `MCP_BACKEND_URL` points at the API), or `MCP_ACCESS_TOKEN=... python -m app.mcp_server --transport stdio`.
Tool catalog and guarantees: `docs/MCP.md`.

## 13. Gemini setup
Set `LLM_PROVIDER=gemini` and `LLM_MODEL_FAST` / `LLM_MODEL_STRONG` to model names from Google's current list, then pick one route:
* **Vertex AI (Google Cloud):** set `GOOGLE_CLOUD_PROJECT` (and `GOOGLE_CLOUD_LOCATION`, usually `global`). No key is stored: locally run `gcloud auth application-default login`; on a server use a service account. The Docker `api` container has no access to your local gcloud login, so for local Vertex use run the API on the host (section 9) or mount a service-account key.
  On Windows with Docker, you can mount your host Application Default Credentials read-only using the local override:
  `set GOOGLE_CLOUD_ADC_DIR=%APPDATA%\gcloud`, then run `docker compose -f docker-compose.yml -f docker-compose.vertex.yml --profile frontend up -d --build` from the repository root. Do not copy the credential file into the repository.
* **Gemini Developer API:** leave the project empty and set `GEMINI_API_KEY`.

`LLM_THINKING_LEVEL` (default `low`) trades reasoning depth for speed. Placeholders make the provider refuse to call out. Use a paid tier whose terms exclude training on your prompts for any real data (`docs/PRIVACY.md`). Without credentials use `LLM_PROVIDER=fake` (scripted; for tests/demos).

**Live check:** with the API, worker and a seeded database running, `make e2e-live` drives the real server over HTTP (login, role enforcement, chat reads, two-step payment and attendance writes, Excel reports) and prints PASS/FAIL per check. It writes a few rows to the dev database.

## 14. Tests, evals, performance, e2e
| Command | What |
|---|---|
| `make check` | lint + typecheck + tests (backend and frontend) + import-lint (long; about an hour on the author's laptop) |
| `make test` | pytest backend + frontend (needs the Postgres container) |
| `make eval` | golden-set validation (offline; proves the dataset, not model accuracy) |
| `make test-llm` | live model scoring; exits 2 = NOT RUN without a key |
| `make perf-db && make perf` | budgets PERF-01..10 against the reference dataset |
| `make e2e` | Playwright + axe browser tests |
| `make audit` | pip-audit (backend + frontend), bandit, gitleaks |
| `make backup` / `make restore-check` | backup and restore drill |
| `make check-headers` | verify proxy security headers |

## 15. Report lifecycle
```mermaid
flowchart LR
    NL["'export students below 75% with pending fees'"] --> SPEC[Typed ReportSpec<br/>validated, extra fields refused]
    SPEC --> AUTH{Role may use<br/>this template + columns?}
    AUTH -->|no| DENY[403 lists allowed columns]
    AUTH -->|yes| Q[Reviewed SQL builder<br/>READ ONLY transaction]
    Q -->|<= 5000 rows, < 10 s| XL[XlsxWriter constant-memory]
    Q -->|larger| JOB[(report_jobs queue)] --> WK[Worker] --> XL
    XL --> ST[(private storage, 24 h TTL)]
    ST --> DL[GET /reports/id/download<br/>owner only, role re-checked]
```
The model only ever receives a status and a handle, never rows or a URL. Details: `docs/REPORTS.md`.

## 16. Roles and permissions
| Capability | SUPER_ADMIN | SCHOOL_ADMIN | ACCOUNTANT | TEACHER |
|---|---|---|---|---|
| Students | all | all | billing view | own classes |
| Sensitive fields (DOB, address, parents) | yes, audited | yes, audited | no | no |
| Attendance read/mark | yes | yes | no | own classes, edit window |
| Fees and invoices | yes | read | yes | no |
| Record / reverse payment | yes | configurable (default no) | yes | no |
| Reports | all | all | fees + class summary fees part | own classes |
| Users, audit | yes | no | no | no |
Full matrix and enforcement layers: `docs/PERMISSIONS.md`. Foreign objects return 404, not 403.

## 17. Security model summary
Three-layer authorization (capability, record scope, field projection), deny by default, identity only from the token, two-step writes, reduced data to the LLM, untrusted-data fencing, formula-neutralised spreadsheets, argon2 passwords + rotating refresh tokens with reuse detection, optional TOTP, rate limits, security headers, audit log, redacted logs, restricted `/metrics`. Threats and the test proving each mitigation: `docs/THREAT_MODEL.md`. Privacy: `docs/PRIVACY.md`.

## 18. Performance results vs budgets
Measured on the reference dataset, local Docker Postgres 17 (Windows laptop). Chat rows use a scripted model with an **assumed** provider latency (0.7 s first token), so they are not live-model numbers.
| ID | Budget | Measured (p95 unless noted) | Result |
|---|---|---|---|
| PERF-01 admission lookup | < 100 ms | 10.0 ms | met |
| PERF-02 list 50 rows | < 250 ms | 11.4 ms | met |
| PERF-03 composite find | < 800 ms | 490 ms | met |
| PERF-04 dashboard cold / cached | < 500 / < 50 ms | 382 / 3.1 ms | met |
| PERF-05 first SSE event / first token | < 0.5 s / < 2.5 s | 15 ms / 1.5 s simple, 2.0 s composite (scripted, assumed LLM latency) | met on simulated latency; live NOT RUN |
| PERF-06 simple / composite end-to-end | < 4 s / < 7 s | 1.5 s / 2.0 s (same caveat) | met on simulated latency; live NOT RUN |
| PERF-07 5,000-row report | < 10 s | 2.7 s worst of 5 | met |
| PERF-08 50,000-row async | < 90 s, < 300 MB | 23.7 s, +6.6 MB Python heap (tracemalloc; not process RSS) | met (synthetic 50k SELECT) |
| PERF-09 queries per request | <= 10 | max 6 | met |
| PERF-10 per-stage timings logged | yes | `chat_turn` log + `chat_stage_seconds` metric | met |
Note: a real pending-fees report of 5,737 rows took 13-15 s through the worker pipeline (it is queued, not synchronous). Raw data: `docs/perf/*.json`.

## 19. Backup, restore and retention
`make backup` then `make restore-check` (restore into a scratch DB and compare every table; recorded result: 28 tables, 20,618 rows identical). Retention: chat 90 days, pending actions 10 min TTL (+30 days), result sets 2 h, refresh tokens +7 days, reports 24 h; audit log kept. See `docs/RUNBOOK.md` and `docs/PRIVACY.md`.

## 20. Troubleshooting
| Problem | Fix |
|---|---|
| `make` cannot find `uv` / Docker | install them; on Windows run from Git Bash |
| Port 15432 busy | set `DB_HOST_PORT` in `.env` |
| API refuses to start in production | the error names each unsafe variable |
| Reports stay QUEUED | start the worker |
| Chat says assistant unavailable | check `LLM_PROVIDER` / `GEMINI_API_KEY`; screens still work |
| Tests fail with a DB connect timeout | the laptop is under load or Docker is asleep; re-run the single file |
More in `docs/RUNBOOK.md`.

## 21. Known limitations and future work
See the "Known limitations" section of `docs/ACCEPTANCE_MATRIX.md` (authoritative). Headlines: no live Gemini run (six agent-quality items and live latency NOT RUN); Streamlit has no aria-live regions and its Stop button is untested; single school, single process (in-process cache/rate limit); no student erasure workflow; API connects as the DB owner by default; Windows host cannot assert POSIX file modes natively (container test provided); full `make check` is slow.
