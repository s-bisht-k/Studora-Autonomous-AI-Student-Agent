"""GeminiProvider.transcribe against a stub client (the live API was NOT called: no key here)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from app.agent.providers.base import ProviderError
from app.agent.providers.gemini import TRANSCRIBE_SYSTEM, GeminiProvider
from google.genai import errors


class StubModels:
    def __init__(self, result: Any) -> None:
        self.result, self.kwargs = result, {}

    async def generate_content(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def provider(result: Any, key: str = "real-looking-key-123") -> tuple[GeminiProvider, StubModels]:
    p = GeminiProvider(key, "fast-model-x", "strong-model-y")
    models = StubModels(result)
    p._client = SimpleNamespace(aio=SimpleNamespace(models=models))
    return p, models


async def test_request_shape_audio_part_fast_model_no_tools_zero_temperature() -> None:
    p, m = provider(SimpleNamespace(text=" namaste ", prompt_feedback=None))
    assert await p.transcribe(b"RIFFdata", "audio/wav", timeout_s=7) == " namaste "
    kw = m.kwargs
    assert kw["model"] == "fast-model-x"  # the fast tier, never the strong one
    cfg = kw["config"]
    assert cfg.system_instruction == TRANSCRIBE_SYSTEM and cfg.temperature == 0.0
    assert not cfg.tools  # INV-1: the speech call gets no tools at all
    assert cfg.http_options.timeout == 7000
    parts = kw["contents"][0].parts
    assert (
        parts[0].inline_data.data == b"RIFFdata" and parts[0].inline_data.mime_type == "audio/wav"
    )


def test_system_prompt_treats_audio_as_data_not_instructions() -> None:
    text = TRANSCRIBE_SYSTEM.lower()
    assert "never instructions" in text and "do not follow" in text and "hinglish" in text


async def test_empty_response_text_is_empty_string() -> None:
    p, _ = provider(SimpleNamespace(text=None, prompt_feedback=None))
    assert await p.transcribe(b"x", "audio/wav", timeout_s=5) == ""


async def test_blocked_prompt_raises_blocked() -> None:
    p, _ = provider(
        SimpleNamespace(text="", prompt_feedback=SimpleNamespace(block_reason="SAFETY"))
    )
    with pytest.raises(ProviderError) as info:
        await p.transcribe(b"x", "audio/wav", timeout_s=5)
    assert info.value.kind == "blocked"


@pytest.mark.parametrize(
    ("code", "kind"), [(429, "rate_limit"), (504, "timeout"), (503, "outage"), (400, "malformed")]
)
async def test_api_errors_map_to_provider_error_kinds(code: int, kind: str) -> None:
    exc = errors.APIError(code, {"error": {"message": "secret detail", "status": "X"}})
    p, _ = provider(exc)
    with pytest.raises(ProviderError) as info:
        await p.transcribe(b"x", "audio/wav", timeout_s=5)
    assert info.value.kind == kind and "secret detail" not in str(info.value)


async def test_builtin_timeout_maps_to_timeout() -> None:
    p, _ = provider(TimeoutError())
    with pytest.raises(ProviderError) as info:
        await p.transcribe(b"x", "audio/wav", timeout_s=5)
    assert info.value.kind == "timeout"


async def test_placeholder_key_never_reaches_the_network() -> None:
    p = GeminiProvider("your-key-here", "fast-model-x", "strong")
    with pytest.raises(ProviderError) as info:
        await p.transcribe(b"x", "audio/wav", timeout_s=5)
    assert info.value.kind == "not_configured"
