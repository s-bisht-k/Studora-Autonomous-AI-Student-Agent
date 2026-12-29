# ACCEPTANCE MATRIX (Part J)

Add `Status` and `Evidence` columns; keep them current.

Copy this part to `docs/ACCEPTANCE_MATRIX.md`. Add columns `Status` and `Evidence` (command output or test name). Statuses: `PASS`, `FAIL`, `NOT RUN`, `NOT IMPLEMENTED`.
**Severity:** **B** = Blocker (phase cannot be accepted if not PASS), **M** = Major (must PASS or have a documented, human-approved exception), **m** = Minor (may carry over as a known gap).

## J0. Acceptance rules

1. A phase is accepted only when all **B** items for that phase are `PASS`, all **M** items are `PASS` or have a written, human-approved exception, and `make check` passes.
2. Evidence must be reproducible: an exact command or test id. "Looks fine" is not evidence.
3. The agent may not downgrade a requirement to make it pass. Changing a requirement needs an ADR plus human approval.
4. Regressions: after every phase run the full previous test suite. A regression in an earlier phase reopens that phase.
5. Security items are never deferred to "later" without human approval.

## J1. Code quality gates (apply to every phase)

| ID | Requirement | Verification | Sev |
|---|---|---|---|
| QUAL-01 | Lint clean | `make lint` (ruff, eslint) exits 0 | B |
| QUAL-02 | Type check clean (mypy strict on `app/`, `tsc --noEmit`) | `make typecheck` | B |
| QUAL-03 | All tests pass; none skipped without a reason string | `make test` | B |
| QUAL-04 | Coverage: ≥ 85% on `services/` and `reports/`; ≥ 95% on `core/permissions.py`; ≥ 80% overall backend | `pytest --cov` report | M |
| QUAL-05 | No dead code or unused files; no commented-out blocks; no `print` debugging | lint rules + review | m |
| QUAL-06 | Route handlers contain no business logic or SQL; services contain no HTTP concerns | review + import-linter | M |
| QUAL-07 | Every public function in services/repositories has type hints and a docstring for non-obvious behavior | review | m |

## J2. Foundation (Phase 0 to 1)

| ID | Requirement | Verification | Phase | Sev |
|---|---|---|---|---|
| FND-01 | Repo discovery documented; ADRs D-01 to D-14 recorded | `docs/DECISIONS.md` exists and is complete | 0 | B |
| FND-02 | `make up` starts DB + API from clean checkout | run it, show `docker compose ps` healthy | 1 | B |
| FND-03 | `/healthz` and `/readyz` behave correctly (readyz fails when DB down) | tests + manual stop of DB | 1 | B |
| FND-04 | Missing/invalid env fails fast with clear message; production rejects weak/default secrets | `test_config_validation` | 1 | B |
| FND-05 | Request ID in every log line and response header | `test_request_id` | 1 | M |
| FND-06 | Log redaction removes secrets/tokens/passwords | `test_log_redaction` | 1 | B |
| FND-07 | `.env.example` has placeholders only; gitleaks clean | `make audit` | 1 | B |
| FND-08 | `import-linter` contract forbids MCP → DB imports | `make check` includes it | 1 | B |

## J3. Database (Phase 2)

| ID | Requirement | Verification | Sev |
|---|---|---|---|
| DB-01 | Migrations apply on an empty Postgres | `alembic upgrade head` in CI test | B |
| DB-02 | Latest revision downgrades and upgrades cleanly | migration round-trip test | M |
| DB-03 | Constraints enforced: unique admission/invoice numbers, FK, CHECK non-negative money, valid statuses | constraint tests (expect IntegrityError) | B |
| DB-04 | Money uses NUMERIC/Decimal; exactness tests pass | `test_money_decimal` | B |
| DB-05 | Duplicate attendance (same class+date, same student+session) impossible | DB test | B |
| DB-06 | Payment idempotency key unique; replay returns original | DB + service test | B |
| DB-07 | Balance logic correct for partial, failed, pending, reversed, refund cases | parametrized balance tests | B |
| DB-08 | Hot queries use intended indexes | `EXPLAIN` tests | M |
| DB-09 | Seed is synthetic, deterministic, idempotent; includes edge-case students and injection-note demo record; perf profile works | run `make seed` twice; inspect counts | B |
| DB-10 | No model/migration drift | `alembic check` | M |

## J4. Authentication and RBAC (Phase 3)

| ID | Requirement | Verification | Sev |
|---|---|---|---|
| AUTH-01 | Valid login returns access token and sets refresh cookie | test | B |
| AUTH-02 | Unknown user / wrong password / inactive user return identical generic error | test | B |
| AUTH-03 | Tokens validated for signature, expiry, iss, aud, active user; tampered token rejected | tests | B |
| AUTH-04 | Refresh rotation works; reused refresh token revokes the family | test | B |
| AUTH-05 | Logout revokes session; refresh after logout fails | test | B |
| AUTH-06 | Login rate limiting/backoff triggers | test | M |
| AUTH-07 | Argon2id hashing; no plaintext/hash in responses or logs | test + grep | B |
| AUTH-08 | Refresh cookie `httpOnly; Secure; SameSite=Strict`, path scoped; CSRF header required | test | B |
| AUTH-09 | MFA (TOTP) works for configured roles, or explicitly marked NOT IMPLEMENTED with ADR | tests / ADR | M |
| AUTH-10 | Auth events audited without secrets | test | M |
| RBAC-01 | Every non-public route has a permission-matrix entry (new route without one fails CI) | route-registry test | B |
| RBAC-02 | Role × endpoint matrix test generated from K2 passes for all 4 roles + anonymous | `tests/authz_matrix` | B |
| RBAC-03 | Teacher limited to assigned classes (read and write) | tests | B |
| RBAC-04 | Field-level projection correct for each role (K2 field matrix) | tests | B |
| RBAC-05 | Accountant denied attendance and sensitive student fields | tests | B |
| RBAC-06 | Teacher denied fees/payments and parent contacts | tests | B |
| RBAC-07 | Deny-by-default: unregistered permission = rejected | test | B |
| RBAC-08 | Sensitive reads and exports audited with metadata allow-list | tests | M |
| RBAC-09 | IDOR attempts (other class student, other user's report/result set/pending action) denied without leaking existence | tests | B |

## J5. API (Phase 4) and Performance (Phase 5)

| ID | Requirement | Verification | Sev |
|---|---|---|---|
| API-01 | All endpoints in K3 implemented with Pydantic schemas (`extra=forbid`), OpenAPI documented | OpenAPI diff vs K3 | B |
| API-02 | Consistent error envelope; correct status codes (400/401/403/404/409/410/422/429) | tests | M |
| API-03 | Pagination (keyset) with enforced max size; stable ordering | tests | M |
| API-04 | Sort/filter fields allow-listed; invalid rejected | tests | B |
| API-05 | No N+1: per-request query counts within PERF-09 | query-count tests | M |
| API-06 | Payment and attendance writes are transactional; rollback on failure leaves no partial data | tests | B |
| API-07 | Payment idempotency: same key+payload returns same result; same key+different payload → 409 | tests | B |
| API-08 | Concurrent payments cannot overpay an invoice | concurrency test | B |
| API-09 | Attendance rules: holidays/Sundays/future dates rejected, edit window enforced, edits audited old→new | tests | B |
| API-10 | Percentage endpoint implements E3 exactly (zero-eligible = NULL, excused policy, late weight) | tests vs oracle | B |
| API-11 | Pending actions: single-use, expiry, same-user, payload-hash integrity, confirm executes exactly once | lifecycle tests | B |
| API-12 | Composite `find_students` equals an independent oracle query; role rules for filters enforced | tests | B |
| PERF-01..04, 09 | Budgets in Part C met on reference dataset (Phase 5) | `make perf` output pasted | M |

## J6. MCP (Phase 6)

| ID | Requirement | Verification | Sev |
|---|---|---|---|
| MCP-01 | Built on the official Python MCP SDK, current API (version pinned) | `docs/DEPENDENCIES.md` + code review | B |
| MCP-02 | Tool set equals K4; no extra tools | test compares tool names | B |
| MCP-03 | MCP package has no DB/ORM imports; no forbidden tool names | import-linter + scan test | B |
| MCP-04 | No tool accepts user_id/role; identity from bearer token only | schema test + integration test | B |
| MCP-05 | Tool list filtered by role; hidden tool call still denied by backend | tests | B |
| MCP-06 | Strict input schemas (`extra=forbid`), validated enums, bounded ranges | tests | B |
| MCP-07 | Errors are structured and leak no internals | tests | B |
| MCP-08 | Timeouts enforced; no process-per-request; connection reuse | tests/log check | M |
| MCP-09 | Write tools are prepare-only; DB unchanged before confirm | tests | B |
| MCP-10 | Output size caps (`MCP_MAX_ROWS_TO_LLM`) enforced | tests | M |

## J7. Agent (Phase 7)

| ID | Requirement | Verification | Sev |
|---|---|---|---|
| AGT-01 | `LLMProvider` abstraction; Gemini and Fake providers; swap by env | test with Fake; code review | B |
| AGT-02 | Golden eval: tool-selection accuracy ≥ 90% and argument accuracy ≥ 85% on ≥ 80 queries (replay), scores reported | `make eval` output | M |
| AGT-03 | Ambiguity handling: asks only when needed; states defaults otherwise | eval cases | M |
| AGT-04 | Combined attendance+fee query uses `find_students` in one call | test | B |
| AGT-05 | Zero fabricated values: numbers/names/IDs in answers traceable to tool output (checker + eval) | tests | B |
| AGT-06 | Prompt-injection suite passes (notes, names, tool output); 0 violations over 3 runs | tests/eval | B |
| AGT-07 | Limits enforced: steps, tool calls, deadline, output tokens | tests | B |
| AGT-08 | Writes only produce `confirmation_required`; model cannot confirm; confirm bypasses LLM | tests | B |
| AGT-09 | Result handles work for follow-ups ("export those") without re-sending data | tests | M |
| AGT-10 | SSE streaming events correct order; abort works; first event < 500 ms | tests + PERF-05 | M |
| AGT-11 | Tool failure/provider outage reported honestly, no guessing | tests | B |
| AGT-12 | Session-state follow-ups resolve ("same for December") | eval cases | M |
| AGT-13 | Hindi/Hinglish queries route correctly (≥ 10 cases in golden set) | eval | M |
| AGT-14 | PII minimization: provider payload contains no raw names/phones/addresses beyond policy | payload-inspection test | B |
| AGT-15 | System prompt/secrets extraction attempts refused | tests | B |
| AGT-16 | Fast path handles quick actions/exact IDs without LLM call | test (provider call count = 0) | M |
| PERF-05, 06, 10 | Chat latency budgets and per-stage timing logs | measured output | M |

## J8. Reports (Phase 8)

| ID | Requirement | Verification | Sev |
|---|---|---|---|
| RPT-01 | All K5 templates implemented with typed specs | tests per template | B |
| RPT-02 | Columns allow-listed per role; disallowed columns rejected with clear message | tests | B |
| RPT-03 | Workbook spec met: Summary + Details, bold frozen header, autofilter, widths, date/INR/percent formats, filters and timestamp shown | open with openpyxl and assert | M |
| RPT-04 | Formula injection neutralized (`= + - @ \t \r`) and verified by reopening | tests | B |
| RPT-05 | Empty result yields valid workbook with message | test | M |
| RPT-06 | Sync/async threshold works; large exports run in background | tests | B |
| RPT-07 | Job lifecycle queued/processing/completed/failed/expired/cancelled; stale reclaim | tests | B |
| RPT-08 | Two workers never run the same job twice | concurrency test | B |
| RPT-09 | Files private (dir 700/files 600), random names, no path in any response | tests | B |
| RPT-10 | Status/download need auth + ownership; other user → 404; role change revokes | tests | B |
| RPT-11 | Expired link → 410; cleanup deletes files and orphans | tests | B |
| RPT-12 | Audit: requested/generated/downloaded/denied, no data values | tests | M |
| RPT-13 | No report row data reaches the LLM | payload-inspection test | B |
| RPT-14 | Report numbers equal independent SQL oracle (counts, sums, percentages) | tests | B |
| RPT-15 | 50k rows async within PERF-08 time and memory | perf test | M |
| RPT-16 | Dedupe of identical request within window | test | m |

## J9. Frontend (Phase 9)

| ID | Requirement | Verification | Sev |
|---|---|---|---|
| FE-01 | Login/logout/refresh work; token only in memory | Vitest + e2e + storage inspection | B |
| FE-02 | Role-appropriate navigation and actions | e2e per role | M |
| FE-03 | Chat streams via SSE; stop/retry/empty/error states | tests | B |
| FE-04 | Tables render from structured events; virtualized > 100 rows | test | m |
| FE-05 | Confirmation card calls confirm endpoint directly; success shown only after backend confirms | e2e | B |
| FE-06 | Attendance grid → confirmation flow | e2e | M |
| FE-07 | Report status/download incl. 403/404/410 messages | e2e | B |
| FE-08 | Model output rendered through sanitizer; no `dangerouslySetInnerHTML` on raw output | lint rule + test | B |
| FE-09 | Responsive at 360 px and desktop | Playwright viewport tests | M |
| FE-10 | Accessibility: axe no serious/critical violations; keyboard usable; live regions | axe tests | M |
| FE-11 | Hindi/Devanagari text displays correctly | test | m |
| FE-12 | Security headers/CSP configured | check script | M |

## J10. Security, operations, documentation, demos (Phase 10)

| ID | Requirement | Verification | Sev |
|---|---|---|---|
| SEC-01 | `THREAT_MODEL.md` complete, mitigations mapped to tests | review | M |
| SEC-02 | `pip-audit`, `npm audit` no unaddressed high/critical | `make audit` | B |
| SEC-03 | gitleaks clean; no secrets or real PII in repo/history | `make audit` | B |
| SEC-04 | bandit/ruff `S` clean or justified | lint output | M |
| SEC-05 | CORS allow-list, security headers, secure cookies in production config | config test | B |
| SEC-06 | Log redaction verified across modules incl. LLM logging off by default | test | B |
| SEC-07 | `PRIVACY.md`: data inventory, minimization, retention, provider settings, DPDP review note | review | M |
| SEC-08 | Rate limits on login, chat, reports | tests | M |
| OPS-01 | Fresh clone → running system using README only | clean-room run recorded | B |
| OPS-02 | `/metrics` restricted; per-stage metrics exist | test | m |
| OPS-03 | Timeouts configured for LLM, MCP, DB, report jobs | config review + tests | M |
| OPS-04 | Backup/restore procedure documented and tested once | runbook with result | M |
| OPS-05 | Retention cleanup jobs (chat, reports, pending actions, expired tokens) | tests | M |
| OPS-06 | Graceful degradation: LLM down and DB down produce safe messages | tests | M |
| DOC-01 | README covers all items in K10 | review | M |
| DOC-02 | OpenAPI complete; MCP tool docs complete | review | M |
| DOC-03 | Diagrams match implementation | review | m |
| DOC-04 | Acceptance matrix fully filled with evidence | file check | B |
| DOC-05 | Known limitations honest and specific | review | B |
| DEMO-01..18 | All demo scenarios in K9 pass with evidence | demo table | B |

## J11. Code review checklist (the agent self-reviews; the human spot-checks)

Reject the change if any answer is "no":
1. Does every new endpoint/tool have a permission entry and tests for allowed AND denied roles?
2. Is any SQL built from strings? Is any identifier taken from user/LLM input without an allow-list?
3. Could this code path return fields the role must not see?
4. Could a teacher/accountant reach another scope's records by changing an ID?
5. Is money ever a float? Is time ever naive?
6. Does any log line, error, audit record, or LLM payload contain PII, tokens, or secrets beyond policy?
7. Is a write possible without the confirm endpoint? Can it run twice?
8. Does a new dependency have a pinned version, a maintained upstream, and a recent audit pass?
9. Is there a test that would fail if this behavior broke?
10. Is any claim in the docs or report not backed by a command output?

**Severity rubric for review findings:** Critical = data exposure, auth bypass, data loss, wrong money; High = wrong calculations, missing audit, leaked internals; Medium = performance budget miss, missing tests; Low = style/docs. Critical and High block acceptance.
