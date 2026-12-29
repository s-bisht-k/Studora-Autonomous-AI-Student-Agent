# PHASE 5 GATE REPORT — Performance baseline

## 1. Implemented
- `make perf-db` (separate `school_perf` database, migrate, seed, ANALYZE) and `make perf`.
- `backend/tests/perf/test_budgets.py`: PERF-01..04 and PERF-09 on the reference dataset; skipped unless `PERF_DATABASE_URL` is set, so it is not part of `make check`.
- `docs/perf/explain_find_students.py` (EXPLAIN ANALYZE of the real composite SQL), `docs/perf/results.json`.
- Fixes found by measurement (D-44): `jit=off`, `plan_cache_mode=force_custom_plan`; statement timeout now returns `503 QUERY_TIMEOUT` instead of 500.
- Dashboard cache invalidation test; `docs/RUNBOOK.md` (pool, work_mem, timeouts, investigation steps).
- Test-suite fix: class sections in test worlds could collide (random hex, birthday problem) and caused 3 flaky setup errors in one full run; now a unique counter.

## 2. Files
New: `tests/perf/*`, `docs/perf/*`, `docs/RUNBOOK.md`. Modified: `app/db/session.py`, `app/core/errors.py`, `Makefile`, `pyproject.toml` (perf marker), `tests/api_helpers.py`, `tests/integration/test_api_contract.py`, docs.

## 3. Commands and output (trimmed)
```
make perf-db   -> students 3,004 | classes 60 | attendance_records 662,337 | invoices 36,012 | payments 30,390
make perf (x3) -> 6 passed each time
make check     -> exit 0: ruff clean, mypy clean (60 files), 558 passed, 6 skipped (perf, need dataset), coverage 96%, INV-4 KEPT
make audit     -> see below
```
(First full run of this phase showed 3 setup errors from the section collision; fixed and the full run repeated, result above.)

## 4. Acceptance IDs
| ID | Status | Evidence |
|---|---|---|
| PERF-01 | PASS | p95 10.0-10.5 ms vs 100 |
| PERF-02 | PASS | p95 11.1-11.4 ms vs 250 |
| PERF-03 | PASS | p95 490-493 ms vs 800 |
| PERF-04 | PASS | cold p95 382-417 ms vs 500; cached 2.8-3.1 ms vs 50 |
| PERF-09 | PASS | max 6 queries per request on the reference dataset (and <=10 in `test_list_and_detail_endpoints_stay_within_10_queries`) |

## 5. Before / after (honest)
| Measure | Before | After |
|---|---|---|
| Composite find_students | 6th identical call -> 500 (statement timeout 8 s, generic plan); single EXPLAIN 1,330 ms, of which JIT 715 ms | p95 ~492 ms |
| Dashboard cold | p95 771 ms (budget missed) | p95 ~400 ms |
No index or summary table was added: measurement did not justify one. Budgets were not changed.

## 6. Security / invariants
No behavior or authorization change. The new 503 body contains no SQL or internals. Perf tests use only synthetic seed users.

## 7. Known gaps
- Measured through the in-process TestClient (no network, no uvicorn); real HTTP adds a little.
- Cold dashboard margin is ~20%; composite is dominated by a ~300 ms scan of attendance rows. A summary table becomes justified at ~10x data.
- PERF-05/06/08/10 belong to later phases. Single machine, single run environment.
- Invoice creation does not invalidate the dashboard cache (<=30 s stale, `as_of` shown).

## 8. Why-this notes
1. JIT off: compile time exceeded query time for OLTP-shaped queries.
2. Custom plans: generic plans are unsafe for "ignore filter if NULL" SQL.
3. Separate perf database: the reference dataset never pollutes the test database.

## 9. Next: Phase 6 (MCP). SDK `mcp` 2.4.0; docs read, several API points (per-caller tool list, auth token access, in-memory client, extra=forbid) still to verify by experiment.
