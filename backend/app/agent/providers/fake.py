"""Deterministic scripted provider for tests, replay and CI evals (never talks to a network)."""

from __future__ import annotations

import asyncio
import copy
from collections.abc import AsyncIterator, Callable
from typing import Any

from app.agent.providers.base import (
    ChatMsg,
    Event,
    Finish,
    GenConfig,
    ProviderError,
    TextDelta,
    ToolCall,
    ToolCallEvent,
    ToolDecl,
    Usage,
)

Turn = (
    list[Event] | Exception | Callable[[list[ChatMsg], list[ToolDecl]], "list[Event] | Exception"]
)


def say(text: str, *, chunk: int = 24) -> list[Event]:
    """A final text answer, streamed in small chunks."""
    parts: list[Event] = [TextDelta(text[i : i + chunk]) for i in range(0, len(text), chunk)]
    return [*parts, Usage(50, max(1, len(text) // 4)), Finish("stop")]


def call(*calls: tuple[str, dict[str, Any]], prefix: str = "c") -> list[Event]:
    """A model turn that requests one or more tools (parallel when several)."""
    events: list[Event] = [
        ToolCallEvent(ToolCall(f"{prefix}{i}", name, args)) for i, (name, args) in enumerate(calls)
    ]
    return [*events, Usage(60, 10), Finish("tool_calls")]


class ScriptedProvider:
    """Plays one scripted turn per ``generate`` call and records every payload it was given."""

    name = "fake"

    def __init__(
        self,
        turns: list[Turn],
        *,
        delay: float = 0.0,
        repeat_last: bool = False,
        transcripts: list[str | Exception] | None = None,
    ) -> None:
        self.turns = list(turns)
        self.transcripts = list(transcripts or [])
        self.transcribe_calls: list[dict[str, Any]] = []  # exactly what the "speech model" received
        self.delay = delay
        self.repeat_last = repeat_last
        self.calls: list[dict[str, Any]] = []  # exactly what the "model" received

    @property
    def call_count(self) -> int:
        return len(self.calls)

    async def generate(
        self, system: str, messages: list[ChatMsg], tools: list[ToolDecl], config: GenConfig
    ) -> AsyncIterator[Event]:
        self.calls.append(
            {
                "system": system,
                "messages": copy.deepcopy(messages),
                "tools": [t.name for t in tools],
                "config": config,
            }
        )
        index = len(self.calls) - 1
        if index >= len(self.turns):
            if self.repeat_last and self.turns:
                index = len(self.turns) - 1
            else:
                raise ProviderError("outage", "script exhausted")
        turn = self.turns[index]
        if callable(turn):
            turn = turn(messages, tools)
        if isinstance(turn, Exception):
            raise turn
        for event in turn:
            if self.delay:
                await asyncio.sleep(self.delay)
            yield event

    async def transcribe(self, audio: bytes, mime: str, *, timeout_s: float) -> str:
        self.transcribe_calls.append({"audio": audio, "mime": mime, "timeout_s": timeout_s})
        if self.delay:
            await asyncio.sleep(self.delay)
        index = len(self.transcribe_calls) - 1
        if index >= len(self.transcripts):
            raise ProviderError("outage", "no scripted transcript")
        item = self.transcripts[index]
        if isinstance(item, Exception):
            raise item
        return item
