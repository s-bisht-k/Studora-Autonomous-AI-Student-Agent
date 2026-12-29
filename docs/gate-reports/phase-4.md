# PHASE 4 GATE REPORT — Services & REST

## 1. Implemented
- Repositories, services and thin routes for students, parents, classes, attendance, invoices, payments, dashboard, result sets and pending actions (K3 rows 7-25 and 28).
- Attendance per E3: whole-roster sessions, holiday/Sunday/future rejection with audited admin override, teacher edit window, old→new audit, percentage with late weight / excused policy, NULL for "no data".
- Fees per E4: invoices, partial payments, reversals, overpayment guard, `Idempotency-Key` replay/conflict, row lock against races, pending/collection summaries.
- `find_students`: one CTE statement, keyset paging, role rules for attendance/fee/combined filters, field projection.
- Result sets store the validated spec only (owner-only, 2 h TTL, re-authorised and re-run on use).
- Pending actions: prepare / confirm / cancel; payload hash, 10-minute expiry, owner-only, exactly-once.
- Dashboard with a 30 s in-process cache keyed by (role, scope), cleared on attendance/payment writes.
- Bugs found by tests and fixed: existence leak on out-of-scope students (D-43), `"1e3"` accepted as money, Unicode digits accepted by `\d` (D-41), advanced search running the query twice (D-39), missing `tzdata` (D-42).

## 2. Files created / modified
- New: `app/core/{timeutil,money,classname}.py`; `app/repositories/{school,fees,find_students}.py` (+ `attendance.py` extended); `app/services/{common,students,attendance,fees,find_students,pending_actions,dashboard}.py`; `app/schemas/api.py`; `app/api/v1/core.py`.
- Modified: `app/main.py`, `app/core/permissions.py`, `pyproject.toml` (tzdata, coverage concurrency, bugbear immutable calls), `tests/api_helpers.py`, `tests/authz_matrix/test_route_matrix.py` (+30 rows).
- New tests: `tests/integration/{test_students_classes,test_attendance_api,test_fees_api,test_find_students,test_pending_actions,test_api_contract}.py`, `tests/unit/test_domain_helpers.py`.
- Docs: `DECISIONS.md` (D-38..D-43), `PERMISSIONS.md` §5, `ACCEPTANCE_MATRIX.md`, `TASKS.md`, `DEPENDENCIES.md`.

## 3. Commands run and real output (trimmed)
```
make check          -> exit 0
  ruff: All checks passed!      mypy: Success: no issues found in 60 source files
  pytest: 557 passed in 1465.01s (0:24:25)    coverage TOTAL 96%
  import-linter: INV-4 MCP server never touches the database layer KEPT (1 kept, 0 broken)
make audit          -> exit 0   pip-audit: No known vulnerabilities found | gitleaks: no leaks found
                                 bandit: 0 issues after two reviewed `# nosec B608` (fixed fragments, bound values)
```
Note: `make audit` was re-run after the `nosec` comment edits; `make check` was not re-run after those comment-only edits (ruff and format were re-checked).

## 4. Acceptance IDs
| ID | Status | Evidence |
|---|---|---|
| API-01 | PASS | `test_api_contract.py::test_openapi_matches_k3_for_phases_1_to_4`, `::test_request_schemas_forbid_unknown_fields` |
| API-02 | PASS | `::test_error_envelope_and_status_codes` + 409/410/429 tests elsewhere |
| API-03 | PASS | `::test_keyset_pagination_is_stable_and_capped` |
| API-04 | PASS | `::test_sort_and_filter_values_are_allow_listed` |
| API-05 | PASS | `::test_list_and_detail_endpoints_stay_within_10_queries` (4 roles x 17 endpoints) |
| API-06 | PASS | `test_failed_write_leaves_no_partial_attendance`, `test_failed_payment_write_is_rolled_back`, `test_failed_execution_leaves_no_partial_write` |
| API-07 | PASS | `test_idempotent_replay_same_result_and_conflict_on_different_payload` |
| API-08 | PASS | `test_concurrent_payments_cannot_overpay`, `test_concurrent_same_key_creates_exactly_one_payment` |
| API-09 | PASS | `test_future_sunday_and_holiday_rejected_then_admin_override`, `test_teacher_edit_window_and_admin_reason`, `test_edits_are_recorded_old_to_new_and_audited` |
| API-10 | PASS | `test_percentages_match_oracle_for_every_policy` + `test_attendance_percentage.py` |
| API-11 | PASS | `test_pending_actions.py` (8 tests) |
| API-12 | PASS | `test_find_students.py` (7 tests, independent oracle on the seed) |
| RBAC-03 | PASS | endpoint-level read and write scoping (see matrix) |
| RBAC-08 | NOT RUN | reads audited end to end; exports are Phase 8 |
| RBAC-09 | NOT RUN | students/classes/result sets/pending actions proven; reports are Phase 8 |
| DB-06 | PASS | DB uniqueness + service replay. **Human confirmation of the split still requested** |

## 5. Security checks
- INV-2: every route has a matrix row; role x endpoint test (4 roles + anonymous x 38 routes) passes; deny-by-default test still passes.
- INV-3/5: pending-action request schema rejects `user_id`; preparing writes nothing; only the owner's confirm executes; tampered payload refused (`PAYLOAD_TAMPERED`).
- INV-6/D-07: result sets hold a spec, never rows (asserted on the stored column).
- INV-9: audit metadata allow-list unchanged; sensitive reads log field names only.
- INV-10: money parsed from strings with a strict ASCII regex; no float path (`test_parse_money_rejects`).
- IDOR: out-of-scope and missing records are indistinguishable (D-43).

## 6. Performance (Part C)
Not measured against budgets in this phase (Phase 5 owns PERF-01..04, 09 on the 660k-row dataset). Measured here: query counts only. Every list/detail endpoint <= 10 queries on the standard seed; advanced search uses 9; a 50-row page costs the same number of queries as a 5-row page.

## 7. Known gaps / assumptions
- RBAC-08 and RBAC-09 stay NOT RUN until Phase 8 (exports, reports).
- K3 rows 26 (reports), 27 (chat), `/metrics` belong to Phases 7-8.
- Dashboard cache is per process (D-21, D-35 caveat).
- `POST /invoices/{id}/cancel` is an addition beyond the K3 table, needed by E4.
- Unknown query parameters are ignored rather than rejected (documented in API-04).

## 8. Why-this notes
1. **One CTE for find_students (D-39):** the LLM must never do joins (latency rule 1); one statement is faster and testable against a two-query oracle.
2. **Idempotency + `FOR UPDATE` (D-40):** a retried or racing request must never charge twice.
3. **Services flush, routes commit (D-38):** one request = one transaction; the only exceptions persist failure states on purpose.

## 9. Recommended next phase
Phase 5 — performance baseline on the reference dataset.
