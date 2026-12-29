PHASE 1 GATE REPORT — Project foundation (19 Dec 2026)

## 1. Implemented
- FastAPI app factory with a lifespan that creates and disposes the async DB engine (`backend/app/main.py`).
- Fail-fast configuration (all K6 variables typed; missing/invalid values stop startup with one readable message; production rejects placeholder/weak secrets, insecure cookies, wildcard/localhost CORS, LLM payload logging).
- Structured JSON logging with request-id propagation and secret redaction at any depth.
- One error envelope with global handlers; no stack/SQL/input echo.
- Async SQLAlchemy engine/session with pool settings and a per-connection `statement_timeout`.
- `/healthz` (liveness) and `/readyz` (DB reachable; migration check reports `not_configured` until Phase 2).
- Docker: multi-stage, non-root Dockerfile; compose with Postgres healthcheck, api, worker scaffold, frontend placeholder (profile).
- Makefile with all 14 required targets (7 later-phase targets fail loudly with "NOT IMPLEMENTED until Phase N").
- Quality gates: ruff, mypy strict, pytest (+coverage, warnings = errors), import-linter contract for INV-4, bandit, pip-audit, gitleaks.
- `git init` (nothing committed), `.gitignore`, `.gitleaks.toml`, `.env.example` (placeholders only).

## 2. Files created / modified
```
backend/pyproject.toml  backend/uv.lock  backend/Dockerfile  backend/.dockerignore
backend/app/main.py  backend/app/worker.py
backend/app/core/{config,logging,errors,middleware}.py
backend/app/db/{base,session,migrations}.py   backend/app/api/health.py
backend/app/{agent,api/v1,models,repositories,reports,schemas,services,mcp_server}/__init__.py  (empty packages for later phases)
backend/tests/conftest.py
backend/tests/unit/{test_config_validation,test_error_envelope,test_request_id,test_log_redaction,test_import_contract,test_worker}.py
backend/tests/integration/{test_health,test_db_session}.py
docker-compose.yml  Makefile  .env.example  .gitignore  .gitleaks.toml  frontend/placeholder/index.html
docs/{ACCEPTANCE_MATRIX,DECISIONS,DEPENDENCIES,TASKS}.md updated; docs/gate-reports/phase-1.md
```

## 3. Commands run and real output (trimmed)
```
$ make check
  ruff check            -> All checks passed!
  ruff format --check   -> 33 files already formatted
  mypy                  -> Success: no issues found in 22 source files
  pytest --cov          -> 38 passed in 8.17s ; TOTAL coverage 89%
  lint-imports          -> Contracts: 1 kept, 0 broken.

$ make up ; docker compose ps
  api     Up 11 seconds (healthy)
  db      Up 3 minutes (healthy)
  worker  Up 11 seconds

$ curl -i localhost:8000/healthz   -> HTTP/1.1 200 OK, x-request-id: b2d09728..., {"status":"ok"}
$ curl localhost:8000/readyz       -> {"status":"ready","checks":{"database":"ok","migrations":"not_configured"}}
$ docker compose exec api id       -> uid=999(app) gid=999(app)            (non-root)
$ stat /var/app/reports            -> 700 app

$ docker compose stop db
$ curl localhost:8000/healthz      -> 200
$ curl localhost:8000/readyz       -> {"status":"not_ready","checks":{"database":"fail","migrations":"fail"}}  HTTP 503
$ docker compose start db ; curl /readyz -> 200

$ make audit  -> pip-audit: No known vulnerabilities found | bandit: clean | gitleaks: no leaks found   (exit 0)
$ make migrate -> "NOT IMPLEMENTED until Phase 2 (Alembic)" (exit 2, by design)
```
Problems met and fixed on the way (nothing hidden): Docker was stopped (started Docker Desktop); host port 5433 already used by local Postgres 17 (moved to 15432, D-24); FastAPI and Starlette emitted deprecation warnings that pytest treats as errors (one ignored explicitly, `httpx2` added, D-24); Dockerfile venv path bug (`uvicorn: no such file`) fixed by building in `/app`; gitleaks flagged a fake test secret (allowed inline); `make audit` path-with-space bug fixed.

## 4. Acceptance IDs for this phase
| ID | Sev | Status | Evidence |
|---|---|---|---|
| FND-02 | B | PASS | `make up`, `docker compose ps` healthy, `/healthz` 200 |
| FND-03 | B | PASS (with caveat) | `test_health.py` (3 tests) + manual DB stop -> `/readyz` 503, `/healthz` 200. Caveat: the "migrations at head" half cannot be exercised until Alembic exists (Phase 2); it reports `not_configured` |
| FND-04 | B | PASS | `test_config_validation.py` (16 tests) |
| FND-05 | M | PASS | `test_request_id.py` (8 tests) |
| FND-06 | B | PASS | `test_log_redaction.py` (2 tests) |
| FND-07 | B | PASS | `make audit` (gitleaks/pip-audit/bandit), `.env.example` placeholders only |
| FND-08 | B | PASS | `test_import_contract.py` incl. a deliberate violation that the contract catches |
| QUAL-01 | B | PASS | `make lint` (eslint N/A until Phase 9) |
| QUAL-02 | B | PASS | `make typecheck` (tsc N/A until Phase 9) |
| QUAL-03 | B | PASS | 38 passed, 0 skipped |
| QUAL-04 | M | NOT RUN | overall 89%; services/, reports/, permissions.py don't exist yet |
| QUAL-05..07 | m/M | NOT RUN | judged at later phases with real services |

## 5. Security checks performed
- INV-9: redaction test (nested dict, list, headers); validation errors never echo submitted input (test); config error never echoes secret values (test); 500 body contains no SQL/path/exception text (test); readiness body contains no host/driver details (test).
- INV-4: contract enforced and proven to fail on a forbidden import.
- INV-1/2/3/5/6/7/8/10: not applicable yet (no auth, tools or money in Phase 1).
- Container runs as non-root; report dir mode 700. CORS is an allow-list. OpenAPI/docs are disabled when `ENVIRONMENT=production`.

## 6. Performance
Not in scope. Observation only: `/readyz` took ~4 s to answer 503 when the DB was down (pool timeout + connect); acceptable for a probe but worth tuning in Phase 5.

## 7. Known gaps / deviations / assumptions
- `/readyz` migration-at-head check is implemented but **untested against real Alembic** (module coverage 52%); proper tests arrive in Phase 2. Reports `not_configured` meanwhile.
- `worker.py` is a heartbeat scaffold only (job loop is Phase 8).
- No CI workflow file and no pre-commit config were created (pre-commit is optional in the playbook; CI config was not requested).
- `pip-audit` runs with `--no-deps` on an unhashed export (tool warns). Acceptable for now, tighten in Phase 10.
- Frontend service is a static placeholder behind compose profile `frontend`; not started.
- Runtime `httpx` 0.29 vs Starlette's preferred `httpx2`: revisit when building the Phase 6 backend client.
- Repo initialised with git but nothing committed; staged state is whatever `git add` left.
- Tooling installed on this machine: make, gitleaks (scoop). ADR D-25.

## 8. Why-this notes
1. **Fail-fast config + production guards**: a school system that boots with `change-me` secrets is an incident waiting to happen; refusing to start is cheaper than a breach.
2. **Pure-ASGI request middleware**: it gives every log line and error a request id and will not buffer streaming responses, which Phase 7's SSE chat needs.
3. **Import contract first**: INV-4 (MCP never touches the DB) is enforced by the build from day one, and a test proves the guard actually fails when violated.

## 9. Recommended next phase
**Phase 2 — Database, migrations, seed data.** Before accepting Phase 1, spot-check two claims: `make check` (expect 38 passed) and `make up` then `curl localhost:8000/readyz`.
