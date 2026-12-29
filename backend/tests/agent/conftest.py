"""Agent test harness: real backend + real MCP gateway + real orchestrator; only the LLM is scripted."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from app.agent.providers.fake import ScriptedProvider
from app.main import create_app

from tests.api_helpers import SEED_USERS
from tests.conftest import FAST_AUTH, SEED_PASSWORD, make_settings

Events = list[tuple[str, dict[str, Any]]]


def parse_sse(text: str) -> Events:
    out: Events = []
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        name, data = "message", "{}"
        for line in block.splitlines():
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: "):
                data = line[6:]
        out.append((name, json.loads(data)))
    return out


def names(events: Events) -> list[str]:
    return [e for e, _ in events]


def of(events: Events, name: str) -> list[dict[str, Any]]:
    return [d for e, d in events if e == name]


def answer(events: Events) -> str:
    """The text the user finally sees: streamed tokens, unless the server replaced them."""
    text = ""
    for name, data in events:
        if name == "token":
            text += data["text"]
        elif name == "retract":
            text = ""
        elif name == "answer_replaced":
            text = data["text"]
    return text


@dataclass
class AgentEnv:
    app: Any
    http: httpx.AsyncClient
    db_url: str
    provider: ScriptedProvider
    tokens: dict[str, str] = field(default_factory=dict)

    async def token(self, role: str) -> str:
        if role not in self.tokens:
            r = await self.http.post(
                "/api/v1/auth/login", json={"email": SEED_USERS[role], "password": SEED_PASSWORD}
            )
            assert r.status_code == 200, r.text
            self.tokens[role] = r.json()["access_token"]
        return self.tokens[role]

    async def chat(
        self,
        role: str,
        message: str | None = None,
        *,
        event: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> tuple[Events, httpx.Response]:
        body: dict[str, Any] = {}
        if message is not None:
            body["message"] = message
        if event is not None:
            body["event"] = event
        if session_id:
            body["session_id"] = session_id
        r = await self.http.post(
            "/api/v1/chat/messages",
            json=body,
            headers={"Authorization": f"Bearer {await self.token(role)}"},
        )
        return (parse_sse(r.text) if r.status_code == 200 else []), r

    async def api(self, role: str, method: str, path: str, **kw: Any) -> httpx.Response:
        h = {"Authorization": f"Bearer {await self.token(role)}", "X-CSRF-Protection": "1"}
        return await self.http.request(method, f"/api/v1{path}", headers=h, **kw)


EnvFactory = Callable[..., Any]


@pytest.fixture
async def make_env(mutable_db_url: str) -> AsyncIterator[EnvFactory]:
    """``await make_env(turns, **settings)`` -> AgentEnv. Several can coexist; all are closed afterwards."""
    stack: list[Any] = []

    async def build(
        turns: list[Any] | None = None,
        *,
        delay: float = 0.0,
        repeat_last: bool = False,
        transcripts: list[str | Exception] | None = None,
        **overrides: Any,
    ) -> AgentEnv:
        provider = ScriptedProvider(
            turns or [], delay=delay, repeat_last=repeat_last, transcripts=transcripts
        )
        cfg = make_settings(
            DATABASE_URL=mutable_db_url, LLM_PROVIDER="fake", **{**FAST_AUTH, **overrides}
        )
        app = create_app(cfg, llm_provider=provider)
        cm = app.router.lifespan_context(app)
        await cm.__aenter__()
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        stack.append((cm, http))
        return AgentEnv(app, http, mutable_db_url, provider)

    yield build
    for cm, http in reversed(stack):
        await http.aclose()
        await cm.__aexit__(None, None, None)
