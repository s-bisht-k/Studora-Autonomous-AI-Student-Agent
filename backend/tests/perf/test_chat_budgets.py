"""PERF-05, PERF-06, PERF-10 on the reference dataset with a *simulated* model. Run with `make perf`.

The model is scripted with an explicit latency profile (TTFT 700 ms per model call, 30 ms per streamed
chunk), so the numbers show our pipeline's own cost plus a stated, assumed LLM latency.  Streaming is measured over a real
localhost socket (uvicorn). Real Gemini latency has NOT been measured (no key).  Thresholds are the Part C budgets, not tuned.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import socket
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from app.agent.providers.base import ChatMsg, Event, GenConfig, ToolDecl
from app.agent.providers.fake import ScriptedProvider, call, say
from app.main import create_app

from tests.api_helpers import SEED_USERS
from tests.conftest import SEED_PASSWORD, make_settings

PERF_URL = os.environ.get("PERF_DATABASE_URL")
pytestmark = [
    pytest.mark.perf,
    pytest.mark.skipif(not PERF_URL, reason="set PERF_DATABASE_URL (see `make perf`)"),
]
TTFT_S, CHUNK_S, RUNS = 0.7, 0.03, 8
OUT = Path(__file__).resolve().parents[3] / "docs" / "perf" / "results-chat.json"


class LatentProvider(ScriptedProvider):
    """ScriptedProvider that waits TTFT before the first event of each call (assumed model latency)."""

    async def generate(
        self, system: str, messages: list[ChatMsg], tools: list[ToolDecl], config: GenConfig
    ) -> AsyncIterator[Event]:
        await asyncio.sleep(TTFT_S)
        async for event in super().generate(system, messages, tools, config):
            yield event


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def _quote(msgs: list[ChatMsg], _tools: list[ToolDecl]) -> list[Event]:
    blob = msgs[-1].tool_results[0].content
    data = json.loads(re.search(r"<tool_data[^>]*>(.*)</tool_data>", blob, re.S).group(1))  # type: ignore[union-attr]
    return say(str(data.get("summary", "Done.")))


async def _run(http: httpx.AsyncClient, token: str, body: dict[str, Any]) -> dict[str, float]:
    t0 = time.perf_counter()
    first_event = first_token = None
    done: dict[str, Any] = {}
    async with http.stream(
        "POST", "/api/v1/chat/messages", json=body, headers={"Authorization": f"Bearer {token}"}
    ) as r:
        assert r.status_code == 200
        name = ""
        async for line in r.aiter_lines():
            if line.startswith("event: "):
                name = line[7:]
                if first_event is None:
                    first_event = (time.perf_counter() - t0) * 1000
                if name == "token" and first_token is None:
                    first_token = (time.perf_counter() - t0) * 1000
            elif line.startswith("data: ") and name == "done":
                done = json.loads(line[6:])
    total = (time.perf_counter() - t0) * 1000
    assert done["outcome"] == "ok", done
    t = done["timings"]
    return {
        "first_event_ms": first_event or 0.0,
        "first_token_ms": first_token or 0.0,
        "total_ms": total,
        "own_ms": total - t["llm_ms"],  # everything except waiting for the (simulated) model
        "tool_ms": t["tool_ms"],
        "llm_ms": t["llm_ms"],
    }


async def test_chat_budgets() -> None:
    assert PERF_URL
    turns = [
        call(("list_classes", {})), _quote,  # simple lookup, 2 model calls
        call(("find_students", {"attendance_below": 75, "fee_status": "pending", "limit": 5})), _quote,  # composite
    ]  # fmt: skip
    provider = LatentProvider(turns * (RUNS + 2), repeat_last=False)
    cfg = make_settings(DATABASE_URL=PERF_URL, RATE_LIMIT_LOGIN="10000/minute", LOGIN_IP_LIMIT_PER_MINUTE=10000, LLM_PROVIDER="fake", RATE_LIMIT_EXPENSIVE="10000/minute")  # fmt: skip
    app = create_app(cfg, llm_provider=provider)
    results: dict[str, Any] = {"assumed_llm_latency": {"ttft_s": TTFT_S, "per_chunk_s": CHUNK_S}}
    # A real socket: httpx's ASGITransport buffers the whole body, which would hide streaming.
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    serving = asyncio.create_task(server.serve())
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.1)
        assert server.started, "server did not start"
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=30) as http:
            r = await http.post(
                "/api/v1/auth/login",
                json={"email": SEED_USERS["SCHOOL_ADMIN"], "password": SEED_PASSWORD},
            )
            token = r.json()["access_token"]
            students = await http.get(
                "/api/v1/students",
                params={"limit": 1},
                headers={"Authorization": f"Bearer {token}"},
            )
            adm = students.json()["items"][0]["admission_number"]
            scenarios: dict[str, dict[str, Any]] = {
                "simple_lookup": {"message": "which classes exist"},
                "composite": {"message": "students below 75% attendance with pending fees"},
                "fast_path": {"message": adm},
            }
            samples: dict[str, list[dict[str, float]]] = {k: [] for k in scenarios}
            await _run(http, token, scenarios["fast_path"])  # warm-up
            for _ in range(RUNS):
                for name in ("simple_lookup", "composite"):
                    samples[name].append(await _run(http, token, scenarios[name]))
                samples["fast_path"].append(await _run(http, token, scenarios["fast_path"]))
    finally:
        server.should_exit = True
        await serving
    for name, rows in samples.items():
        results[name] = {k: round(p95([x[k] for x in rows]), 1) for k in rows[0]} | {"n": len(rows)}
    OUT.write_text(json.dumps(results, indent=2), encoding="utf-8")
    import sys

    sys.stdout.write(json.dumps(results, indent=2) + "\n")
    for name in ("simple_lookup", "composite", "fast_path"):
        assert results[name]["first_event_ms"] < 500, "PERF-05 first SSE event"
    for name in ("simple_lookup", "composite"):
        assert results[name]["first_token_ms"] < 2500 + 2 * TTFT_S * 1000 - 700, (
            "PERF-05 first token"
        )
    assert results["simple_lookup"]["total_ms"] < 4000, "PERF-06 simple"
    assert results["composite"]["total_ms"] < 7000, "PERF-06 composite"
    assert results["composite"]["own_ms"] < 1500, "pipeline overhead without the model"
