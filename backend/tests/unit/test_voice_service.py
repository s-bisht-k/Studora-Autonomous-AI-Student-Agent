"""Voice input rules that need no database: WAV validation, transcript cleanup, error mapping."""

from __future__ import annotations

import pytest
from app.agent.providers.base import ProviderError
from app.agent.providers.fake import ScriptedProvider
from app.core.errors import AppError
from app.core.logging import configure_logging
from app.services import voice
from app.services.chat import MAX_MESSAGE_CHARS

from tests.voice_helpers import make_wav


@pytest.fixture(autouse=True)
def _fresh_logging() -> None:
    """Earlier tests (capsys) can leave structlog bound to a closed stream; bind to the live one."""
    configure_logging("INFO")


LIMITS = {"max_bytes": 2_000_000, "max_seconds": 30, "timeout_s": 5.0}
WAV = "audio/wav"


async def run(provider: object, audio: bytes, ctype: str = WAV, **over: object) -> voice.Transcript:
    return await voice.transcribe(provider, audio, content_type=ctype, **{**LIMITS, **over})  # type: ignore[arg-type]


async def fails(provider: object, audio: bytes, ctype: str = WAV, **over: object) -> AppError:
    with pytest.raises(AppError) as info:
        await run(provider, audio, ctype, **over)
    return info.value


async def test_valid_recording_returns_cleaned_text_and_duration() -> None:
    p = ScriptedProvider([], transcripts=['  "8A ki aaj ki   attendance lagao"\n'])
    out = await run(p, make_wav(1.5))
    assert out.text == "8A ki aaj ki attendance lagao"
    assert out.duration_seconds == 1.5 and out.truncated is False
    assert p.transcribe_calls[0]["mime"] == "audio/wav"  # the provider gets audio + mime only


@pytest.mark.parametrize("ctype", ["audio/wav", "audio/x-wav", "AUDIO/WAV; codecs=1", "audio/wave"])
async def test_accepted_content_types(ctype: str) -> None:
    out = await run(ScriptedProvider([], transcripts=["hello"]), make_wav(), ctype)
    assert out.text == "hello"


@pytest.mark.parametrize(
    "ctype", ["", "text/plain", "audio/mpeg", "application/json", "audio/webm"]
)
async def test_other_content_types_are_415_and_never_reach_the_model(ctype: str) -> None:
    p = ScriptedProvider([], transcripts=["x"])
    err = await fails(p, make_wav(), ctype)
    assert (err.status_code, err.code) == (415, "UNSUPPORTED_AUDIO")
    assert p.transcribe_calls == []


@pytest.mark.parametrize(
    ("audio", "status", "code"),
    [
        (b"", 422, "INVALID_AUDIO"),
        (b"not a wav file at all", 422, "INVALID_AUDIO"),
        (b"RIFF\x00\x00\x00\x00WAVE", 422, "INVALID_AUDIO"),  # header only, truncated
        (make_wav(0.1), 422, "AUDIO_TOO_SHORT"),
        (make_wav(0.0), 422, "AUDIO_TOO_SHORT"),
        (make_wav(31.0, rate=8000), 422, "AUDIO_TOO_LONG"),
    ],
)
async def test_bad_audio_is_rejected_before_the_model(audio: bytes, status: int, code: str) -> None:
    p = ScriptedProvider([], transcripts=["x"])
    err = await fails(p, audio)
    assert (err.status_code, err.code) == (status, code)
    assert p.transcribe_calls == []


async def test_size_cap_checked_before_parsing() -> None:
    p = ScriptedProvider([], transcripts=["x"])
    err = await fails(p, make_wav(2.0), max_bytes=1_000)
    assert (err.status_code, err.code) == (413, "AUDIO_TOO_LARGE") and p.transcribe_calls == []


async def test_duration_boundary_exactly_at_the_limit_is_allowed() -> None:
    out = await run(
        ScriptedProvider([], transcripts=["ok"]), make_wav(5.0, rate=8000), max_seconds=5
    )
    assert out.text == "ok"


@pytest.mark.parametrize("silence", ["", "   ", "\n\t", '""'])
async def test_no_speech_is_a_clear_422(silence: str) -> None:
    err = await fails(ScriptedProvider([], transcripts=[silence]), make_wav())
    assert (err.status_code, err.code) == (422, "NO_SPEECH")


async def test_overlong_transcript_is_truncated_and_flagged() -> None:
    out = await run(ScriptedProvider([], transcripts=["a" * (MAX_MESSAGE_CHARS + 500)]), make_wav())
    assert len(out.text) == MAX_MESSAGE_CHARS and out.truncated is True


@pytest.mark.parametrize(
    ("kind", "status", "code"),
    [
        ("not_configured", 503, "VOICE_UNAVAILABLE"),
        ("rate_limit", 503, "VOICE_BUSY"),
        ("timeout", 504, "VOICE_TIMEOUT"),
        ("blocked", 422, "VOICE_REJECTED"),
        ("outage", 502, "VOICE_FAILED"),
        ("malformed", 502, "VOICE_FAILED"),
    ],
)
async def test_provider_failures_map_to_safe_errors_without_leaking_detail(
    kind: str, status: int, code: str
) -> None:
    secret = "AIzaSECRET-provider-detail"
    p = ScriptedProvider([], transcripts=[ProviderError(kind, secret)])  # type: ignore[arg-type]
    err = await fails(p, make_wav())
    assert (err.status_code, err.code) == (status, code)
    assert secret not in err.message


async def test_slow_provider_times_out() -> None:
    err = await fails(
        ScriptedProvider([], delay=1.0, transcripts=["late"]), make_wav(), timeout_s=0.05
    )
    assert (err.status_code, err.code) == (504, "VOICE_TIMEOUT")


async def test_provider_without_speech_support_is_503() -> None:
    err = await fails(object(), make_wav())
    assert (err.status_code, err.code) == (503, "VOICE_UNAVAILABLE")
    err = await fails(None, make_wav())
    assert err.status_code == 503


def test_clean_transcript_keeps_inner_quotes_and_devanagari() -> None:
    assert voice.clean_transcript('he said "stop" now') == ('he said "stop" now', False)
    assert voice.clean_transcript("  इस महीने की फीस कलेक्शन बताओ  ") == (
        "इस महीने की फीस कलेक्शन बताओ",
        False,
    )
