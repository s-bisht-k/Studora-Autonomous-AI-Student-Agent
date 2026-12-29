# RUNBOOK — operating and tuning notes

Numbers below are **measured** (Phase 5, local Docker Postgres 17, Windows host, single uvicorn-equivalent
in-process TestClient) on the reference dataset from `make perf-db` (3,004 students, 60 classes,
13,260 attendance sessions, 662,337 attendance records, 36,012 invoices, 30,390 payments).
Re-measure on your hardware before quoting them.

## 1. Daily commands

| Task | Command |
|---|---|
| Start DB | `docker compose up -d --wait db` (host port 15432) |
| Stop DB | `make down` |
| Migrate | `make migrate` |
| Dev data (~300 students) | `make seed` |
| Reference dataset in its own DB `school_perf` | `make perf-db` (drops and recreates `school_perf`; never touches `school`) |
| Budgets | `make perf` (writes `docs/perf/results.json`) |
| Everything quality-related | `make check`, `make audit` |

## 2. Database session settings (D-44)

Set on every pooled connection in `app/db/session.py`:

| Setting | Value | Why (measured) |
|---|---|---|
| `statement_timeout` | `DB_STATEMENT_TIMEOUT_MS` (8000) | A runaway query must not hold a pool slot. A cancelled statement returns `503 QUERY_TIMEOUT` + `Retry-After: 5`. |
| `jit` | `off` | JIT was 714 ms of a 1,330 ms query. |
| `plan_cache_mode` | `force_custom_plan` | Generic plans for NULL-tolerant filters exceeded 8 s after the 5th execution. |

## 3. Pool sizing

`DB_POOL_SIZE=10`, `DB_MAX_OVERFLOW=5`, `DB_POOL_TIMEOUT_SECONDS=10`. One request uses one connection for
its whole life (<= 6 queries on the reference dataset, PERF-09). A single process therefore serves up to 15
concurrent DB-bound requests; excess requests wait up to 10 s for a slot and then fail with a pool-timeout
error. Rule of thumb: `pool_size x worker_processes` must stay below Postgres `max_connections` (100 by default)
minus ~10 for admin/migrations. Raise `DB_POOL_SIZE` only after observing pool-timeout errors; more
connections do not make a 400 ms aggregate faster.

## 4. `work_mem`

Postgres default (4 MB) was enough: all sorts and hash aggregates in the composite query ran in memory
(`Sort Method: quicksort Memory: 33kB`, `HashAggregate Batches: 1 Memory Usage: 625kB`, no temp files).
Guidance, not a measured change: if `EXPLAIN (ANALYZE, BUFFERS)` ever shows `Batches: >1` or
`temp read/written` for these queries, raise `work_mem` for the app role (`ALTER ROLE app SET work_mem='16MB'`)
rather than globally.

## 5. Investigating a slow query

1. `PERF_DATABASE_URL=... PYTHONPATH=backend python docs/perf/explain_find_students.py` renders the real
   composite SQL with literals and prints `EXPLAIN (ANALYZE, BUFFERS)` (run from `backend/`; set `FEE=any` to
   drop the fee filter).
2. Look for: `JIT: Timing`, `Seq Scan` on `attendance_records` (expected today: it must read the student's
   whole date range), `Rows Removed by Filter` (poor selectivity), `Batches > 1` (work_mem), `loops=` in the
   hundreds of thousands (N+1 in SQL).
3. Always `ANALYZE` after a bulk load (autovacuum lags by minutes; stale statistics produce bad plans).

## 6. Dashboard cache

In-process, TTL 30 s, key = (role, class scope). Cleared immediately by attendance-session writes, invoice cancellation, payment
writes/reversals and pending-action confirms (`tests/integration/test_api_contract.py::test_dashboard_cache_is_invalidated_by_payment_and_attendance_writes`).
Responses carry `as_of` and `cached`, so a UI can show "as of 18:42". Invoice *creation* is **not**
an invalidation trigger (stale <= 30 s, shown via `as_of`). Per-process: with several workers each has its own cache (D-21, D-35).

## 7. Known operational limits

* `PERF-03` and the cold dashboard are dominated by scanning the student's attendance rows (~300 ms of the
  ~490 ms composite query). At ~10x the data a summary table becomes justified; at this size it is not (measured, not assumed).
* The API runs as the DB owner in the dev compose file (D-31). For production create a dedicated login with DML-only rights (no DDL) and run migrations with a separate owner login; set `REPORT_DATABASE_URL` to a SELECT-only login. Not provisioned by default (listed under known limitations).

## Chat and agent (Phase 7)

| Task | Command / setting |
|---|---|
| Run chat with the scripted test model (no key) | `LLM_PROVIDER=fake` (tests inject their own `ScriptedProvider`) |
| Run chat with Gemini | `LLM_PROVIDER=gemini`, real `GEMINI_API_KEY`, real `LLM_MODEL_FAST/STRONG` (names from Google's current model list; placeholders fail closed with `PROVIDER_NOT_CONFIGURED`) |
| Validate the golden set (offline) | `make eval` |
| Score a live model on the golden set | `make test-llm` (exit 2 = NOT RUN without a key; results in `eval/results-live.json`). **Sends golden utterances to the provider: get approval first** |
| Chat latency budgets | `make perf-db` once (or `alembic upgrade head` on `school_perf` after a migration), then `make perf` (writes `docs/perf/results-chat.json`) |
| Limits | `AGENT_MAX_STEPS` (6), `AGENT_MAX_TOOL_CALLS` (8), `AGENT_TURN_DEADLINE_SECONDS` (45), `LLM_MAX_OUTPUT_TOKENS`, `RATE_LIMIT_EXPENSIVE`, voice: `VOICE_MAX_BYTES` (2 MB), `VOICE_MAX_SECONDS` (30), `RATE_LIMIT_VOICE` (20/minute per user) |
| Retention | `CHAT_RETENTION_DAYS`; hourly cleanup task; users can delete their own sessions (`DELETE /api/v1/chat/sessions/{id}`) |
| Logs | one `chat_turn` line per turn: timings, tool names, outcome. No prompts, messages or rows (`LOG_LLM_PAYLOADS=false`) |
| Migration | `0004` adds `chat_sessions.state` (JSONB); the perf database must be upgraded too |

## Reports and the worker (Phase 8)

| Task | Command / setting |
|---|---|
| Run the worker | `python -m app.worker` (the `worker` service in `docker-compose.yml`); any number may run together (`FOR UPDATE SKIP LOCKED`) |
| Where files live | `REPORT_STORAGE_DIR` (directory created `0700`, files `0600`); must be a private volume shared by API and worker |
| Check modes on Linux | `make test-storage` (runs the POSIX mode tests in a container) or `ls -l $REPORT_STORAGE_DIR` |
| Sync vs async | `REPORT_SYNC_MAX_ROWS` (5000) and `REPORT_SYNC_TIMEOUT_SECONDS` (10): larger/slower jobs are queued |
| Limits | `REPORT_MAX_ROWS` (200000), `REPORT_MAX_FILE_MB` (50), `REPORT_QUERY_TIMEOUT_SECONDS` (120), `REPORT_TTL_HOURS` (24), `REPORT_DEDUPE_MINUTES` (10) |
| Stuck jobs | A worker heartbeats every `REPORT_HEARTBEAT_SECONDS`; jobs silent for `REPORT_STALE_SECONDS` go back to the queue, or fail with `WORKER_LOST` after `REPORT_MAX_ATTEMPTS` |
| Cleanup | every `REPORT_CLEANUP_MINUTES` the worker expires old reports, deletes their files and removes orphan files older than an hour |
| Read-only role | set `REPORT_DATABASE_URL` to a login with SELECT-only grants; otherwise the main URL is used inside a READ ONLY transaction |
| Failure codes users see | `TOO_MANY_ROWS`, `QUERY_TIMEOUT`, `WORKER_LOST`, `PERMISSION_REVOKED`, `OWNER_UNAVAILABLE`, `INTERNAL_ERROR` (never SQL or stack traces) |
| Report latency | `make perf-db`, then `make perf` (writes `docs/perf/results-reports.json`) |

## Frontend (Phase 9)

| Task | Command / setting |
|---|---|
| Run locally | backend on :8000, then `make run-frontend` (Streamlit on :8501); `API_BASE_URL` sets the backend address |
| Run with Docker | `docker compose --profile frontend up --build` serves the app through the nginx proxy on `http://localhost:8080` (Streamlit itself is not published) |
| Check security headers | `make check-headers` (or `make check-headers URL=https://host`) |
| Idle sign-out | `FRONTEND_IDLE_MINUTES` (default 30) |
| Tests | `make test` runs the backend suite then `frontend/tests` (units + AppTest on a real backend subprocess); `make e2e` runs the Playwright/axe browser tests (`cd frontend && uv run playwright install chromium` once) |
| E2E database | the test fixture creates and drops a per-run `fe_e2e_<pid>` database (override `E2E_DB_NAME`) in the compose Postgres (container `schoolmanagement-db-1`, override `E2E_DB_CONTAINER`) |
| Cookies | the API sets `COOKIE_SECURE` cookies; Streamlit stores the refresh value itself, so plain-HTTP between containers works |
| HTTPS | terminate TLS in front of nginx and enable the HSTS line in `frontend/deploy/default.conf.template` |


## Operations (Phase 10)

### Start, stop, migrate
| Task | Command |
|---|---|
| First start (new machine) | `cp .env.example .env`, edit secrets, `make setup up migrate seed` (see README section 5-9) |
| Stop everything I started | `make down` (stops compose services; data volume is kept) |
| Apply migrations | `make migrate` (Alembic to head; also recreates the reporting role) |
| Start worker alone | `python -m app.worker` (or the `worker` compose service) |

### Backup and restore (OPS-04)
* Backup: `make backup` -> `backups/school-<timestamp>.dump` (`pg_dump -Fc` through `docker exec`; the folder is git-ignored and holds **personal data**, protect it).
* Restore drill: `make restore-check` restores the newest dump into a scratch database `restore_check_<pid>`, compares the exact row count of every public table with the live database, then drops the scratch database.
* **Tested once, result (2026-12-20, dev dataset):** `RESTORE CHECK PASS: 28 tables, 20618 rows identical` (dump 1,013,404 bytes).
* Real restore: `pg_restore --clean --if-exists -d school <dump>` into an empty/stopped-app database, then `make migrate` (no-op if head), then start the API. Report files are not in the dump: back up `REPORT_STORAGE_DIR` separately if you need them (they expire after 24 h by design).
* Schedule `make backup` daily from the host scheduler and run `restore-check` monthly. Retention of dumps is the operator's policy.

### Logs
JSON lines (structlog) on stdout. Every line has `request_id`; error responses echo the same id so a user report can be traced. Useful events: `http_request`, `chat_turn` (stage timings, tool names, outcome; no text), `report_job` (status, rows), `app.retention` (rows removed per table). Never enable `LOG_LLM_PAYLOADS` outside local debugging; production refuses it.

### Metrics
`GET /metrics` (Prometheus text). Disabled (404) until `METRICS_TOKEN` is set (>= 24 random chars in production); then send `Authorization: Bearer <token>`. Keep the endpoint off the public proxy; scrape it from inside the network. Series: `http_requests_total`, `http_request_duration_seconds`, `chat_turns_total`, `chat_stage_seconds{stage}`, `llm_units_total`, `tool_calls_total`, `tool_duration_seconds`, `db_queries_total`, `db_query_duration_seconds`, `report_builds_total`, `report_build_seconds`, `report_rows_total`, `retention_removed_total`. In-process (per worker; D-21).

Example queries: p95 chat latency `histogram_quantile(0.95, sum(rate(chat_stage_seconds_bucket{stage="total"}[5m])) by (le))`; 5xx rate `sum(rate(http_requests_total{status=~"5.."}[5m]))`; failed reports `sum(rate(report_builds_total{outcome!="ok"}[15m]))`.

### Common failures
| Symptom | Likely cause | What to do |
|---|---|---|
| Chat says the assistant is unavailable | LLM provider outage, quota, or placeholder key | Check provider status and `GEMINI_API_KEY`; staff can still use screens, quick actions and exports. Chat returns an honest error event, nothing is invented (`test_provider_failures_are_reported_honestly`) |
| 503 `DB_UNAVAILABLE` / readiness 503 | Postgres down or pool exhausted | `docker compose ps db`, `make db-up`; liveness stays 200 so the process is not killed needlessly (`test_database_down_gives_safe_errors_not_stack_traces`) |
| Reports stay QUEUED | No worker running | Start the worker; stuck PROCESSING jobs are reclaimed after `REPORT_STALE_SECONDS` |
| 502/503/504 `VOICE_*` on the mic | Speech model unavailable, busy or slow (`VOICE_UNAVAILABLE` = key/model not configured) | Typing still works; check `LLM_MODEL_FAST`/credentials; the `voice_failed` log line has the kind |
| 429 `RATE_LIMITED` | Limit reached | Wait; tune `RATE_LIMIT_LOGIN` / `RATE_LIMIT_EXPENSIVE` only with a reason |
| 503 `QUERY_TIMEOUT` | Slow query | Section 5 above |
| App refuses to start in production | Weak/placeholder config | The error names each offending variable (never its value) |

### Secret rotation
| Secret | Steps | Effect |
|---|---|---|
| `APP_SECRET_KEY` | change in env (>= 32 chars), restart API | access tokens signed with the old key stop working (<= 15 min lifetime); refresh tokens are DB-hashed and keep working, so users are silently re-issued |
| `GEMINI_API_KEY` | create a new key at the provider, set, restart, revoke the old one | none for users |
| `METRICS_TOKEN` | set new value, restart API, update the scraper | scraper only |
| DB password | change role password, update `DATABASE_URL`/`REPORT_DATABASE_URL`, restart API and worker | brief restart |
| A user's password | change through the users API (`PATCH /users/{id}`); this revokes that user's refresh tokens | user logs in again |

### User lifecycle
Create: admin creates the staff account with a temporary password and role (audited). Change role: update the user; existing report downloads re-check the role. Offboard: deactivate the account (`PATCH /users/{id}` with `is_active=false`): login stops, refresh tokens are revoked, history is kept in the audit log. Accounts are never hard-deleted while audit rows reference them. A locked account (repeated bad passwords) unlocks after `LOGIN_LOCKOUT_MINUTES` (15).
