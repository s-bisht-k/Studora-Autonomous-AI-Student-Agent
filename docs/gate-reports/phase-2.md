PHASE 2 GATE REPORT — Database, migrations, synthetic seed data (19 Dec 2026)

## 1. Implemented
- SQLAlchemy 2 models for all 27 K1 tables (UUID keys, typed columns, named CHECKs, `NUMERIC(12,2)` money, `RESTRICT` foreign keys except two documented cases).
- Alembic (async `env.py`, stable naming convention). Revision `0001` = schema + extensions (`citext`, `pg_trgm`) + the single `school_settings` row. Revision `0002` = `school_today()`, views `v_invoice_balance` and `v_student_fee_summary`, and a deferred trigger enforcing `discount <= gross`.
- All required indexes (partial, trigram GIN, composite, unique).
- `app/repositories/attendance.py`: the attendance-percentage query (E3) as a parameterized repository query, plus policy reader.
- `scripts/setup_roles.py`: creates the read-only `report_ro` role (SELECT on 18 report tables/views only). `make migrate` runs Alembic then this script.
- `scripts/seed.py`: deterministic, idempotent, synthetic; profiles `dev` and `perf`.
- `/readyz` now really checks "migrations at head" through Alembic (`behind` if the DB is unmigrated).
- Makefile `migrate`, `seed`, `seed-perf` implemented; `up` now migrates first. Dockerfile ships alembic and scripts.
- User decision recorded mid-phase: frontend = Streamlit (ADR D-27). No Phase 9 work done.

## 2. Files created / modified
```
backend/alembic.ini  backend/alembic/env.py  backend/alembic/versions/{0001_initial_schema,0002_views_functions_triggers}.py
backend/app/models/{_common,identity,school,attendance,fees,platform,__init__}.py
backend/app/repositories/attendance.py   backend/app/db/migrations.py (rewritten)   backend/app/api/health.py
backend/scripts/{__init__,seed,setup_roles}.py
backend/tests/{conftest,db_helpers}.py
backend/tests/integration/{test_migrations,test_constraints,test_money_and_balance,test_attendance_percentage,test_indexes_explain,test_seed,test_report_role}.py
backend/tests/integration/test_health.py (updated)   backend/tests/unit/test_models_metadata.py
backend/pyproject.toml (+alembic, +argon2-cffi, scripts in mypy/ruff)  backend/uv.lock  backend/Dockerfile
Makefile  .env.example (+SEED_PASSWORD)  docs/{PERMISSIONS,DECISIONS,DEPENDENCIES,TASKS,ACCEPTANCE_MATRIX}.md  docs/gate-reports/phase-2.md
```

## 3. Commands run and real output (trimmed)
```
$ make check
  ruff check/format --check (app tests scripts) -> All checks passed! / 52 files already formatted
  mypy                                          -> Success: no issues found in 32 source files
  pytest --cov                                  -> 155 passed in 411.76s ; TOTAL coverage 96%
  lint-imports                                  -> Contracts: 1 kept, 0 broken.   (exit=0)
$ make audit  -> pip-audit: No known vulnerabilities found | bandit clean | gitleaks: no leaks found (exit 0)

$ alembic upgrade head -> alembic current: 0002 (head) ; alembic check: "No new upgrade operations detected."
$ python -m scripts.seed --profile dev --today 2026-12-19      (docker db "school")
  seeded profile=dev (generate 0.1s, load 1.5s): students 304, classes 12, users 16, attendance_sessions 600,
  attendance_records 14,850, invoices 903, invoice_lines 1,564, payments 776, refunds 9
$ same command again -> "already seeded (304 students); nothing changed."   (counts identical)
$ python -m scripts.seed --profile perf --today 2026-12-19     (scratch db "school_perf")
  seeded profile=perf (generate 2.4s, load 50.8s): students 3,004, classes 60, attendance_sessions 13,260,
  attendance_records 662,337, invoices 36,012, invoice_lines 50,616, payments 30,390, refunds 492
$ EXPLAIN (ANALYZE) on perf data, planner free to choose (after ANALYZE):
  admission_number lookup        Index Scan uq_students_admission_number              0.96 ms
  name ILIKE '%ahul%'            Bitmap Index Scan ix_students_full_name_trgm          0.50 ms
  class register for a date      Index Scan uq_attendance_sessions_class_date          1.38 ms
  student attendance history     Bitmap Index Scan ix_attendance_records_student_id_session_id (221 rows) 
  pending invoices by due date   Bitmap Index Scan ix_invoices_due_date_issued         3.30 ms (5,974 rows)
  payments of an invoice         Index Scan ix_payments_invoice_id_status              0.16 ms
```
Problems met and fixed (nothing hidden): asyncpg cannot binary-COPY `citext` (users now use INSERT); one seed test wrongly identified a student by a name that two seeded students share (now identified by roll number 26); one index test was too strict for an empty table (accepts either valid index; real planner choice verified above on perf data); async tests that created databases tripped `asyncio.run` (now run in a worker thread); a first full run showed 154 passed + 1 failed before the index-test fix, the final full run is 155 passed.

## 4. Acceptance IDs for this phase
| ID | Sev | Status | Evidence |
|---|---|---|---|
| DB-01 | B | PASS | `test_upgrade_from_empty_database_creates_everything` |
| DB-02 | M | PASS | latest-revision and full round-trip tests |
| DB-03 | B | PASS | `test_constraints.py` (24 tests) |
| DB-04 | B | PASS | `test_money_decimal_exactness_0_10_plus_0_20_is_0_30`, numeric(12,2) check, no Float columns |
| DB-05 | B | PASS | duplicate session / record tests |
| DB-06 | B | **PASS, database half only** | `test_payment_idempotency_key_is_unique`. "Replay returns the original result" is a service behaviour that belongs to Phase 4 (API-07). **Human: please confirm this split.** |
| DB-07 | B | PASS | 19 parametrized balance cases + seed-wide oracle over 903 invoices |
| DB-08 | M | PASS | 19 `EXPLAIN` tests + real-planner evidence on perf data |
| DB-09 | B | PASS | 13 seed tests + perf profile run |
| DB-10 | M | PASS | `alembic check` clean |
| FND-03 | B | PASS | now includes the real migrations-at-head check (Phase 1 caveat closed) |
| QUAL-01/02/03 | B | PASS | lint, strict types, 155 tests |
| QUAL-04 | M | NOT RUN | overall 96%; `services/`, `reports/`, `permissions.py` do not exist yet |

## 5. Security checks performed
- INV-8-adjacent / least privilege: `report_ro` can read only report tables/views; 11 statements (INSERT, UPDATE, DELETE, TRUNCATE, DROP, CREATE, and SELECT on users, refresh_tokens, audit_logs, chat_messages, pending_actions) are denied (`test_report_role.py`).
- INV-10: money columns `NUMERIC(12,2)`, a unit test fails on any `Float` column; exactness test 0.10 + 0.20 = 0.30; all balance maths done in SQL `NUMERIC`.
- Data protection: all FKs `RESTRICT` (a unit test fails if any other rule appears), so financial/attendance/audit rows cannot be cascade-deleted.
- Synthetic data only (test asserts `.test` emails, `9000xxxxxx` phones, generic names); the seed refuses `ENVIRONMENT=production` and requires an explicit password; hashes are Argon2id and the password never appears in code or `.env.example` values beyond a placeholder.
- Demo 18 data present: one student note contains a prompt-injection string (kept in an admin-only field).
- SQL: only bound parameters or code-constant identifiers; no user-supplied identifier reaches SQL.

## 6. Performance (Part C; Phase 5 owns the formal budget run)
Observed on the perf dataset: exact admission lookup 0.96 ms DB time (budget PERF-01 is 100 ms for the whole backend call, so ample headroom), trigram name search 0.5 ms. PERF-02..04 (list page, composite query, dashboard) are not measured yet: NOT RUN.

## 7. Known gaps / deviations / assumptions
- DB-06 split between Phase 2 (database) and Phase 4 (service) — needs your OK.
- API runs as the DB owner in Docker dev, so "no DDL at runtime" is not enforced yet (ADR D-31, Phase 10). The read-only role is enforced.
- Test suite takes ~7 minutes (each test DB runs real migrations in a subprocess, plus seed runs). Acceptable for now; could be sped up by caching a template database in a later phase.
- `app/db/migrations.py` is 70 % covered (the "behind" and "ok" branches are covered through /readyz; the rest are exception paths).
- Dev seed lists all dev invoice terms as started (no DRAFT in dev); the perf profile does contain DRAFT months.
- 5 students have `NULL` attendance in the dev seed (4 joined today + 1 excused every day), by design.
- Perf seed took ~56 s total; the deferred discount trigger runs once per invoice/line row (ADR D-29).
- Frontend decision changed to Streamlit (D-27); docs flagged, no code yet.
- Tooling note: `docker compose` volume `pgdata` and scratch DB `school_perf` remain in Docker until you remove them.

## 8. Why-this notes
1. **The database enforces the rules too.** Unique, CHECK, FK, and the discount trigger mean a bug in later code cannot silently store a duplicate register page or a negative payment.
2. **Attendance % from records, not from "sessions".** It makes late joiners, section changes and "no data" students correct without special cases, and one SQL query is the single definition used by everything later.
3. **Seeded and deterministic.** The same date gives the same data and ids, so later tests (oracles, evals, perf) are repeatable and can be compared run to run.

## 9. Recommended next phase
**Phase 3 — Authentication and RBAC.** Before accepting Phase 2, spot-check two claims: `make migrate && make seed` (twice; second prints "already seeded") and `cd backend && uv run pytest tests/integration/test_constraints.py -q`.
