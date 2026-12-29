# VOICE INPUT GATE REPORT (post-Phase 10 change, ADR D-67)

Scope: speech-to-text only (record -> transcribe -> human reviews -> Send). Read-aloud is not built.

## 1. Implemented
- `POST /api/v1/chat/transcribe`: raw `audio/wav` body -> `{text, duration_seconds, truncated}`. Permission `CHAT_USE` (all four staff roles), per-user rate limit `RATE_LIMIT_VOICE` (20/min), size cap enforced while streaming, WAV parsed and duration checked before any model call, 30 s / 2 MB defaults.
- `Transcriber` protocol; `GeminiProvider.transcribe` (fast model, temperature 0, no tools, "audio is data" prompt) and `ScriptedProvider.transcribe` for tests. Provider errors map to safe `VOICE_*` envelopes.
- Frontend: API client `transcribe()`, and an in-chat-box microphone that puts the transcript into the chat box for the user to edit; only Send creates a chat message.
- Deployment fix: nginx previously sent `Permissions-Policy: microphone=()` (mic blocked in every browser) and had no `media-src`. Now `microphone=(self)` and `media-src 'self' blob:`; `scripts/check_headers.py` checks both.
- Docs: ADR D-67, PRIVACY section 3, REFERENCE (K3 row 27, env vars), PERMISSIONS, RUNBOOK, `.env.example`, matrix rows VOICE-01..11.

## 2. Files
Backend: `app/services/voice.py` (new), `app/api/v1/chat.py`, `app/agent/providers/{base,fake,gemini}.py`, `app/core/config.py`; tests `tests/agent/test_voice_api.py`, `tests/unit/test_voice_service.py`, `tests/unit/test_gemini_transcribe.py`, `tests/voice_helpers.py`, `tests/agent/conftest.py`, `tests/authz_matrix/test_route_matrix.py`, `tests/integration/test_api_contract.py`.
Frontend: `app/api.py`, `app/voice.py`, `app/views.py`, `deploy/default.conf.template`, `scripts/check_headers.py`, `tests/test_voice.py`, `tests/test_browser.py`.
Docs: as in section 1.

**Provenance caveat.** While I was testing, another editor (not me) changed the frontend voice UI from my first version (a mic panel using `st.audio_input`) to an in-chat-box mic implemented as a custom browser component, tuned the Gemini transcription prompt for school vocabulary, added a WAV fixture and an opt-in real-speech test, and edited `theme.py`, `safety.py`, `views.py`, `tests/conftest.py`. I did not write or review that code. Section 4 reports what the suites show for the tree as it stands. I did run `ruff format` on the backend, which re-wrapped `gemini.py` (formatting only).

## 3. Commands and results (real output, trimmed)
| Command | Result |
|---|---|
| backend `pytest -v` (full, 867 tests, run before the fixes below) | `15 failed, 840 passed, 12 skipped in 2526s` |
| failures: 14 x `tests/unit/test_voice_service.py` | cause: earlier `capsys` tests leave structlog bound to a closed stream; my service logs a line. Fixed with an autouse `configure_logging` fixture in the test file (test bug, not product bug) |
| failure: `test_openapi_matches_k3_for_phases_1_to_4` | new route missing from the test's expected-route list. Added (the route is documented in K3) |
| backend `pytest tests/unit tests/integration/test_api_contract.py` after fixes | `331 passed in 74s` |
| backend `pytest tests/agent/test_voice_api.py tests/authz_matrix tests/unit tests/integration/test_api_contract.py` | `416 passed in 269s` |
| backend voice/gemini subset after the other editor's prompt change | `86 passed in 105s` |
| frontend `pytest` (whole suite, real backend, Chromium, real nginx) | `91 passed, 1 skipped` (skip = opt-in real-STT test) |
| backend `ruff check`, `ruff format --check`, `mypy` (102 files), `lint-imports` | clean; clean; clean; `3 kept, 0 broken` |
| frontend `ruff check`, `mypy` | clean, clean |
| frontend `ruff format --check` | **FAIL**: `tests/conftest.py` and `tests/test_browser.py:327` need reformatting (both in the other editor's changes; I left them alone) |

The full 867-test backend run was **not repeated in full** after the two fixes; the fixed tests and the directories they live in were re-run green (above). The 12 skips are pre-existing: 10 perf tests need the opt-in reference dataset (`make perf-db`), 2 storage-mode tests are POSIX-only.

## 4. Acceptance IDs
See `docs/ACCEPTANCE_MATRIX.md` "Voice input": VOICE-01..10 PASS with evidence; **VOICE-11 NOT RUN** (live Gemini accuracy).

## 5. Security checks (how verified)
- INV-1/3: no tools and no identity reach the speech call (`test_speech_model_receives_audio_and_mime_only_never_identity`, request-shape test).
- INV-2/8: permission row + 401/route-matrix tests.
- INV-5/7: transcript is returned as text; no session, pending action or write is created; chat model call count 0.
- INV-9: logs and audit contain no audio or transcript or provider detail.
- Mutation checks (break the safeguard, expect a failing test, restore): transcript in log, rate limit removed, permission/auth removed, duration cap removed: all caught. Header mutation (`microphone=()`): caught by two proxy tests.

## 6. Performance
No PERF budget exists for voice. Backend work per request is validation plus one model call; logged `elapsed_ms` was 0 with the scripted provider, so real latency is dominated by Gemini and is **NOT MEASURED** (no key).

## 7. Known gaps
- Live Gemini transcription (English/Hindi/Hinglish accuracy, latency) NOT RUN.
- The browser test proves the mic-to-backend path up to the speech model; the success text path in a real browser needs `E2E_REAL_STT=1` plus credentials.
- Follow-up (2026-12-21): the in-box mic now loads through nginx in the browser. The proxy CSP was blocking its dynamically imported `blob:` module; `script-src` now permits `blob:` and `check_headers.py` enforces it. A browser smoke test confirmed the Chat page and mic control render. Vertex AI initially failed because host Application Default Credentials were not mounted into the API container. `docker-compose.vertex.yml` now mounts the host gcloud config read-only; a real browser chat request returned the school summary successfully.
- Frontend format check fails on two files (above).
- Audio goes to Google: operators must verify provider terms (PRIVACY section 3).

## 8. Why-this
1. Transcribe-then-review keeps INV-5/7: a mis-heard word is seen by a human before it can reach the assistant.
2. Raw-body endpoint: no multipart dependency, and the size cap can be enforced while streaming.
3. The proxy header was a silent deployment blocker; fixed with a test that fails on the old value.

## 9. Recommended next
Run `E2E_REAL_STT=1` with real credentials to close VOICE-11, ask the other editor to confirm the frontend changes and fix the two format failures, then do a clean-room full run.
