"""LLM provider abstraction (D-11): one streaming interface, swappable by env."""

from __future__ import annotations

import asyncio
import random
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable


@dataclass(frozen=True)
class ToolDecl:
    name: str
    description: str
    schema: dict[str, Any]


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class ToolResult:
    call_id: str
    name: str
    content: str  # already sanitized, wrapped data (see safety.py)


@dataclass
class ChatMsg:
    role: Literal["user", "assistant", "tool"]
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_results: list[ToolResult] = field(default_factory=list)
    raw: Any = None  # provider-specific echo of the model turn (e.g. thought signatures)


@dataclass
class GenConfig:
    tier: Literal["fast", "strong"] = "fast"
    max_output_tokens: int = 800
    temperature: float = 0.1
    timeout_s: float = 30.0


# ---- stream events -----------------------------------------------------------
@dataclass
class TextDelta:
    text: str


@dataclass
class ToolCallEvent:
    call: ToolCall


@dataclass
class Usage:
    prompt_tokens: int = 0
    output_tokens: int = 0


@dataclass
class ModelTurn:
    """Provider-specific raw model turn, to be sent back unchanged on the next step."""

    raw: Any


@dataclass
class Finish:
    reason: str = "stop"


Event = TextDelta | ToolCallEvent | Usage | ModelTurn | Finish

ErrorKind = Literal["timeout", "rate_limit", "blocked", "outage", "malformed", "not_configured"]


class ProviderError(Exception):
    def __init__(self, kind: ErrorKind, message: str = "") -> None:
        super().__init__(message or kind)
        self.kind: ErrorKind = kind

    @property
    def retryable(self) -> bool:
        return self.kind in ("timeout", "rate_limit", "outage")


class LLMProvider(Protocol):
    name: str

    def generate(
        self,
        system: str,
        messages: list[ChatMsg],
        tools: list[ToolDecl],
        config: GenConfig,
    ) -> AsyncIterator[Event]: ...


@runtime_checkable
class Transcriber(Protocol):
    """Speech to text (voice input). Audio is handled in memory only and never stored."""

    async def transcribe(self, audio: bytes, mime: str, *, timeout_s: float) -> str: ...


_PLACEHOLDER_PREFIXES = ("your", "replace", "set-from", "change", "example", "todo", "xxx")


def is_placeholder(value: str) -> bool:
    """True for empty or obviously-not-real config values (so a placeholder never reaches the network)."""
    text = value.strip().lower()
    return not text or text.startswith(_PLACEHOLDER_PREFIXES)


async def generate_with_retry(
    provider: LLMProvider,
    system: str,
    messages: list[ChatMsg],
    tools: list[ToolDecl],
    config: GenConfig,
    *,
    max_retries: int = 2,
    base_delay: float = 0.4,
) -> AsyncIterator[Event]:
    """Retry retryable failures with jittered backoff, but only before any event was delivered."""
    attempt = 0
    while True:
        delivered = False
        try:
            async for event in provider.generate(system, messages, tools, config):
                delivered = True
                yield event
            return
        except ProviderError as exc:
            if delivered or not exc.retryable or attempt >= max_retries:
                raise
            attempt += 1
            await asyncio.sleep(base_delay * (2 ** (attempt - 1)) * (0.5 + random.random()))  # noqa: S311  # nosec B311 - jitter, not security
