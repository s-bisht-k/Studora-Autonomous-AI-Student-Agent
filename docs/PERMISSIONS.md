# PERMISSIONS.md — Who can do what, and how the code enforces it (Phase 3)

Source of truth for the matrix: **K2 in `docs/REFERENCE.md`**. Code: `backend/app/core/permissions.py`.
Tests that keep the two in sync: `tests/unit/test_permissions.py` (matrix typed out independently),
`tests/authz_matrix/test_route_matrix.py` (every route × 4 roles + anonymous).

## 1. The three layers (all deny by default)

```mermaid
flowchart LR
    R[Request + Bearer token] --> A{Token valid?<br/>user active?}
    A -- no --> E401[401]
    A -- yes --> P{Layer 1<br/>role holds Permission?}
    P -- no --> E403[403 FORBIDDEN]
    P -- yes --> S{Layer 2<br/>record in scope?}
    S -- no --> E404[404 NOT_FOUND<br/>same as 'does not exist']
    S -- yes --> F[Layer 3<br/>project_fields drops<br/>forbidden columns]
    F --> OUT[Response + audit if sensitive]
```

| Layer | Question | Code | Failure |
|---|---|---|---|
| 1 Capability | May this *role* do this kind of thing? | `ROLE_PERMISSIONS`, `require(...)`, `ensure(actor, perm)` | 403 |
| 2 Record | Is *this record* in the actor's scope? (teachers: assigned classes) | `scope_students`, `scope_classes`, `assert_can_access_student/class` | 404 (D-20) |
| 3 Field | Which *columns* may this role see? | `project_fields(actor, resource, obj)` | field silently absent |

**Deny by default (INV-8):** an app-wide dependency rejects with `403 ROUTE_NOT_REGISTERED` any route that is
neither in `PUBLIC_ROUTES` nor declares `require(...)`. Unknown resource in `project_fields` → 403; unknown
field → dropped. A teacher with no assigned classes sees nothing.

**Simple version:** the role decides which *rooms* you may enter, the assignment decides which *drawers*
in the room are yours, and the field rules decide which *lines on the paper* you may read.

## 2. Roles and demo accounts (synthetic; password = `SEED_PASSWORD`, never in code)

| Role | Emails | Notes |
|---|---|---|
| SUPER_ADMIN | `super1@school.test` … `super4@school.test` | only role that manages users / reads audit |
| SCHOOL_ADMIN | `admin1@school.test` … `admin4@school.test` | cannot record payments unless `SCHOOL_ADMIN_CAN_RECORD_PAYMENT=true` |
| ACCOUNTANT | `accountant1@school.test` … `accountant4@school.test` | fees only; no attendance, no sensitive student fields |
| TEACHER | `teacher1@school.test` … `teacher4@school.test` | **teacher1 is class teacher of 8A**; scoped to assigned classes |

A teacher's classes = `teacher_class_assignments` rows for their `staff.user_id` ∪ classes where they are
`class_teacher_id`. Loaded server-side into `Actor.assigned_class_ids` (never taken from the token or the model).

## 3. Capability matrix (K2) — ✔ allowed · S scoped to assigned classes · A audited · – denied

| Permission | SUPER | SCHOOL | ACCOUNT. | TEACHER |
|---|---|---|---|---|
| USER_MANAGE (users, roles, teacher classes) | ✔A | – | – | – |
| AUDIT_READ | ✔A | – | – | – |
| STAFF_DIRECTORY_READ / STAFF_OWN_READ | ✔ | ✔ | – | own |
| CLASS_READ / CLASS_READ_BASIC | ✔ | ✔ | basic | S |
| STUDENT_READ / STUDENT_READ_BILLING | ✔ | ✔ | billing | S |
| STUDENT_WRITE | ✔ | ✔ | – | – |
| STUDENT_SENSITIVE_READ, PARENT_READ | ✔A | ✔A | – | – |
| ATTENDANCE_READ / ATTENDANCE_WRITE | ✔ | ✔ | – | S (edit window) |
| ATTENDANCE_EDIT_BEYOND_WINDOW | ✔A | ✔A | – | – |
| FEE_STRUCTURE_READ / WRITE | r/w | r | r/w | – |
| INVOICE_READ / INVOICE_WRITE | ✔ / ✔ | ✔ / – | ✔ / ✔ | – |
| PAYMENT_READ | ✔ | ✔ | ✔ | – |
| PAYMENT_RECORD | ✔A | config (default –) | ✔A | – |
| PAYMENT_REVERSE | ✔A | – | ✔A | – |
| DASHBOARD_READ | school | school | fees only | assigned, attendance only |
| FIND_STUDENTS_ATTENDANCE / _FEES / _COMBINED | ✔/✔/✔ | ✔/✔/✔ | –/✔/– | S/–/– |
| REPORT_STUDENT_LIST / ATTENDANCE / FEES / COMBINED / CLASS_SUMMARY | all | all | B / – / ✔ / – / fees part | S / S / – / – / S |
| CHAT_USE, OWN_RESOURCES_USE | ✔ | ✔ | ✔ | ✔ |

"Another user's reports / result sets / pending actions": denied for **everyone** (no admin override in v1).

## 4. Student field matrix (`FIELD_RULES["student"]`)

| Field(s) | SUPER | SCHOOL | ACCOUNT. | TEACHER |
|---|---|---|---|---|
| id, admission_number, full_name, class, section, status | ✔ | ✔ | ✔ | ✔ |
| roll_number | ✔ | ✔ | – | ✔ |
| admission_date, gender¹ | ✔ | ✔ | – | – |
| date_of_birth, address, internal_notes | ✔A | ✔A | – | – |
| attendance_pct, eligible/present/absent/late/excused days | ✔ | ✔ | – | S |
| total_invoiced/paid/refunded, outstanding, overdue_outstanding, pending_invoices | ✔ | ✔ | ✔ | – |

¹ `gender` is not in K2; kept admin-only (deny by default). `project_fields` returns the allowed data plus
`audited_fields` (only those actually returned with a non-null value) so the service calls
`audit.log_sensitive_read(...)` — which records **field names, never values**.
Parent fields (`full_name, phone, email, address, relationship, is_primary_contact`): SUPER/SCHOOL only, all audited.
Class fields: everyone gets `id, grade, section, display_name, strength`; `class_teacher_name, is_active` admins only.

## 5. Route registry (Phases 3-4; later phases must add rows)

| Method + path | Allowed roles | Declared via |
|---|---|---|
| GET `/healthz`, `/readyz`; POST `/api/v1/auth/login` | public | `PUBLIC_ROUTES` |
| POST `/api/v1/auth/refresh` | public (refresh cookie + CSRF header) | `PUBLIC_ROUTES` |
| POST `/api/v1/auth/logout`; GET `/auth/me`; POST `/auth/mfa/enroll`, `/auth/mfa/verify` | any authenticated user (pending-MFA tokens allowed) | `require(allow_mfa_pending=True)` |
| POST/GET `/api/v1/users`; PATCH `/users/{id}`; POST `/users/{id}/classes` | SUPER_ADMIN | `require(USER_MANAGE)` |
| GET `/api/v1/audit-logs` | SUPER_ADMIN | `require(AUDIT_READ)` |
| GET `/students`, `/students/{id}`, `/students/by-admission/{no}`; GET `/classes`, `/classes/{id}` | all four (teacher: assigned classes only; accountant: billing fields / basic class) | `require(STUDENT_READ, STUDENT_READ_BILLING, any_of)` / `CLASS_READ, CLASS_READ_BASIC` |
| POST `/students` | SUPER, SCHOOL | `STUDENT_WRITE` |
| GET `/students/{id}/attendance`; GET `/classes/{id}/attendance`; GET `/attendance/summary` | SUPER, SCHOOL, TEACHER (S) | `ATTENDANCE_READ` |
| POST `/attendance/sessions` | SUPER, SCHOOL, TEACHER (S, edit window) | `ATTENDANCE_WRITE` |
| GET `/students/{id}/fees`; GET `/fees/pending`; GET `/invoices`, `/invoices/{id}` | SUPER, SCHOOL, ACCOUNTANT | `INVOICE_READ` |
| GET `/students/{id}/parents` | SUPER, SCHOOL (audited) | `PARENT_READ` |
| GET `/fees/collection-summary`; GET `/payments` | SUPER, SCHOOL, ACCOUNTANT | `PAYMENT_READ` |
| POST `/invoices`, `/invoices/{id}/cancel` | SUPER, ACCOUNTANT | `INVOICE_WRITE` |
| POST `/payments`; POST `/payments/{id}/reverse` | SUPER, ACCOUNTANT | `PAYMENT_RECORD` / `PAYMENT_REVERSE` |
| GET `/dashboard/summary` | all four (content differs per role) | `DASHBOARD_READ` |
| GET `/students/search/advanced`; POST `/result-sets`; GET `/result-sets/{id}/page` | all four; filters need the matching FIND_STUDENTS_* permission (teacher: attendance only, accountant: fees only, both = admins) | `FIND_STUDENTS_ATTENDANCE / _FEES (any_of)` + service check for `_COMBINED` |
| POST `/chat/transcribe` (voice input) | all four | `CHAT_USE`; per-user `RATE_LIMIT_VOICE`; no audit row (audio and text are never stored) |
| POST `/pending-actions` | all four; the payload type is checked against ATTENDANCE_WRITE / PAYMENT_RECORD | `CHAT_USE` + service `ensure` |
| POST `/pending-actions/{id}/confirm`, `/cancel` | owner only (anyone else gets 404, even SUPER_ADMIN) | `OWN_RESOURCES_USE` + owner filter |
| POST `/reports`; GET `/reports` | all four at route level; the template, columns and class scope are role-checked in the service (see `docs/REPORTS.md` section 3) | `REPORT_*` (any) |
| GET `/reports/{id}/status`, `/download`; POST `/reports/{id}/cancel` | owner only (anyone else 404); download re-checks the role (403 `REPORT_NOT_ALLOWED` + `REPORT_DENIED` audit) | `REPORT_*` (any) + owner filter |

Adding a route without a row in `tests/authz_matrix/test_route_matrix.py::MATRIX` fails CI
(`test_every_route_is_public_by_design_or_in_the_matrix`), and the row must agree with the permission the
route declares (`test_every_non_public_route_declares_a_permission_that_matches_the_matrix`).

## 6. Authentication facts that authorization relies on

* Access JWT (HS256, 15 min): `iss, aud, sub, role, jti, iat, exp, mfa_pending`. **The role is re-read from the database**; the claim is never trusted (D-35).
* User must still be `is_active` (cached ≤ 60 s, cleared on any admin change).
* `mfa_pending` tokens can reach only `/auth/me`, `/auth/logout`, `/auth/mfa/*`.
* Audit metadata key allow-list (`services/audit.py::ALLOWED_METADATA_KEYS`); emails, JWT-shaped strings, nested objects and long values are rejected.

Audit actions written in Phase 3: `AUTH_LOGIN_SUCCESS/FAILED`, `AUTH_REFRESH`, `AUTH_REFRESH_REUSE_DETECTED`,
`AUTH_LOGOUT`, `AUTH_MFA_ENROLL_STARTED`, `AUTH_MFA_VERIFY_FAILED`, `AUTH_MFA_ENABLED`, `USER_CREATED`,
`USER_ROLE_CHANGED`, `USER_ACTIVATED/DEACTIVATED`, `USER_PASSWORD_RESET`, `USER_CLASSES_ASSIGNED`, `AUDIT_LOG_READ`.

## 7. Database-level privileges (enforced since Phase 2)

| DB role | Can | Cannot |
|---|---|---|
| `app` (owner, used by API/worker in dev) | everything the app needs | see known gap |
| `report_ro` (`REPORT_DATABASE_URL`) | `SELECT` on 18 report tables/views | any write/DDL; **no access** to `users`, `refresh_tokens`, `audit_logs`, `chat_*`, `pending_actions`, `result_sets`, `report_jobs` |

**Known gap (D-31):** in dev the API connects as the DB owner. Separate migration-owner/runtime roles are Phase 10.

## 8. IDOR status

* Function level on the seeded DB (Phase 3, `test_scope_and_admin.py`): teacher → other class's student/class is 404 and byte-identical to a non-existent id.
* Endpoint level (student/attendance/fee/report/result-set/pending-action routes): **not yet testable** — those endpoints arrive in Phases 4/8. RBAC-09 is therefore only partially evidenced; the endpoint tests must be added in Phase 4 (see gate report).
