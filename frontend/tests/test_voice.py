"""Voice input (frontend): API client, transcription helper and the review-before-send panel."""

from __future__ import annotations

import io
import math
import struct
import wave
from typing import Any

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from app import voice
from app.api import Api, ApiError, SessionExpired

WAV = b"RIFF....WAVEfmt fake-audio-bytes"


def wav_bytes(seconds: float = 1.0, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(
            b"".join(
                struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate)))
                for i in range(int(seconds * rate))
            )
        )
    return buf.getvalue()


# ------------------------------------------------------------------ Api.transcribe (mock backend)
class Backend:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.transcribe_status = 200
        self.transcribe_body: dict[str, Any] = {
            "text": "hello",
            "duration_seconds": 1.0,
            "truncated": False,
        }
        self.expire_once = False

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        p = req.url.path
        if p == "/api/v1/auth/login":
            return httpx.Response(
                200,
                json={"access_token": "tok1", "expires_in": 600},
                headers={"set-cookie": "refresh_token=RT; Path=/api/v1/auth; HttpOnly"},
            )
        if p == "/api/v1/auth/refresh":
            return httpx.Response(200, json={"access_token": "tok2", "expires_in": 600})
        if p == "/api/v1/chat/transcribe":
            if self.expire_once and req.headers["authorization"] == "Bearer tok1":
                return httpx.Response(
                    401, json={"error": {"code": "UNAUTHENTICATED", "message": "x"}}
                )
            return httpx.Response(self.transcribe_status, json=self.transcribe_body)
        return httpx.Response(404)


def signed_in(backend: Backend) -> Api:
    api = Api("http://backend", transport=httpx.MockTransport(backend))
    api.login("a@b.test", "pw")
    return api


def sent(backend: Backend) -> httpx.Request:
    return next(r for r in backend.requests if r.url.path.endswith("/chat/transcribe"))


def test_transcribe_posts_raw_wav_with_bearer_and_csrf_header() -> None:
    b = Backend()
    out = signed_in(b).transcribe(WAV)
    req = sent(b)
    assert req.method == "POST" and req.content == WAV
    assert req.headers["content-type"] == "audio/wav"
    assert req.headers["authorization"] == "Bearer tok1" and req.headers["x-csrf-protection"] == "1"
    assert out["text"] == "hello"


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (413, "AUDIO_TOO_LARGE"),
        (422, "NO_SPEECH"),
        (429, "RATE_LIMITED"),
        (503, "VOICE_UNAVAILABLE"),
    ],
)
def test_backend_errors_become_api_errors_with_the_server_message(status: int, code: str) -> None:
    b = Backend()
    b.transcribe_status = status
    b.transcribe_body = {
        "error": {"code": code, "message": "Safe server message.", "request_id": "r1"}
    }
    with pytest.raises(ApiError) as info:
        signed_in(b).transcribe(WAV)
    assert (info.value.status, info.value.code, info.value.message) == (
        status,
        code,
        "Safe server message.",
    )


def test_expired_token_refreshes_once_and_resends_the_same_audio() -> None:
    b = Backend()
    b.expire_once = True
    assert signed_in(b).transcribe(WAV)["text"] == "hello"
    posts = [r for r in b.requests if r.url.path.endswith("/chat/transcribe")]
    assert [r.headers["authorization"] for r in posts] == ["Bearer tok1", "Bearer tok2"]
    assert all(r.content == WAV and r.headers["content-type"] == "audio/wav" for r in posts)


def test_unsigned_client_cannot_transcribe() -> None:
    api = Api("http://backend", transport=httpx.MockTransport(Backend()))
    with pytest.raises(SessionExpired):
        api.transcribe(WAV)


# ------------------------------------------------------------------ transcribe_recording
class FakeApi:
    def __init__(self, result: dict[str, Any] | Exception) -> None:
        self.result, self.calls = result, 0

    def transcribe(self, wav: bytes) -> dict[str, Any]:
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def run(api: FakeApi, data: bytes = WAV) -> tuple[str | None, str | None]:
    return voice.transcribe_recording(api, data)  # type: ignore[arg-type]


def test_success_returns_stripped_text() -> None:
    assert run(FakeApi({"text": "  8A attendance lagao \n"})) == ("8A attendance lagao", None)


def test_empty_recording_is_rejected_without_calling_the_backend() -> None:
    api = FakeApi({"text": "x"})
    text, err = run(api, b"")
    assert text is None and err and api.calls == 0


def test_oversized_recording_is_rejected_client_side() -> None:
    api = FakeApi({"text": "x"})
    text, err = run(api, b"0" * (voice.MAX_BYTES + 1))
    assert (text, err) == (None, voice.TOO_BIG) and api.calls == 0
    assert run(api, b"0" * voice.MAX_BYTES)[1] is None  # exactly at the limit still goes through


def test_api_error_message_is_shown_to_the_user() -> None:
    err = ApiError(422, "NO_SPEECH", "I could not hear any speech. Please try again.")
    assert run(FakeApi(err)) == (None, err.message)


def test_session_expiry_is_not_swallowed() -> None:
    with pytest.raises(SessionExpired):
        run(FakeApi(SessionExpired()))


def test_network_failure_is_a_friendly_error() -> None:
    assert run(FakeApi(httpx.ConnectError("boom"))) == (None, voice.NETWORK_ERROR)


def test_blank_text_from_backend_is_treated_as_no_speech() -> None:
    text, err = run(FakeApi({"text": "   "}))
    assert text is None and err


def test_overlong_text_is_capped_to_the_chat_limit() -> None:
    text, _ = run(FakeApi({"text": "a" * 5000}))
    assert text is not None and len(text) == voice.MAX_CHARS


# ------------------------------------------------------------------ the in-box mic (browser part faked)
class Result:
    def __init__(self, audio: Any) -> None:
        self.audio = audio


def payload(rid: str, data: bytes = WAV) -> dict[str, str]:
    import base64

    return {"id": rid, "wav": base64.b64encode(data).decode()}


def mic_app() -> None:
    import streamlit as st

    from app import voice as v

    seen = st.session_state.setdefault("_seen", [])

    def fake_mount(**kw):  # type: ignore[no-untyped-def]
        seen.append(kw["data"])
        return type("R", (), {"audio": st.session_state.get("_audio")})()

    v._mic = fake_mount  # type: ignore[assignment]
    v.composer_mic(st.session_state["_api"])


def start_mic(api: FakeApi, audio: Any) -> AppTest:
    at = AppTest.from_function(mic_app, default_timeout=20)
    at.session_state["_api"] = api
    at.session_state["_audio"] = audio
    return at.run()


def test_decode_audio_accepts_a_good_message_and_ignores_bad_ones() -> None:
    assert voice.decode_audio(payload("a")) == ("a", WAV)
    for bad in (None, "x", {}, {"id": 1, "wav": "QQ=="}, {"id": "a", "wav": "***"},
                {"id": "a", "wav": "A" * (voice.MAX_BYTES * 2)}):  # fmt: skip
        assert voice.decode_audio(bad) is None


def test_no_recording_means_no_backend_call() -> None:
    api = FakeApi({"text": "x"})
    at = start_mic(api, None)
    assert not at.exception and api.calls == 0


def test_a_recording_is_transcribed_once_and_the_text_is_handed_to_the_browser() -> None:
    api = FakeApi({"text": "Pending fees above 10k"})
    at = start_mic(api, payload("r1"))
    assert not at.exception and api.calls == 1
    at.run()  # unrelated reruns (the same recording still in the widget) must not transcribe again
    at.run()
    assert api.calls == 1
    last = at.session_state["_seen"][-1]
    assert last["text"] == "Pending fees above 10k" and last["error"] == "" and last["nonce"] == 1


def test_a_new_recording_is_transcribed_again() -> None:
    api = FakeApi({"text": "first"})
    at = start_mic(api, payload("r1"))
    api.result = {"text": "second"}
    at.session_state["_audio"] = payload("r2")
    at.run()
    assert api.calls == 2 and at.session_state["_seen"][-1]["text"] == "second"


def test_a_failed_transcription_reports_an_error_and_no_text() -> None:
    err = ApiError(502, "VOICE_FAILED", "Transcription failed. Please try again.")
    at = start_mic(FakeApi(err), payload("r1"))
    last = at.session_state["_seen"][-1]
    assert last["text"] == "" and "Transcription failed" in last["error"] and last["nonce"] == 1


def test_hindi_text_reaches_the_browser_intact() -> None:
    at = start_mic(FakeApi({"text": "इस महीने की फीस कलेक्शन बताओ"}), payload("r1"))
    assert at.session_state["_seen"][-1]["text"] == "इस महीने की फीस कलेक्शन बताओ"


def test_the_browser_script_never_writes_html() -> None:
    """INV-7: the transcript is set as textarea.value only; the script has no HTML-injection sinks
    for it (the only innerHTML uses are its own fixed icon strings)."""
    assert "outerHTML" not in voice.JS and "insertAdjacentHTML" not in voice.JS
    assert voice.JS.count("innerHTML") == 1  # button icon/timer only, never data.text
    assert "ta.value" in voice.JS and "setText(d.text)" in voice.JS
