# REPORTS — how Excel reports work (Phase 8)

> Plain version: a report is **a saved question the school is allowed to ask**, answered into an Excel file.
> The chatbot never sees the answer. It only learns "report #123 is ready" and the person clicks Download.

## 1. Lifecycle (natural language to downloadable file)

```mermaid
flowchart LR
    U["Staff: export 8A students below 75 percent"] --> M["Model picks a tool:<br/>create_report(type, filters)"]
    M --> T["MCP tool: typed, no user_id, no SQL"]
    T --> A["POST /reports<br/>(caller's own token)"]
    A --> V{"Validate spec<br/>role, template, columns,<br/>date range, class scope"}
    V -- denied --> D["403/422 + REPORT_DENIED audit"]
    V -- ok --> P["Probe query<br/>LIMIT sync_max+1<br/>READ ONLY txn"]
    P -- "small and fast" --> I["Build inline<br/>HTTP 200 COMPLETED"]
    P -- "large or slow" --> Q["Job QUEUED<br/>HTTP 202"]
    Q --> W["Worker: claim SKIP LOCKED<br/>heartbeat, stream rows"]
    I --> X["XlsxWriter constant_memory<br/>Summary + Details"]
    W --> X
    X --> C["Reopen with openpyxl:<br/>no formulas, row count, size cap"]
    C --> S["Private file 0600<br/>random name, expires in 24 h"]
    S --> R["Chat shows a report card<br/>(status only, never rows)"]
    R --> DL["Browser: GET /reports/id/download<br/>owner + role re-checked + audited"]
```

Job states: `QUEUED -> PROCESSING -> COMPLETED -> EXPIRED`, or `FAILED` / `CANCELLED`. A stale `PROCESSING` job is returned to `QUEUED` (or `FAILED` with `WORKER_LOST` after `REPORT_MAX_ATTEMPTS`).

## 2. Templates (K5)

| `report_type` | Who | One row per | Main filters |
|---|---|---|---|
| `STUDENT_LIST` | all roles | student | `class`, `status`, `academic_year` |
| `ATTENDANCE_STUDENT` | SUPER, SCHOOL, TEACHER | student | `date_from/to`, `class`, `below`, `above` |
| `ATTENDANCE_CLASSWISE` | SUPER, SCHOOL, TEACHER | class section | `date_from/to`, `threshold` |
| `PENDING_FEES` | SUPER, SCHOOL, ACCOUNTANT | pending invoice | `class`, `overdue_only`, `outstanding_min/max`, `due_from/to` |
| `FEE_COLLECTION` | SUPER, SCHOOL, ACCOUNTANT | group (`day/month/class/fee_type/method`) | `date_from/to`, `group_by` |
| `STUDENT_ATTENDANCE_AND_FEES` | SUPER, SCHOOL | student | attendance range and below, fee status, outstanding range |
| `CLASS_SUMMARY` | all roles (columns differ) | class section | `date_from/to` |

Defaults and definitions follow Part E: attendance percentage is `(PRESENT + LATE x late_weight) / (PRESENT + LATE + ABSENT [+ EXCUSED])`, students with no eligible days are blank ("no data"), money is `NUMERIC`, outstanding is `net - paid + refunded`, and the default range is the academic year to date. The Summary sheet always states the applied range, filters, definitions, row count, generator role and an IST timestamp.

## 3. Column policy (D-53)

* Every template has a column allow-list; `columns` selects a subset and `sort` must be an allowed key.
* Sensitive columns (`date_of_birth`, `parent_name`, `parent_phone`) and `admission_date` are SUPER/SCHOOL only and are not in the defaults.
* `roll_number` is hidden from ACCOUNTANT; `CLASS_SUMMARY` hides attendance columns from ACCOUNTANT and fee columns from TEACHER.
* TEACHER reports contain only students of their assigned classes (scope is part of the WHERE clause).
* A role asking for a column it cannot see gets `403 COLUMN_NOT_ALLOWED` (listing what it may ask for); a column that does not exist gets `422 UNKNOWN_COLUMN`.

## 4. Workbook format (RPT-03)

Sheets `Summary` and `Details`. Details: bold frozen header row, autofilter, column widths, dates `dd-mmm-yyyy`, percentages `0.00%` (stored as fractions), money in INR with Indian digit grouping, totals row on money columns where it makes sense. Empty results still produce a valid workbook with an explanatory message.

## 5. API

| Endpoint | Behaviour |
|---|---|
| `POST /reports` | body `{"spec": {...}}` **or** `{"result_set_id": "...", "columns": [...]}`; 200 if completed inline, 202 if queued; identical request within `REPORT_DEDUPE_MINUTES` returns the existing report (`deduplicated: true`, never across users) |
| `GET /reports` | the caller's own reports, newest first (keyset pagination) |
| `GET /reports/{id}/status` | status, row count, expiry, human message, relative `download_url` when ready |
| `GET /reports/{id}/download` | the .xlsx as an attachment (`no-store`, `nosniff`); 404 other users, 409 not ready, 410 expired, 403 role revoked |
| `POST /reports/{id}/cancel` | cancels a queued/processing job (409 otherwise) |

## 6. Audit

`REPORT_REQUESTED`, `REPORT_GENERATED` (also a sensitive-read record when sensitive columns were included), `REPORT_DOWNLOADED`, `REPORT_DENIED`. Metadata holds the report type, a filter hash, row count and column *keys* only; never values, names, phones or tokens (INV-9).

## 7. Where things are

`app/reports/{specs,queries,writer,generation,jobs,runner,storage,runtime}.py`, `app/services/reports.py`, `app/api/v1/reports.py`, `app/worker.py`, `app/mcp_server/tools/reports.py`; tests in `backend/tests/reports/`, `tests/agent/test_reports_chat.py`, `tests/perf/test_report_perf.py`.
