# PRIVACY — data inventory, minimisation, retention, provider settings

> **Not legal advice.** This is an engineering description of what the system does with personal data, written to help
> the school's data-protection review. India's Digital Personal Data Protection Act, 2023 (DPDP) treats data about
> children specially (verifiable parental consent, no tracking or behavioural monitoring, no harmful processing).
> The school (the data fiduciary) must have counsel confirm its lawful basis, consent records, notices and breach
> process before using real student data. Everything in this repository is **synthetic** data.

## 1. Data inventory

| Data | Where | Who can see it (role) | Sensitivity |
|---|---|---|---|
| Student name, admission number, class, status | `students`, `enrollments` | All staff, teacher limited to own classes | Child personal data |
| Student DOB, address, parent name/phone/email | `students`, `parents`, `student_parents` | SUPER_ADMIN, SCHOOL_ADMIN (field-level; teacher and accountant get a reduced view) | High |
| Internal notes | `students.internal_notes` | SUPER_ADMIN, SCHOOL_ADMIN | High; never sent to the LLM |
| Attendance | `attendance_*` | Teacher (own classes), admins | Child personal data |
| Invoices, payments, refunds | `invoices`, `payments`, `refunds` | Accountant, admins | Financial |
| Staff accounts: email, name, role, password hash (Argon2id), optional TOTP secret | `users` | Admins | Credentials |
| Refresh tokens (hashed), login lockout counters | `refresh_tokens` | Nobody (server only) | Credentials |
| Audit log (who/what/when, old/new values, no secrets) | `audit_logs` | Admins | Accountability |
| Chat sessions and messages | `chat_sessions` | Owner only | May contain names the user typed |
| Pending actions, result-set specs | `pending_actions`, `result_sets` | Owner only | Operational |
| Report files (xlsx) | `REPORT_STORAGE_DIR` (0700/0600) | Owner only, role re-checked at download | Contains whatever the report holds |
| Application logs | stdout | Operators | Must contain no PII (INV-9) |

## 2. Minimisation

* Roles get the least data needed. Field-level rules hide DOB, address and parent contacts from teachers and accountants (`docs/PERMISSIONS.md`).
* **Student-list reports** default to non-sensitive columns; asking for a forbidden column is refused with the allowed list (DEMO-14).
* Logs carry ids, timings and outcome only. `LOG_LLM_PAYLOADS=false`, and production start-up refuses `true`.
* `/metrics` has no ids, names or SQL, and is off unless a token is configured.

## 3. What goes to the LLM provider (Gemini)

Sent: the user's own typed message; short conversation history; tool results reduced to **counts, aggregates, a small preview of first name + admission number, and handles** (`result_set_id`); the system prompt and role-visible tool schemas.

Never sent: surnames, phone numbers, emails, addresses, DOB, parent data, internal notes, report rows, download URLs, tokens, passwords, database credentials, or full datasets (INV-1, INV-6, D-48). Evidence: `test_provider_payload_has_no_surnames_phones_emails_addresses_or_notes`, `test_parent_details_are_never_shown_to_the_model`, `test_chat_creates_a_report_and_the_model_never_sees_rows`.

**Voice input (D-67):** when a user records a question, the audio (max 30 s, 2 MB) is sent to the same provider with the fast model to be transcribed. It is held in memory only for that request: never written to disk, logged or audited (logs carry byte size, seconds and timings only). The transcript goes back to the user to review; it reaches the chat model only if they press Send. Voices are personal data: tell staff the mic sends their recording to the provider, and apply the same provider settings below (no training on prompts, region, retention). Evidence: `tests/agent/test_voice_api.py::test_audio_and_transcript_never_appear_in_logs`.

A first name plus an admission number still identifies a child to anyone holding the school's records. It is the minimum that lets the model resolve "Aman in 8A"; a stricter mode (handles only) would make name-based questions fail.

**Provider settings the operator must verify** (cannot be verified from code): use a paid/enterprise API tier whose terms exclude training on prompts; select a region that satisfies the school's data-residency view; confirm provider data-retention settings; keep the API key in a secret store, rotate on exposure. The free tier of consumer AI services is not suitable for real student data.

## 4. Retention

| Data | Rule | Mechanism |
|---|---|---|
| Chat sessions | `CHAT_RETENTION_DAYS` (default 90); the user can delete their own sessions any time | hourly purge |
| Pending actions | expire after `PENDING_ACTION_TTL_MINUTES` (10); finished ones deleted after 30 days | hourly purge |
| Result sets | expire after 2 h; deleted a day later | hourly purge |
| Refresh tokens | deleted 7 days after expiry | hourly purge |
| Report files and rows | expire after `REPORT_TTL_HOURS` (24); file deleted by the worker | worker cleanup |
| Audit log | kept (accountability); contains ids and changed values, no secrets | never purged |
| Business records | kept per the school's own policy; no automatic deletion is implemented | **gap**: no student erasure / anonymisation workflow in v1 |

Evidence: `backend/tests/integration/test_ops.py::test_retention_removes_only_what_is_expired`, `tests/reports/` cleanup tests, `tests/unit/test_log_redaction.py`.

## 5. Minors

Students are children. v1 has **no parent or student login**, no messaging, no tracking beyond attendance the school already records, and no profiling. Staff only. If a parent portal is added later, verifiable parental consent and a notice flow must be designed first.

## 6. Open items for the school

1. Name a data-protection contact and a breach-response owner.
2. Add a student erasure/anonymisation procedure (not implemented).
3. Decide the retention period for audit and business records.
4. Review the provider agreement (section 3).
5. Backups hold full personal data: protect `backups/` (git-ignored) with disk encryption and restricted access.
