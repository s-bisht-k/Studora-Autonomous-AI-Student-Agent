PHASE 3 GATE REPORT — Authentication, sessions, RBAC, record- and field-level authorization (19 Dec 2026)

## 1. Implemented (plain language)
- **Login** with Argon2id passwords. Unknown email, wrong password, inactive user, locked account and bad MFA code all give the *same* 401; the real reason is only in the audit log. An unknown email still pays for one password hash, so response time does not reveal who exists.
- **Tokens:** 15-minute access JWT (`iss, aud, sub, role, jti, iat, exp`, algorithm pinned to HS256). Refresh token is 256-bit random, stored only as a SHA-256, rotated on every use, and re-presenting an old one revokes the whole family. Delivered in an `httpOnly; Secure; SameSite=Strict; Path=/api/v1/auth` cookie; refresh/logout also need an `X-CSRF-Protection: 1` header.
- **Every request** re-checks the user is still active (≤60 s in-process cache, cleared on any admin change). **The database role wins over the token's role claim.**
- **Rate limiting + lockout:** per IP+username, per IP, per user (`per_user_limit()` ready for chat/reports), and 5 failures → 15-minute lock.
- **TOTP MFA:** enroll/verify, Fernet-encrypted secret, 8 one-time recovery codes stored hashed, `MFA_REQUIRED_ROLES` gating with a restricted "pending" token.
- **`core/permissions.py`:** `Permission` enum, `ROLE_PERMISSIONS` (K2), `Actor`, `scope_students/classes`, `assert_can_access_student/class` (404 for out-of-scope), `project_fields` (K2 student/parent/class field matrix), `require(...)`, `PUBLIC_ROUTES`, and an app-wide deny-by-default guard.
- **Audit service** with a metadata key allow-list (no emails, JWT-like strings, nested objects, long values).
- **Admin API (SUPER_ADMIN only):** create/list/patch users, assign teacher classes, read audit logs (keyset-paginated; reading the log is itself audited). Role/activation/password changes revoke sessions and are audited; nobody can demote or deactivate themselves.
- Migration `0003` adds `users.mfa_recovery_hashes` (ADR D-36). New ADRs D-33…D-37, `docs/PERMISSIONS.md` completed.

## 2. Files created / modified
```
backend/app/core/{security,permissions,ratelimit,pagination}.py   (security/permissions rewritten, others new)
backend/app/core/config.py          (+ARGON2_*, LOGIN_*, RATE_LIMIT_EXPENSIVE, PASSWORD_MIN_LENGTH, ACTOR_CACHE_SECONDS, MFA_ISSUER)
backend/app/services/{audit,auth,users}.py     backend/app/repositories/identity.py
backend/app/schemas/{auth,users}.py            backend/app/api/deps.py
backend/app/api/v1/{auth,users}.py             backend/app/main.py (state wiring, deny-by-default guard, routers)
backend/app/models/identity.py (+mfa_recovery_hashes)   backend/alembic/versions/0003_mfa_recovery_codes.py
backend/pyproject.toml (+PyJWT 2.15.1, pyotp 2.12.5, cryptography 51.0.1; bugbear/coverage config)   backend/uv.lock
backend/tests/conftest.py (+mutable_db_url, api_factory)   backend/tests/api_helpers.py
backend/tests/integration/{test_auth,test_mfa,test_scope_and_admin}.py   backend/tests/integration/test_migrations.py (0003 aware)
backend/tests/unit/{test_permissions,test_audit_and_security}.py   backend/tests/unit/test_error_envelope.py (route guard override)
backend/tests/authz_matrix/test_route_matrix.py
docs/{PERMISSIONS,DECISIONS,DEPENDENCIES,TASKS,ACCEPTANCE_MATRIX}.md   docs/gate-reports/phase-3.md
```

## 3. Commands run and real output (trimmed)
```
$ make check            (final run, after the last code change)
  ruff check app tests scripts      -> All checks passed!
  ruff format --check               -> 73 files already formatted
  mypy (strict, app + scripts)      -> Success: no issues found in 45 source files
  pytest --cov                      -> 396 passed in 681.99s (0:11:21)   TOTAL coverage 97% (1692 stmts, 41 missed)
        app/core/permissions.py 95%  app/core/security.py 100%  app/services/auth.py 93%
        app/services/users.py 96%    app/services/audit.py 100% app/repositories/identity.py 100%
  import-linter                     -> Contracts: 1 kept, 0 broken (INV-4)
  EXIT 0
$ make audit
  pip-audit -> No known vulnerabilities found | bandit -> clean | gitleaks -> no leaks found   EXIT 0
```
New tests this phase: 241 (155 → 396): 37 auth, 6 MFA, 17 scope/admin, 17 route matrix, 164 unit (128 are the K2 role×permission grid).

**Problems found and fixed during the phase (not hidden):**
1. First full run: 8 failures. (a) `test_migrations` assumed `0002` is the latest revision → now tests `0003` and `0002` separately. (b) my API tests created users in the shared seeded database, so the *existing* seed tests saw extra rows → added a second identically-seeded database (`mutable_db_url`) for tests that write. (c) three error-envelope tests registered probe routes with no permission, which the new deny-by-default guard correctly rejected → they now override that one guard explicitly.
2. Coverage first read 86 % because SQLAlchemy runs code in greenlets that coverage does not trace by default; set `concurrency = ["greenlet", "thread"]` (a measurement fix; the lines were already executed by the tests). Real figure 97 %.
3. `make audit`: bandit flagged 3 `assert`s and a constant dummy password → replaced by real fail-closed checks and a runtime-random dummy.
4. **Incident:** while updating docs a script opened `docs/DECISIONS.md` for writing with the Windows default encoding, crashed on "≤", and left the file empty. There is no git history, so I rebuilt it by replaying every recorded write to it from the session transcript (original file + the D-23…D-32 additions), then verified it against the earlier output (32 ADRs, index rows, tail text identical) and re-applied the Phase 3 additions. Nothing is known to be missing, but treat it as "reconstructed": please skim it once. **Recommendation: commit the repo to git now** so this cannot recur.

## 4. Acceptance IDs
| ID | Status | Evidence |
|---|---|---|
| AUTH-01 | PASS | `test_login_returns_access_token_and_sets_refresh_cookie` |
| AUTH-02 | PASS | `test_unknown_wrong_password_and_inactive_are_identical`, `test_unknown_user_still_pays_for_a_password_hash` |
| AUTH-03 | PASS | `test_invalid_tokens_rejected` (7 variants incl. alg=none), tamper, deactivated-user, role-claim tests |
| AUTH-04 | PASS | `test_refresh_rotates_and_old_token_is_dead`, `test_reused_refresh_token_revokes_whole_family`, expiry |
| AUTH-05 | PASS | `test_logout_revokes_session_and_refresh_fails_after` (access JWT lives to `exp`, D-34) |
| AUTH-06 | PASS | 429 per IP+user, per IP, lockout, per-user limiter tests |
| AUTH-07 | PASS | Argon2id parameter test, no hash/password in responses/headers/captured logs, bandit clean |
| AUTH-08 | PASS | cookie-flag test with `COOKIE_SECURE=true`, CSRF-header test |
| AUTH-09 | PASS | `test_mfa.py` (6). Gap: TOTP replay inside its window |
| AUTH-10 | PASS | `test_auth_events_audited_without_secrets`, `test_mfa_events_are_audited` |
| RBAC-01 | PASS | route-registry tests (unregistered route fails) |
| RBAC-02 | PASS | 128-case K2 grid + 9 routes × 4 roles + anonymous. Only Phase-3 routes exist yet |
| RBAC-03 | **NOT RUN** | read-side scope proven at function level; write-side + endpoint level need Phase 4 endpoints |
| RBAC-04 | PASS | `test_student_field_matrix` (exact field sets per role) |
| RBAC-05 | PASS | field + capability level; endpoint level in Phase 4 |
| RBAC-06 | PASS | field + capability level; endpoint level in Phase 4 |
| RBAC-07 | PASS | undeclared route → 403 `ROUTE_NOT_REGISTERED`, even for SUPER_ADMIN |
| RBAC-08 | **NOT RUN** | allow-list and `log_sensitive_read` tested; not yet wired to student/parent endpoints or exports |
| RBAC-09 | **NOT RUN** | function-level 404-indistinguishable IDOR tested; other users' reports/result sets/pending actions don't exist yet |

**By the rules in AGENTS.md this phase is not fully accepted: RBAC-03, -08, -09 are `NOT RUN`.** Their remaining halves cannot exist before the Phase 4 endpoints; the Phase 4 gate ("plus RBAC re-run") is where they close. I did not mark them PASS to make the table green.

## 5. Security checks performed
INV-2 (service-layer `ensure`, record scope, field projection; route guard) · INV-3 (no route takes user_id/role from a client body; admin `PATCH` targets another user by path and is SUPER-only) · INV-8 (deny-by-default test) · INV-9 (log capture + audit allow-list + generic 401; IP stored only as a keyed hash) · token attacks: expired, wrong key/iss/aud, `alg=none`, HS512 swap, tampered payload, forged role claim · refresh theft (reuse → family revoked) · CSRF header · account lockout and spray limits · secrets: MFA secret encrypted, recovery codes hashed, `gitleaks` clean. INV-1/4/5/6/7/10 are not touched by this phase (INV-4 contract still kept).

## 6. Performance
Not in scope for Phase 3. Note: Argon2 at production cost (64 MiB, t=3) is deliberately slow per login (~tens of ms); tests use cheap parameters (1 MiB, t=1) via `FAST_AUTH`; the production defaults are only configuration-validated, not benchmarked.

## 7. Known gaps / deviations / assumptions
- RBAC-03/08/09 partial (above).
- Access JWT remains valid until expiry after logout (D-34). Actor cache/rate limiter/lockout are single-process (D-35); a multi-worker deployment needs shared state.
- TOTP code replay within its window is possible (no last-counter column) (D-36).
- Lockout can be abused to lock a known user for 15 min (D-33).
- `slowapi` not used; small custom limiter instead (recorded in DEPENDENCIES.md).
- `gender` is not in K2 → admin-only.
- `docs/PERMISSIONS.md` route table covers Phase-3 routes only; each later phase must add rows (CI enforces).
- `ruff format .` was run once at repo level and re-formatted the two existing Alembic revision files (whitespace only; `alembic check` and migration round trips still pass).
- Carried: API runs as DB owner in dev (D-31); test suite takes ~11 min; QUAL-04 NOT RUN; Docker volume `pgdata` kept.
- Still awaiting human confirmation: **DB-06** counted PASS for the database half only (service half is Phase 4 API-07).

## 8. Why-this notes
1. **One generic login error + timing parity.** If the message or speed differed, an attacker could list which emails are real. The detail is useful to admins, so it goes to the audit log instead.
2. **Database role beats the token's role.** A token is a signed note saying who you were 15 minutes ago. If an admin demotes someone, the note is stale; trusting the database makes a demotion immediate and makes a forged claim useless.
3. **Route must declare its permission; a test lists all routes.** Forgetting a permission check is the most likely future bug. Making "no declaration" fail closed at runtime *and* fail CI means a new endpoint cannot ship unguarded by accident.

## 9. Recommended next phase
Phase 4 (services and REST APIs: students, classes, attendance, fees, payments, pending actions, result sets, `find_students`), which also closes RBAC-03/-08/-09. First, please `git init`/commit the repo (see Problems §4).
