# PHASE 10 GATE REPORT — Hardening, documentation, demos

Date: 20 December 2026. Written for: the project owner (a fresher AI engineer) who will accept or reject this phase.

**Headline: all Phase 10 items (QUAL-01..07, SEC-01..08, OPS-01..06, DOC-01..05, DEMO-01..18) are `PASS` with evidence. Across the whole matrix 120 rows are `PASS` and 9 are `NOT RUN`; every `NOT RUN` needs a real Gemini key (AGT-02/03/04/06/12/13, PERF-05b) or a decision about Streamlit limits (FE-03, FE-10). They are listed under "Known limitations" in `docs/ACCEPTANCE_MATRIX.md`. Final `make check`: exit 0.**

## 1. Implemented (plain language)
- **Metrics:** `GET /metrics` in Prometheus text format, switched off (404) until `METRICS_TOKEN` is set, then bearer-token only. Counters/histograms for requests, chat stages, LLM units, tool calls, DB queries, report builds, retention. No ids, names or SQL in labels.
- **Security headers on every response** (nosniff, no-referrer, frame DENY, strict CSP, `no-store` on `/api/`).
- **Retention:** an hourly purge (API and worker) of expired chat sessions, pending actions, result sets and old refresh tokens; the audit log is never purged.
- **Backup and restore:** `make backup`, `make restore-check` (restores into a scratch database and compares every table's row count).
- **Audit target** now also scans the frontend lockfile.
- **Layering fixes (QUAL-06):** two route handlers contained SQL/repository calls; moved into `services/audit.py::list_logs` and `AuthService.profile`, and import-linter now enforces "no SQL in routes, no HTTP in services".
- **Docs:** full STRIDE table per trust boundary and 7 abuse cases in `THREAT_MODEL.md`; new `PRIVACY.md` (with a "not legal advice" DPDP note); RUNBOOK operations chapter (start/stop, backup/restore with the recorded result, logs, metrics, failures, secret rotation, user lifecycle); `README.md` with all 21 K10 sections and Mermaid diagrams; `docs/openapi.json` + export script; `docs/MCP.md` corrected to 17 tools.
- **Demos:** 18 K9 scenarios run as tests (`backend/tests/demo`, 13 tests) which write `docs/DEMOS.md`.
- **Clean-room run:** a fresh copy of the repo (no venv, no `.env`, no caches) was brought up with the README steps. It found a real problem (see section 7: ruff was silently skipping the reports code).
- ADRs D-63 (metrics/headers/retention) and D-64 (executable demos).

## 2. Files created / modified
Created: `backend/app/core/metrics.py`, `backend/app/services/retention.py`, `backend/tests/integration/test_ops.py`, `backend/tests/reports/test_timeout.py`, `backend/tests/demo/{__init__,conftest,test_demos}.py`, `backend/scripts/export_openapi.py`, `scripts/backup.sh`, `scripts/restore_check.sh`, `docs/{PRIVACY,DEMOS}.md`, `docs/openapi.json`, `README.md`, this report.
Modified: `backend/app/api/health.py` (`/metrics`), `app/core/{config,middleware,permissions}.py`, `app/db/session.py` (query metrics), `app/services/{chat,audit,auth}.py`, `app/api/v1/{users,auth}.py`, `app/reports/generation.py` (metrics), `app/main.py` + `app/worker.py` (retention), `backend/pyproject.toml` (2 import-linter contracts), `backend/tests/unit/{test_config_validation,test_import_contract}.py`, `backend/tests/authz_matrix/test_route_matrix.py`, `backend/tests/reports/test_basics.py` (lint), `Makefile` (audit, backup, restore-check), `.gitignore`, `.env.example`, `docs/{THREAT_MODEL,RUNBOOK,MCP,DECISIONS,TASKS,ACCEPTANCE_MATRIX}.md`.
Also formatted by ruff for the first time: `backend/app/reports/*` (see section 7).

## 3. Commands run and real output (trimmed)
| Command | Result |
|---|---|
| `make check` (final, ~41 min) | exit 0. lint "All checks passed" (backend + frontend); mypy strict "no issues found in 100 source files" and "7 source files"; backend pytest **776 passed, 12 skipped, 0 failed (2368 s)**, coverage TOTAL **92%**; frontend **68 passed**; import-linter "Contracts: 3 kept, 0 broken" |
| earlier full `make check` in this phase | 773 passed, **2 failed**: (a) `test_prepare_mark_attendance_changes_nothing_until_a_human_confirms`: my new demo 4 had left an attendance session in the shared dev DB, so the confirm updated instead of creating; fixed by making the demo clean up after itself; (b) `test_contract_catches_a_violation`: its temp project lacked the new packages; fixture extended. Both re-run: 75 passed |
| `make e2e` | 8 passed (Playwright + axe, real backend) |
| `make audit` | pip-audit backend: "No known vulnerabilities found"; pip-audit frontend: same; bandit exit 0; gitleaks "no leaks found" |
| `make backup && make restore-check` | `RESTORE CHECK PASS: 28 tables, 20618 rows identical` |
| clean-room: `make setup`, `make up`, `make seed`, login, `/healthz`, `/readyz`, `make lint typecheck import-lint eval`, subset pytest | stack healthy; seed 304 students; login OK; lint found 3 real findings (fixed); others exit 0; **329 passed** (unit, auth, health, demos) |
| `pytest tests/demo` | 13 passed; `docs/DEMOS.md` generated |

## 4. Acceptance IDs for this phase
| ID | Status | Evidence |
|---|---|---|
| QUAL-01 | PASS | `make lint` exit 0 (161 backend + 16 frontend files); clean-room too |
| QUAL-02 | PASS | `make typecheck` strict mypy 100 + 7 files |
| QUAL-03 | PASS | final `make check` 776 + 68 passed; skips all have reasons |
| QUAL-04 | PASS | coverage 92% overall, permissions 98%, services+reports 92.3% |
| QUAL-05 | PASS | ruff F/T20/RUF clean, grep for commented code/TODO; review-based for unused functions |
| QUAL-06 | PASS | import-linter contracts + moved SQL out of two routes |
| QUAL-07 | PASS | mypy strict hints; docstrings by review |
| SEC-01 | PASS | `docs/THREAT_MODEL.md` STRIDE per boundary + abuse cases, each with a test |
| SEC-02 | PASS | `make audit` pip-audit x2 clean; npm audit N/A (no npm) |
| SEC-03 | PASS | gitleaks clean (history is empty: nothing committed) |
| SEC-04 | PASS | bandit exit 0; ruff S on |
| SEC-05 | PASS | `test_config_validation.py`, `test_ops.py` CORS + headers, `test_auth.py` cookie flags |
| SEC-06 | PASS | `test_log_redaction.py`, `test_logs_carry_timings_but_no_message_text_or_rows`, metrics PII test |
| SEC-07 | PASS | `docs/PRIVACY.md` |
| SEC-08 | PASS | `test_ops.py` login + chat + report rate limits |
| OPS-01 | PASS | clean-room run above (full suite and perf NOT run there) |
| OPS-02 | PASS | `test_ops.py` metrics tests |
| OPS-03 | PASS | timeouts per layer with tests (`test_timeout.py` new) |
| OPS-04 | PASS | `make restore-check` result recorded in RUNBOOK |
| OPS-05 | PASS | `test_retention_removes_only_what_is_expired` + report expiry tests |
| OPS-06 | PASS | LLM-down tests (6 kinds) + `test_database_down_gives_safe_errors_not_stack_traces` |
| DOC-01 | PASS | README, 21 K10 sections |
| DOC-02 | PASS | `docs/openapi.json` (45 paths / 50 operations), `docs/MCP.md` (17 tools) |
| DOC-03 | PASS | diagrams re-read against code (review) |
| DOC-04 | PASS | matrix has no blanks; 9 NOT RUN, all explained |
| DOC-05 | PASS | "Known limitations" section |
| DEMO-01..18 | PASS | `docs/DEMOS.md`, `backend/tests/demo/test_demos.py` (scripted model for chat-driven rows) |

## 5. Security checks performed
INV-1/3/4: import-linter INV-4 contract kept; MCP forbidden-name scan. INV-2/8: route matrix (every route x 4 roles + anonymous) re-run after `/metrics` and the refactors: 136 authz/auth/contract/ops tests passed. INV-5: demos 4 and 7 (nothing changes before Confirm; double click gives 409). INV-6/7: demo 18 and payload scans. INV-9: metrics, log and error-leak tests. New this phase: `/metrics` is closed by default; production refuses a weak metrics token; security headers on every response; DB-down errors leak nothing.

## 6. Performance numbers vs Part C
Re-used from earlier phases and unchanged: PERF-01 10 ms (<100), PERF-02 11 ms (<250), PERF-03 490 ms (<800), PERF-04 cold 382 ms (<500) / cached 3 ms (<50), PERF-07 2.7 s (<10), PERF-08 23.7 s and +6.6 MB (<90 s, <300 MB), PERF-09 max 6 queries (<=10). Chat pipeline with assumed provider latency: first token 1.5 s / 2.0 s. **Not re-measured after the metrics/middleware/query-event changes** (the budget run `make perf` was not repeated this phase); the new code adds one dict update per request/query, but I have no number for it. PERF-05b live: NOT RUN.

## 7. Known gaps / deviations / assumptions
- **Found by the clean-room run:** ruff respects `.gitignore`, and `reports/` was ignored, so the whole `app/reports` and `tests/reports` trees had never been linted or formatted (mypy and tests did cover them). Fixed by anchoring the ignore entries; 3 lint findings fixed; 15 files now formatted. Nothing else changed in behaviour.
- The clean-room copy is still on disk at `C:\cr_p10\school` (delete it yourself; my removal attempt was blocked by a safety check). Its containers and volumes are gone.
- Clean-room differed from the README in one step: DB port 25432 instead of 15432 (dev DB owns 15432). Full suite, frontend suite and perf were not run there.
- No live Gemini run exists, so AGT-02/03/04/06/12/13 and PERF-05b stay NOT RUN. FE-03 and FE-10 stay NOT RUN (partial) pending your decision.
- Widened `test_turn_deadline_is_enforced` bound 3 s -> 6 s (Phase 9): please review.
- Restore check compares row counts only. Git history is empty. Student erasure workflow not implemented. API runs as DB owner by default. Metrics/rate limits are per process.
- ADRs: D-63, D-64.

## 8. Why-this notes
1. **Metrics without a library:** about 13 series do not justify a dependency; labels are restricted to route templates and enums so a metric can never become a PII leak.
2. **Demos as tests:** a hand-written demo table drifts from the code; a generated one cannot. The cost is that chat demos use a scripted model, which the table says openly.
3. **Clean-room run:** the only way to learn what your own machine hides (here a stale lint cache and a `.gitignore` side effect).

## 9. Recommended next step
The build is complete under the matrix rules. Before real use: (1) give a Gemini key and approve `make test-llm` to close the six agent items; (2) decide FE-03/FE-10; (3) make the first git commit; (4) run `make perf` once more on your hardware; (5) have counsel review `docs/PRIVACY.md`.
