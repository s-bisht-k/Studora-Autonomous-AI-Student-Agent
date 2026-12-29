# PHASE 8 GATE REPORT — Reports (Excel)

Date: 20 December 2026. Written for: the project owner (a fresher AI engineer) who will accept or reject this phase.

**Headline: all 16 RPT items, RBAC-08/09, MCP-02 and PERF-07/08 are `PASS` with evidence, but the last full `make check` was NOT clean: 3 tests failed under machine load and passed again when re-run (details in section 3). Nothing real-LLM related changed: the six live-model items stay `NOT RUN`.**

## 1. Implemented (plain language)
- Seven report templates (K5): student list, student attendance, class-wise attendance, pending fees, fee collection, attendance + fees, class summary. Each is a typed request (a "spec"), never SQL.
- One reviewed, parameterised SQL query per template, run in a READ ONLY database transaction with a statement timeout (ADR D-51).
- Small reports are built during the request (HTTP 200); big or slow ones are queued (HTTP 202) and built by a background worker (`python -m app.worker`) using a Postgres queue with `FOR UPDATE SKIP LOCKED`, heartbeats, stale-job reclaim, retries, cancel (D-52).
- Excel files: `Summary` + `Details` sheets, bold frozen header, autofilter, column widths, `dd-mmm-yyyy` dates, `0.00%`, INR with Indian digit grouping; formulas neutralised; every file reopened and verified before it is released (D-56).
- Role-based column policy: sensitive columns are refused (403), not silently dropped; teachers only get their own classes (D-53).
- Private storage (dir 0700, files 0600, random names, no paths in responses), 24 h expiry, orphan cleanup, owner-only access (404 for others), 410 when expired, role re-check on download, audit trail (D-55).
- "Export those": a result-set handle is turned into a report spec and re-authorised (D-54).
- MCP tools `create_report` and `get_report_status` (17/17 K4 tools); the chat shows a report card (status only) and the model never sees rows.
- Docs: `docs/REPORTS.md`, ADRs D-51..D-56, THREAT_MODEL (reports), RUNBOOK (worker), PERMISSIONS, DEPENDENCIES.

## 2. Files created / modified
Created: `backend/app/reports/{specs,queries,writer,generation,jobs,runner,storage,runtime}.py`, `backend/app/services/reports.py`, `backend/app/api/v1/reports.py`, `backend/app/mcp_server/tools/reports.py`, `backend/tests/reports/{conftest,test_basics,test_policy,test_jobs,test_storage_modes}.py`, `backend/tests/agent/test_reports_chat.py`, `backend/tests/perf/test_report_perf.py`, `docs/REPORTS.md`, `docs/perf/results-reports.json`.
Modified: `app/worker.py` (now a real job loop), `app/main.py`, `app/core/config.py`, `.env.example`, `app/mcp_server/tools/__init__.py`, agent prompt/orchestrator/session state (report event), golden set + `evalset.py` + `run_eval.py` (report cases are no longer deferred), `pyproject.toml` (xlsxwriter 3.3.7, openpyxl 3.1.5, types-openpyxl), `Makefile` (`test-storage`), `docker-compose.yml` (shared `reports` volume for the API and worker; `docker compose config` validates, the containers were not started), route-matrix and API-contract tests, worker/MCP/evalset tests, docs listed above.

## 3. Commands run and real output (trimmed)
| Command | Result |
|---|---|
| `make check`, run 1 (it spanned an 11-hour laptop sleep) | 739 passed, 8 failed, 1 error. 7 failures: my report tests cached login tokens for the whole session, and the access token expires (401s); fixed with an age-based refresh. 1 failure: `test_evalset` still asserted the removed "deferred cases" counter; test updated. 1 error: `test_money_and_balance` Postgres connect `TimeoutError` (known infrastructure flake). All three files re-run: **78 passed, 2 skipped** |
| `make check`, run 2 (clean code, ~61 min) | lint OK, mypy strict OK (97 source files), **747 passed, 3 failed, 12 skipped**, coverage 92 %. The 3 failures: `test_route_matrix[PATCH /users]` and `test_scope_and_admin::test_teacher_with_no_assignments_sees_nothing` (both Postgres connect timeouts: one login took 74 s while I was running `make audit` at the same time). `test_agent_flow::test_turn_deadline_is_enforced` (asserts a 0.6 s deadline ends the turn within 3 s; took 3.15 s). Re-run: route matrix + scope tests **70 passed**. The deadline test **passed twice alone** (5.2 s call time) but failed once more when re-run in a batch, so it is a timing-sensitive test on a slow machine; I did not loosen it |
| `make import-lint` (not reached by the aborted `make check`) | `INV-4 ... KEPT`, 1 kept, 0 broken |
| `make audit` | pip-audit `No known vulnerabilities found`; bandit clean (8 B608 findings in `queries.py` were fixed by annotating the exact allow-listed f-string SQL, after I first put a comment inside a SQL string and caught it by running the tests); gitleaks `no leaks found` |
| `make test-storage` (Linux container `python:3.12-slim`) | `11 passed` (includes the 0700/0600 mode checks that skip on Windows) |
| `make eval` | golden set validation PASS (report cases now count as runnable) |
| `make perf` (reports) | see section 6 |
| `make check` ran **no** perf tests | they skip without `PERF_DATABASE_URL` by design |

## 4. Acceptance IDs
| ID | Status | Evidence |
|---|---|---|
| RPT-01 | PASS | `test_basics.py::test_every_template_runs_and_produces_a_valid_workbook` x7, `::test_every_group_by_runs` |
| RPT-02 | PASS | `test_policy.py::test_role_template_matrix`, `::test_sensitive_columns_are_refused_not_silently_dropped`, `::test_unknown_column_and_unknown_field_are_422`, `::test_teacher_report_is_limited_to_assigned_classes` |
| RPT-03 | PASS | `test_basics.py::test_workbook_formatting_spec` |
| RPT-04 | PASS | `test_policy.py::test_formula_like_student_names_are_neutralized_end_to_end`, `::test_writer_neutralizes_every_dangerous_prefix` |
| RPT-05 | PASS | empty-result case in `test_basics.py` |
| RPT-06 | PASS | `test_basics.py::test_small_reports_are_generated_inline_and_big_ones_are_queued` |
| RPT-07 | PASS | `test_jobs.py` lifecycle tests (completed, failed, cancelled, stale reclaim, expiry) |
| RPT-08 | PASS | `test_jobs.py::test_two_workers_never_share_a_job` |
| RPT-09 | PASS | `test_storage_modes.py` in Linux container (11 passed) + `test_download_headers_and_no_paths_in_responses` |
| RPT-10 | PASS | `test_policy.py::test_only_the_owner_can_see_download_or_cancel`, `::test_role_change_after_creation_blocks_download_and_is_audited` |
| RPT-11 | PASS | `test_jobs.py::test_expired_reports_return_410_and_files_are_deleted`, `::test_orphan_files_are_swept_but_recent_ones_are_kept` |
| RPT-12 | PASS | `test_policy.py::test_audit_rows_exist_and_carry_no_data_values` |
| RPT-13 | PASS | `tests/agent/test_reports_chat.py`, `test_jobs.py::test_mcp_tools_return_status_only_never_rows` (scripted model; real model NOT RUN) |
| RPT-14 | PASS | `test_policy.py` oracle tests for PENDING_FEES (all invoices, to the paisa) and ATTENDANCE_STUDENT (25 students). The other five templates are checked for structure and counts, not value by value |
| RPT-15 | PASS | `tests/perf/test_report_perf.py` (synthetic SELECT, caveat in section 7) |
| RPT-16 | PASS | `test_policy.py::test_identical_request_is_deduplicated` |
| RBAC-08 | PASS | exports audited with key names only |
| RBAC-09 | PASS | other users' reports and result-set handles return 404 |
| MCP-02 | PASS | exactly the 17 K4 tools |
| PERF-07 / PERF-08 | PASS | `docs/perf/results-reports.json` |
| AGT-02/03/04/06/12/13, PERF-05b | NOT RUN | still need a Gemini key and your approval to send prompts |

## 5. Security checks performed
- INV-1/3: spec has `extra="forbid"`; `user_id`, `role`, `sql`, `format=csv` are 422; MCP tool takes no identity. INV-4: `make import-lint` KEPT. INV-5: reports are read-only, no writes. INV-6: the model gets status only (empty preview, no URL, no rows); payload-inspection test. INV-8: five new routes in the route matrix; the API-contract test lists them. INV-9: audit metadata holds key names and hashes only; errors never contain SQL, paths or stack traces. INV-10: money is `NUMERIC`, compared to the paisa against an independent SQL.
- Stop conditions: cross-user leak (none: 404 test), un-neutralised formula (none: end-to-end test with 6 payloads), raw-SQL path from the model (none).

## 6. Performance measured (`docs/perf/results-reports.json`, reference dataset: 3,004 students, 662k attendance rows)
| Budget | Run 1 | Run 2 (slower machine) | Target |
|---|---|---|---|
| PERF-07 sync 5,000 rows, worst of 5 | 1.51 s | 2.69 s | < 10 s |
| PERF-08 async 50,000 rows, end to end | 14.3 s | 23.7 s | < 90 s |
| PERF-08 Python heap peak extra | 6.6 MB | 6.6 MB | < 300 MB |
| Real PENDING_FEES (5,737 rows, async) | 3.9-5.9 s | 12.7-15.2 s | (no budget) |

## 7. Known gaps / deviations / assumptions
1. **50k test is synthetic.** No K5 template returns 50,000 rows on the reference data (the biggest return about 3,000-5,700). The test replaces only the SELECT with `generate_series`; everything else is the real pipeline. A real 50k-row report was not run.
2. **Memory is Python-heap only** (`tracemalloc`); process RSS was not measured (no `psutil` dependency).
3. **Real PENDING_FEES is slower than the synthetic test** and its time swings 3x between runs on this machine. The probe query runs once and the file query runs again; reusing the probe result for sub-limit jobs is already done inline, but queued jobs re-run the query. Possible fix: a covering index on open invoices. Not done, not tuned.
4. **File modes cannot be tested natively on Windows**; they are verified in a Linux container (`make test-storage`), not in the Docker API/worker images themselves.
5. **`make check` was not green on its last full run** (3 load-induced failures, section 3). `test_turn_deadline_is_enforced` is timing-sensitive; I left its 3 s bound unchanged.
6. RPT-14 covers two templates by independent oracle; the other five are structural. A read-only DB role is supported (`REPORT_DATABASE_URL`) but not provisioned.
7. Live-model items stay `NOT RUN`; golden-set report cases are validated but not scored live.
8. Open questions to you (not blocking): confirm DB-06 counts the DB half and service half; whether to `git init`/commit; a Gemini key + real model names + approval for a live `make test-llm`.

## 8. Why-this notes
- **Spec, not SQL (D-51):** the model can only ask from a fixed menu; each menu item is one human-reviewed query on a read-only connection. A bug cannot write, and a clever prompt cannot invent a query.
- **Inline first, queue second (D-52):** most reports finish in under two seconds, so the user gets the file in the same request; the queue only exists for the heavy ones, and needs no new infrastructure.
- **Refuse, do not trim (D-53):** a smaller file than requested would pass as complete; an explicit refusal is honest and auditable.

## 9. Recommended next phase
Phase 9 (Streamlit frontend, ADR D-27) after you look at this report. Before that, please decide the open questions in section 7 item 8.
