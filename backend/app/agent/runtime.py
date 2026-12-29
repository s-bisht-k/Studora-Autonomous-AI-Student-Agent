"""Builds the agent stack once per process (D-04, D-11): backend client -> MCP gateway -> orchestrator."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI

from app.agent.orchestrator import Limits, Orchestrator
from app.agent.providers.base import LLMProvider
from app.agent.providers.fake import ScriptedProvider
from app.agent.providers.gemini import GeminiProvider
from app.core.config import Settings
from app.mcp_server.backend_client import BackendClient
from app.mcp_server.gateway import McpGateway


def make_provider(settings: Settings) -> LLMProvider:
    if settings.LLM_PROVIDER == "fake":
        return ScriptedProvider([])
    return GeminiProvider(
        settings.GEMINI_API_KEY,
        settings.LLM_MODEL_FAST,
        settings.LLM_MODEL_STRONG,
        vertex_project=settings.GOOGLE_CLOUD_PROJECT,
        vertex_location=settings.GOOGLE_CLOUD_LOCATION,
        thinking_level=settings.LLM_THINKING_LEVEL,
    )


@dataclass
class ChatRuntime:
    backend: BackendClient
    gateway: McpGateway
    orchestrator: Orchestrator
    provider: LLMProvider
    _facts: dict[str, Any] = field(default_factory=dict)
    _facts_at: float = 0.0

    @classmethod
    async def start(
        cls, app: FastAPI, settings: Settings, provider: LLMProvider | None = None
    ) -> ChatRuntime:
        if settings.MCP_BACKEND_MODE == "http":
            backend = BackendClient(
                base_url=settings.MCP_BACKEND_URL, timeout_seconds=settings.MCP_TIMEOUT_SECONDS
            )
        else:
            backend = BackendClient(asgi_app=app, timeout_seconds=settings.MCP_TIMEOUT_SECONDS)
        gateway = McpGateway(backend, max_rows=settings.MCP_MAX_ROWS_TO_LLM)
        await gateway.start()
        prov = provider or make_provider(settings)
        limits = Limits(
            max_steps=settings.AGENT_MAX_STEPS,
            max_tool_calls=settings.AGENT_MAX_TOOL_CALLS,
            deadline_s=float(settings.AGENT_TURN_DEADLINE_SECONDS),
            max_output_tokens=settings.LLM_MAX_OUTPUT_TOKENS,
            temperature=settings.LLM_TEMPERATURE,
            llm_timeout_s=float(settings.LLM_TIMEOUT_SECONDS),
            preview_rows=settings.MCP_MAX_ROWS_TO_LLM,
        )
        return cls(backend, gateway, Orchestrator(prov, gateway, limits), prov)

    async def stop(self) -> None:
        await self.gateway.stop()
        await self.backend.aclose()

    def cached_facts(self, ttl: float = 60.0) -> dict[str, Any] | None:
        if self._facts and time.monotonic() - self._facts_at < ttl:
            return self._facts
        return None

    def remember_facts(self, facts: dict[str, Any]) -> None:
        self._facts, self._facts_at = facts, time.monotonic()
