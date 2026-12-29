# PHASE 7 GATE REPORT — Agent and chat

Date: 19 December 2026. Written for: the project owner (a fresher AI engineer) who will accept or reject this phase.

**Headline: the agent pipeline is built and tested with a scripted model. No real LLM was ever called (no key, model names unverified), so everything that depends on how a real model behaves is `NOT RUN`, not passed.**

## 1. Implemented (plain language)
- A provider interface for the model (`LLMProvider`), a scripted test provider, and a Gemini adapter (written against the installed SDK, **never run against Google**).
- The orchestrator: role-filtered tools, parallel tool calls, step/tool-call/deadline/token limits, retry and escalation, honest provider-error messages.
- Safety layer: the model sees only first names + admission numbers (no surnames, phones, emails, addresses, DOB, notes, parent data); tool data is fenced as untrusted; secret-shaped text and system-prompt echoes in answers are replaced.
- An answer checker: every number/date/admission number in an answer must come from tool output (or the user's own message); otherwise one regeneration, then a templated answer.
- Session state (class, date range, last result handle, last student) so follow-ups like "those" work without re-sending data.
- Fast path: exact admission number and five quick actions never call the model.
- Chat API: `POST /chat/messages` (SSE), list sessions, list messages, delete session; owner-only; retention cleanup; confirm/cancel buttons handled without the model.
- Golden set of 97 cases (16 Hindi/Hinglish, 21 no-tool/refusal cases) with a validator and scorer; `make eval`, `make test-llm`.
- Migration 0004 (`chat_sessions.state`), THREAT_MODEL.md, ADRs D-47..D-50, runbook, dependency notes.

## 2. Files created / modified
Created: `backend/app/agent/{providers/{base,fake,gemini}.py, safety.py, prompts.py, checker.py, session_state.py, router.py, render.py, orchestrator.py, runtime.py, evalset.py}`, `backend/app/services/chat.py`, `backend/app/api/v1/chat.py`, `backend/alembic/versions/0004_chat_session_state.py`, `backend/scripts/run_eval.py`, `backend/tests/agent/{conftest,test_agent_flow,test_agent_security,test_evalset}.py`, `backend/tests/unit/test_agent_units.py`, `backend/tests/perf/test_chat_budgets.py`, `eval/golden_queries.jsonl`, `docs/THREAT_MODEL.md`, `docs/perf/results-chat.json`.
Modified: `app/main.py` (lifespan starts the MCP gateway and retention task; `create_app(settings, llm_provider)`), `app/models/platform.py`, route matrix, API contract and migration tests, `Makefile` (`eval`, `test-llm`), DECISIONS, DEPENDENCIES, RUNBOOK, TASKS, ACCEPTANCE_MATRIX.

## 3. Commands run and real output (trimmed)
| Command | Result |
|---|---|
| `make check` (full run, 68 min because the machine slowed down) | lint OK, mypy OK (86 files), pytest: **694 passed, 7 skipped, 1 error**, coverage 93 % |
| the 1 error | `test_constraints.py::test_discount_above_gross...` **setup** failed with `TimeoutError` after 60 s connecting to Postgres (infrastructure stall, not an assertion). Re-run of the whole file: `24 passed in 58.52s` |
| `make import-lint` (not reached by the aborted `make check`, run separately) | `INV-4: MCP server never touches the database layer KEPT`, 1 kept, 0 broken |
| `make typecheck`, `make lint` (after final edit) | `Success: no issues found in 86 source files`, `134 files already formatted` |
| `make audit` | pip-audit `No known vulnerabilities found`, bandit clean, gitleaks `no leaks found` (first run flagged a fake key in my own test; fixed by building the string at runtime) |
| `make eval` | `GOLDEN SET VALIDATION: PASS` (97 cases, 16 non-English; dataset structure only) |
| `make test-llm` | `LIVE EVAL: NOT RUN (GEMINI_API_KEY is unset or a placeholder; nothing was sent to any provider)`, exit 2 |
| `make perf`-style run: `pytest tests/perf/test_chat_budgets.py -m perf` against `school_perf` | 1 passed (numbers in section 6) |

Honesty note: the final `make check` run did not finish green in one piece (1 infrastructure error, then re-run of that file). One trivial test (`test_provider_is_chosen_by_environment_setting`) and the fixture tweak in `test_agent_units.py` were in that run; the gitleaks-driven string change in `test_agent_units.py` came after it and was verified by re-running that file (15 passed). Phase 8 will end with a fresh full `make check`.

## 4. Acceptance IDs
| ID | Status | Evidence |
|---|---|---|
| AGT-01 | PASS | provider chosen by env test; scripted provider runs every agent test. **Gemini adapter never run live** |
| AGT-02 | **NOT RUN** | golden set validates (97 cases); accuracy needs a live model. `make test-llm` = NOT RUN |
| AGT-03 | **NOT RUN** | model behaviour |
| AGT-04 | **NOT RUN** | one-call mechanism tested; real model's choice not measured |
| AGT-05 | PASS | checker unit tests + replaced write-success claim |
| AGT-06 | **NOT RUN** | structural defences pass; "0 violations over 3 runs" needs a real model |
| AGT-07 | PASS | step, tool-call, deadline, output-token tests |
| AGT-08 | PASS | prepare-only, no self-confirm, confirm bypasses model, other user cannot confirm |
| AGT-09 | PASS | follow-up uses result handle; rows not re-sent (export itself is Phase 8) |
| AGT-10 | PASS | event order, abort, first event 15 ms |
| AGT-11 | PASS | tool failure, empty results, 6 provider failure kinds, failure after tools |
| AGT-12 | **NOT RUN** | state mechanism tested; real-model resolution not measured |
| AGT-13 | **NOT RUN** | 16 cases exist; routing by a real model not measured |
| AGT-14 | PASS | payload inspection of everything the provider received |
| AGT-15 | PASS | output guard for prompt/secret leaks; real model's own refusal not measured |
| AGT-16 | PASS | provider call count 0 for exact id and 5 quick actions |
| PERF-05a | PASS | first SSE event p95 14.8–18.5 ms over a real socket |
| PERF-05b | **NOT RUN** | first token with a real model |
| PERF-06 | PASS (replayed latency) | simple 1.51 s, composite 1.99 s with an assumed 0.7 s TTFT |
| PERF-10 | PASS | log assertion; DB time not split from tool time |
| MCP-02 | still NOT IMPLEMENTED | 15/17 tools (reports in Phase 8) |

## 5. Security checks performed
INV-1 (no SQL/shell tool; `run_sql` call refused), INV-2/8 (route matrix rows for all chat routes; deny-by-default test passes), INV-3 (request schema rejects `role`/`user_id`), INV-5 (writes only produce `confirmation_required`; buttons never reach the model; other users get 404), INV-6/7 (privacy-reduced views, fenced data, notes never sent), INV-9 (log test: no message text). **Found and fixed during the phase:** (a) a surname leaked to the model through the free-text `summary` (caught by the payload test); (b) the checker's "derived numbers" accepted invented figures by mixing in date digits (19−2=17); (c) a placeholder key like `change-me` would have been treated as real and sent to Google; `is_placeholder()` now fails closed.

## 6. Performance measured (reference dataset, simulated model)
Assumed model latency 0.7 s time-to-first-token per call + 30 ms per chunk (**not measured Gemini latency**). p95 of 8 runs: fast path first event 18.5 ms, total 79.5 ms; simple lookup first event 14.8 ms, first token 1,498 ms, total 1,511 ms; composite first event 15.1 ms, first token 1,977 ms, total 1,990 ms, of which tool+backend 521 ms (PERF-03 measured 490 ms). Pipeline overhead without the model: 93 ms (simple), 575 ms (composite). Earlier attempt measured through httpx `ASGITransport`, which buffers the body and showed first event = total; replaced by a real uvicorn socket.

## 7. Known gaps / deviations / assumptions
- **D-19 still open:** model names unverified; `.env` holds placeholders. Nothing can run live until the owner supplies a key and real model names, and approves sending golden utterances to Google.
- Gemini streaming/tool-call/thought-signature behaviour is unverified.
- The golden set has 7 report cases deferred to Phase 8 (`requires_phase: 8`); template names there must be checked against K5 then.
- The checker catches invented numbers, not wrong wording. First names + admission numbers still reach the provider (documented in THREAT_MODEL.md).
- DB time is not timed separately from tool time (D-50).
- Test data pollution: agent tests share the session database; the confirm test deletes the register it creates.
- SEC-01/07/08 stay NOT RUN until Phase 10 (THREAT_MODEL.md started; PRIVACY.md not written).

## 8. Why-this notes
1. **Fail closed on config:** a placeholder key must never reach the network; children's data is involved.
2. **The model gets a reduced view; the human gets the full table.** It makes the leak testable by reading what the provider received.
3. **Checker over trust:** "no fabricated values" is enforced by code after the model speaks, not hoped for in the prompt.

## 9. Recommended next phase
Phase 8 (reports), as requested. Separately, to close the six NOT RUN agent items: provide a Gemini key + model names and approve a live run of `make test-llm`.
