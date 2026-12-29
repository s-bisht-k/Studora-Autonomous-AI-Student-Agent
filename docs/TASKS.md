# TASKS.md — Curated work plan derived from the 5 prompts

Legend: ☐ not started · ☑ done (with evidence) · 🔒 needs human decision/action · **[B]** blocker-severity gate item.
Rule (AGENTS.md A3-12): **one phase at a time**; a phase is closed only when its gate report is accepted by the human.

## Source analysis (what the 5 files are)

| File | Role | Layer |
|---|---|---|
| `AGENTS.md` | Permanent rules, scope, perf budgets, ADRs, domain rules, stack, repo layout, report format (Parts A–H) | Rules |
| `PHASES.md` | 11 phase playbooks (Part I) | How |
| `ACCEPTANCE_MATRIX.md` | ~150 acceptance IDs with severity (Part J) | Proof |
| `REFERENCE.md` | Data model, permissions, API, MCP tools, reports, env, prompt, eval set, demos, README list (Part K) | Specs |
| `MASTER_BUILD_PROMPT_v3.md` | Union of the four above | Source |

Totals extracted: **10 invariants · 14 ADRs · 29 API groups · 17 MCP tools · 7 report templates · 30 seed eval cases (→ ≥ 80) · 18 demos · ~150 acceptance IDs · 10 perf budgets.**

---

## Phase 0 — Discovery and plan *(this session)* — Gate FND-01
- ☑ Inspect folder: 5 prompt files, no code, not a git repo
- ☑ Check toolchain: Python 3.10 default / **3.12.11 available**, Node 24, Docker CLI present (**daemon not running**)
- ☑ Check current PyPI versions for the stack (see DEPENDENCIES.md); official-docs verification deferred to the phase that uses each SDK (D-18, D-19)
- ☑ Map Parts B/K1/K3/K4 vs repo → everything `missing` (greenfield)
- ☑ `docs/DECISIONS.md` (D-01…D-22, Feynman style), `docs/FLOW.md`, `docs/UNDERSTANDING.md`
- ☑ `docs/ACCEPTANCE_MATRIX.md` (all `NOT RUN` except FND-01), `docs/DEPENDENCIES.md`, `docs/gate-reports/phase-0.md`
- 🔒 Human: start Docker Desktop before Phase 1; confirm Phase 1 start

## Phase 1 — Foundation — Gate FND-02…08, QUAL-01..03 — **DONE, see docs/gate-reports/phase-1.md**
- ☑ `git init`, `.gitignore`, `.gitleaks.toml`, `.env.example` (K6 placeholders)
- ☑ `py -3.12 -m venv`, pinned `pyproject`/lockfile
- ☑ `core/config.py` (fail-fast, prod rejects weak secrets) + test_config_validation **[B]**
- ☑ `core/logging.py` (request-id, redaction) + tests **[B]**
- ☑ `core/errors.py` envelope + handlers + test
- ☑ `db/session.py` async engine, pool, statement_timeout
- ☑ `/healthz`, `/readyz` + tests (readyz fails when DB down) **[B]**
- ☑ Dockerfile (multi-stage, non-root), `docker-compose.yml` (db healthcheck, api, worker/frontend placeholders) **[B]**
- ☑ Makefile (all 14 targets), ruff, mypy strict, pytest-cov
- ☑ import-linter contract: `mcp_server` ⇏ `app.db/models/repositories/sqlalchemy` **[B]**
- ☑ Gate report phase-1

## Phase 2 — Database — Gate DB-01…10 — **DONE, see docs/gate-reports/phase-2.md**
- ☑ Models for all K1 tables, FKs `RESTRICT`, CHECKs, `NUMERIC(12,2)`
- ☑ Alembic async env, naming convention, first migration, `pg_trgm`/`citext`
- ☑ Indexes (8 groups) + EXPLAIN tests
- ☑ Views `v_invoice_balance`, `v_student_fee_summary`
- ☑ Read-only DB role for reports
- ☑ `scripts/seed.py` (`dev` ≈300 students, `perf` ≈3,000 students/660k attendance rows); includes no-attendance students and injection-note record **[B]**
- ☑ Tests: constraints, Decimal exactness (0.10+0.20=0.30), balance cases, attendance edge cases, migration round trip, `alembic check`

## Phase 3 — Auth & RBAC — Gate AUTH-01…10, RBAC-01…09
- ☑ Argon2id, login (generic error), JWT + rotating refresh + reuse detection, logout, `/auth/me`, CSRF header, rate limit
- ☑ TOTP MFA (or `NOT IMPLEMENTED` + ADR)
- ☑ `core/permissions.py` (Permission, ROLE_PERMISSIONS, Actor, scope_*, project_fields, require) — coverage ≥ 95 %
- ☑ Route-registry test (deny by default) **[B]**
- ☑ Audit service with metadata allow-list
- ☑ User admin endpoints (SUPER only)
- ☑ Authz matrix test (4 roles + anonymous), IDOR, tampered/expired token tests **[B]**

## Phase 4 — Services & REST — Gate API-01…12
- ☑ Repos + services + thin routes for students, classes, attendance, fees, payments, dashboard
- ☑ Attendance rules (holiday/Sunday/future, edit window, audited edits) + percentage per E3 **[B]**
- ☑ Payments: idempotency, `FOR UPDATE`, reversal **[B]**
- ☑ `find_students` single-CTE query + oracle test **[B]**
- ☑ `pending_actions` lifecycle; `result_sets` (TTL 2 h)
- ☑ Keyset pagination, sort allow-lists, query-count harness
- ☑ Dashboard TTL cache keyed by (role, scope)

## Phase 5 — Performance — Gate PERF-01…04, 09
- ☑ `make seed-perf`; benchmarks; EXPLAIN ANALYZE fixes; RUNBOOK tuning notes; honest numbers

## Phase 6 — MCP — Gate MCP-01…10
- ☑ **Read official `mcp` 2.x docs first** (D-18); pin version
- ☑ `backend_client` (ASGITransport / HTTP, bearer per call, 10 s timeout)
- ☑ 17 of 17 K4 tools (create_report/get_report_status added in Phase 8), role-filtered listing, compact envelope, row cap 25
- ☑ Prepare-only writes; error mapper; standalone mode
- ☑ Forbidden import/name scan tests

## Phase 7 — Agent & chat — Gate AGT-01…16, PERF-05/06/10
- ☑ Read current `google-genai` docs; choose model names (D-19) — SDK API verified by introspection; **model names still unverified (open, D-19)**
- ☑ `LLMProvider` + Gemini + Fake; safety (injection, PII minimisation); router fast path; orchestrator with limits; session state; answer checker
- ☑ SSE chat API; session endpoints; retention
- ☑ Golden set 97 cases incl. 16 Hindi/Hinglish; `make eval` (dataset validation); agent tests incl. payload-inspection **[B]**
- ☐ Live-model scoring (AGT-02/03/04/06/12/13, PERF-05b): needs a Gemini key and explicit approval to send prompts — `make test-llm` reports NOT RUN

## Phase 8 — Reports — Gate RPT-01…16
- ☑ `ReportSpec` union (7 templates), read-only engine queries, sync/async split
- ☑ Worker (SKIP LOCKED, stale reclaim, 2 workers no duplicate) **[B]**
- ☑ XlsxWriter workbook (Summary + Details, formats), formula neutralization **[B]**, openpyxl verification
- ☑ Private store, endpoints, 404/410 policy, audit, dedupe, cleanup
- ☑ 50k-row perf test (time + memory) — synthetic SELECT through the real worker pipeline (see gate report)

## Phase 9 — Frontend (**Streamlit**, ADR D-27) — Gate FE-01…12 (re-interpreted for Streamlit)
- ☑ Streamlit app in `frontend/`; token only in `st.session_state`, server-side refresh handling **[B]**
- ☑ Chat via httpx-streamed SSE; confirmation card → confirm endpoint **[B]**; attendance grid; reports UI; role-aware nav
- ☑ No raw-HTML rendering of model output **[B]**; proxy security headers; a11y check; narrow-screen check; AppTest (pytest) + Playwright (see gate report for gaps: Stop button, aria-live)

## Phase 10 — Hardening & demo — Gate SEC, OPS, DOC, DEMO-01…18, QUAL
- ☑ Clean-room run; THREAT_MODEL; PRIVACY; RUNBOOK (tested backup/restore); `/metrics`
- ☑ pip-audit / npm audit (N/A) / gitleaks; bandit
- ☑ Run all 18 demos; finalize matrix; README (K10, 21 sections)

---

## Cross-cutting checklist (re-verified every phase)
1. `make check` green. 2. Previous phases' tests re-run (regression reopens phase). 3. No secrets / no real PII. 4. Every new route/tool has a permission entry + allowed/denied tests. 5. Money is never float; time never naive. 6. Status words only `PASS/FAIL/NOT RUN/NOT IMPLEMENTED`.
