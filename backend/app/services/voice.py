"""Voice input: validate one short WAV recording, turn it into text (never into an action).

Rules (INV-3/6/7/9):
* The caller's identity comes from the token only; nothing about the user reaches the speech model.
* The transcript is untrusted user text: it is returned to the *human* to review and send, and then
  travels the normal chat path (the model still can only prepare writes; a human click confirms).
* Audio lives in memory for the length of the request. It is never written to disk, logged or
  audited; logs carry sizes and timings only, never the audio or the transcript.
"""

from __future__ import annotations

import asyncio
import io
import re
import time
import wave
from dataclasses import dataclass

import structlog

from app.agent.providers.base import ProviderError, Transcriber
from app.core.errors import AppError
from app.services.chat import MAX_MESSAGE_CHARS

_log = structlog.get_logger("app.voice")

ACCEPTED_TYPES = frozenset({"audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave"})
MIN_SECONDS = 0.3  # shorter than this is a mis-click, not a sentence
WAV_MIME = "audio/wav"
_BAD_WAV = ("INVALID_AUDIO", "The recording is not a valid WAV audio file.", 422)
_SPACES = re.compile(r"\s+")


@dataclass(frozen=True)
class Transcript:
    text: str
    duration_seconds: float
    truncated: bool


def normalize_content_type(raw: str) -> str:
    return raw.split(";", 1)[0].strip().lower()


def wav_duration(audio: bytes) -> float:
    """Length in seconds of a PCM WAV file; raises AppError 422 if it is not a readable WAV."""
    try:
        with wave.open(io.BytesIO(audio), "rb") as w:
            rate, frames = w.getframerate(), w.getnframes()
    except (wave.Error, EOFError):
        raise AppError(
            "INVALID_AUDIO", "The recording is not a valid WAV audio file.", 422
        ) from None
    if rate <= 0:
        raise AppError("INVALID_AUDIO", "The recording is not a valid WAV audio file.", 422)
    return frames / rate


def clean_transcript(raw: str) -> tuple[str, bool]:
    """One line of plain text, no wrapping quotes, capped to the chat message limit."""
    text = _SPACES.sub(" ", raw).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'`":
        text = text[1:-1].strip()
    if len(text) > MAX_MESSAGE_CHARS:
        return text[:MAX_MESSAGE_CHARS].rstrip(), True
    return text, False


_FAILED = ("VOICE_FAILED", "Transcription failed. Please try again or type your request.", 502)
_PROVIDER_ERRORS: dict[str, tuple[str, str, int]] = {
    "not_configured": ("VOICE_UNAVAILABLE", "Voice input is not available right now.", 503),
    "rate_limit": ("VOICE_BUSY", "The speech service is busy. Please try again shortly.", 503),
    "timeout": ("VOICE_TIMEOUT", "Transcription took too long. Please try again.", 504),
    "blocked": ("VOICE_REJECTED", "That recording could not be transcribed.", 422),
    "outage": ("VOICE_FAILED", "Transcription failed. Please try again or type your request.", 502),
    "malformed": (
        "VOICE_FAILED",
        "Transcription failed. Please try again or type your request.",
        502,
    ),
}


async def transcribe(
    provider: object | None,
    audio: bytes,
    *,
    content_type: str,
    max_bytes: int,
    max_seconds: int,
    timeout_s: float,
) -> Transcript:
    """Validate, then transcribe. Every failure is a client-safe AppError (no provider text)."""
    if normalize_content_type(content_type) not in ACCEPTED_TYPES:
        raise AppError("UNSUPPORTED_AUDIO", "Send the recording as audio/wav.", 415)
    if not audio:
        raise AppError("INVALID_AUDIO", "The recording is empty.", 422)
    if len(audio) > max_bytes:
        raise AppError("AUDIO_TOO_LARGE", "The recording is too large.", 413)
    seconds = wav_duration(audio)
    if seconds < MIN_SECONDS:
        raise AppError("AUDIO_TOO_SHORT", "The recording is too short. Please try again.", 422)
    if seconds > max_seconds:
        raise AppError(
            "AUDIO_TOO_LONG", f"The recording is longer than {max_seconds} seconds.", 422
        )
    if not isinstance(provider, Transcriber):
        raise AppError("VOICE_UNAVAILABLE", "Voice input is not available right now.", 503)
    started = time.perf_counter()
    try:
        async with asyncio.timeout(timeout_s):
            raw = await provider.transcribe(audio, WAV_MIME, timeout_s=timeout_s)
    except ProviderError as exc:
        code, message, status = _PROVIDER_ERRORS.get(exc.kind, _PROVIDER_ERRORS["outage"])
        _log.warning("voice_failed", kind=exc.kind, bytes=len(audio))
        raise AppError(code, message, status) from None
    except TimeoutError:
        code, message, status = _PROVIDER_ERRORS["timeout"]
        _log.warning("voice_failed", kind="timeout", bytes=len(audio))
        raise AppError(code, message, status) from None
    text, truncated = clean_transcript(raw)
    if not text:
        raise AppError("NO_SPEECH", "I could not hear any speech. Please try again.", 422)
    _log.info(
        "voice_transcribed",
        bytes=len(audio),
        seconds=round(seconds, 2),
        chars=len(text),
        elapsed_ms=round((time.perf_counter() - started) * 1000),
    )
    return Transcript(text=text, duration_seconds=round(seconds, 2), truncated=truncated)
