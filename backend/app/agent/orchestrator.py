"""The single orchestrator (D-12): provider loop with hard limits, role-filtered tools, safe tool views,
verified answers, and honest failures. It yields plain event dicts; the chat service turns them into SSE.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import structlog

from app.agent import checker, render, safety
from app.agent.prompts import PromptFacts, build_system
from app.agent.providers.base import (
    ChatMsg,
    Finish,
    GenConfig,
    LLMProvider,
    ModelTurn,
    ProviderError,
    TextDelta,
    ToolCall,
    ToolCallEvent,
    ToolDecl,
    ToolResult,
    Usage,
    generate_with_retry,
)
from app.agent.router import Route
from app.agent.session_state import SessionState
from app.mcp_server.gateway import McpGateway

log = structlog.get_logger("app.agent")

Event = dict[str, Any]
ERROR_TEXT = {
    "timeout": "The AI service took too long to answer. Please try again.",
    "rate_limit": "The AI service is busy right now. Please try again in a moment.",
    "outage": "The AI service is not reachable right now. Quick actions and exact lookups still work.",
    "blocked": "The AI service declined to process that request.",
    "malformed": "The AI service returned something I could not use. Please rephrase and try again.",
    "not_configured": "The AI assistant is not configured yet. Quick actions and exact admission-number lookups still work.",
}
WRITE_TOOLS = {"prepare_mark_attendance", "prepare_record_payment"}


@dataclass
class Limits:
    max_steps: int = 6
    max_tool_calls: int = 8
    deadline_s: float = 45.0
    max_output_tokens: int = 800
    temperature: float = 0.1
    llm_timeout_s: float = 30.0
    preview_rows: int = 25


@dataclass
class TurnInput:
    text: str
    token: str
    facts: PromptFacts
    state: SessionState
    history: list[tuple[str, str]]
    correlation_id: str = field(default_factory=lambda: uuid.uuid4().hex)


@dataclass
class TurnResult:
    """Filled in while the turn runs; the chat service persists it afterwards."""

    final_text: str = ""
    outcome: str = "ok"
    tools: list[dict[str, Any]] = field(default_factory=list)
    envelopes: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)
    usage: dict[str, int] = field(default_factory=lambda: {"prompt_tokens": 0, "output_tokens": 0})
    steps: int = 0
    provider_calls: int = 0


def _ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)


_DENIED_CODES = {"FORBIDDEN", "PERMISSION_DENIED", "TOOL_NOT_AVAILABLE"}


class Orchestrator:
    def __init__(self, provider: LLMProvider, gateway: McpGateway, limits: Limits) -> None:
        self.provider = provider
        self.gateway = gateway
        self.limits = limits

    # ------------------------------------------------------------------ shared tool execution
    async def _run_tool(
        self, turn: TurnInput, call: ToolCall, allowed: set[str], result: TurnResult
    ) -> tuple[ToolCall, dict[str, Any], float]:
        t0 = time.perf_counter()
        if (
            call.name not in allowed
        ):  # hidden / unknown tool: refuse locally, never forward (backend would refuse too)
            env = {
                "ok": False,
                "error": {
                    "code": "TOOL_NOT_AVAILABLE",
                    "message": "That tool is not available to you.",
                    "retryable": False,
                },
            }
        else:
            env = await self.gateway.call_tool(
                call.name, call.args, turn.token, turn.correlation_id
            )
        ms = _ms(t0)
        result.tools.append({"name": call.name, "ms": ms, "ok": bool(env.get("ok"))})
        result.timings["tool_ms"] = round(result.timings.get("tool_ms", 0.0) + ms, 1)
        return call, env, ms

    def _after_tool(
        self, turn: TurnInput, call: ToolCall, env: dict[str, Any], result: TurnResult
    ) -> list[Event]:
        events: list[Event] = []
        result.envelopes.append((call.name, env))
        events.append(
            {
                "event": "tool_end",
                "data": {
                    "id": call.id,
                    "name": call.name,
                    "ok": bool(env.get("ok")),
                    "ms": result.tools[-1]["ms"],
                },
            }
        )
        if env.get("ok"):
            turn.state.update(call.name, call.args, env)
            table = safety.table_from(call.name, env, self.limits.preview_rows)
            if table:
                events.append({"event": "table", "data": table})
            if env.get("report_id"):
                events.append(
                    {
                        "event": "report",
                        "data": {
                            "report_id": env["report_id"],
                            "status": env.get("status"),
                            "report_type": env.get("report_type"),
                            "row_count": env.get("row_count"),
                            "expires_at": env.get("expires_at"),
                            "download_url": f"/api/v1/reports/{env['report_id']}/download",
                        },
                    }
                )
            if env.get("action_id"):
                events.append(
                    {
                        "event": "confirmation_required",
                        "data": {
                            "action_id": env["action_id"],
                            "preview": env.get("action_preview", ""),
                            "expires_at": env.get("expires_at"),
                        },
                    }
                )
        return events

    # ------------------------------------------------------------------ fast path (no LLM)
    async def fast_path(
        self, turn: TurnInput, route: Route, result: TurnResult
    ) -> AsyncIterator[Event]:
        if route.tool is None:
            raise ValueError("fast path needs a tool")
        call = ToolCall("fp1", route.tool, dict(route.args))
        yield {"event": "tool_start", "data": {"id": call.id, "name": call.name, "args": call.args}}
        _, env, _ = await self._run_tool(turn, call, {route.tool}, result)
        for ev in self._after_tool(turn, call, env, result):
            yield ev
        text = render.fallback([(call.name, env)])
        result.final_text = text
        result.outcome = "ok" if env.get("ok") else "tool_error"
        yield {"event": "token", "data": {"text": text}}

    # ------------------------------------------------------------------ LLM loop
    async def run(self, turn: TurnInput, result: TurnResult) -> AsyncIterator[Event]:
        lim = self.limits
        t_start = time.perf_counter()
        try:
            async with asyncio.timeout(lim.deadline_s):
                async for ev in self._loop(turn, result, t_start):
                    yield ev
        except TimeoutError:
            result.outcome = "deadline"
            note = "This is taking too long, so I stopped. "
            result.final_text = (
                (note + render.fallback(result.envelopes)) if result.envelopes else note.strip()
            )
            yield {"event": "error", "data": {"code": "DEADLINE", "message": result.final_text}}
        result.timings["total_ms"] = _ms(t_start)

    async def _loop(
        self, turn: TurnInput, result: TurnResult, t_start: float
    ) -> AsyncIterator[Event]:
        lim = self.limits
        listed = await self.gateway.list_tools(turn.token, turn.correlation_id)
        allowed = {t["name"] for t in listed}
        decls = [ToolDecl(t["name"], t["description"] or "", t["input_schema"]) for t in listed]
        turn.facts.tools = sorted(allowed)
        turn.facts.context = turn.state.hint()
        system = build_system(turn.facts)
        messages: list[ChatMsg] = [ChatMsg(role=r, text=t) for r, t in turn.history]  # type: ignore[arg-type]
        messages.append(ChatMsg(role="user", text=turn.text))
        views: list[dict[str, Any]] = []
        prepared = False
        tier: Any = "fast"
        total_calls = 0
        streamed = ""
        regen_used = False
        first_token_seen = False
        denied_seen = False
        done_calls: set[str] = set()  # identical successful calls are never re-run (loop guard)

        for step in range(lim.max_steps):
            result.steps = step + 1
            if step == lim.max_steps - 1 and step > 0:
                decls = []  # last step: no more lookups, the model must answer in words
            yield {"event": "status", "data": {"phase": "thinking", "step": step + 1}}
            text, calls, raw = "", [], None
            llm0 = time.perf_counter()
            try:
                result.provider_calls += 1
                cfg = GenConfig(
                    tier=tier,
                    max_output_tokens=lim.max_output_tokens,
                    temperature=lim.temperature,
                    timeout_s=lim.llm_timeout_s,
                )
                async for ev in generate_with_retry(self.provider, system, messages, decls, cfg):
                    if isinstance(ev, TextDelta):
                        text += ev.text
                        streamed += ev.text
                        if not first_token_seen:
                            first_token_seen = True
                            result.timings["first_token_ms"] = _ms(t_start)
                        yield {"event": "token", "data": {"text": ev.text}}
                    elif isinstance(ev, ToolCallEvent):
                        calls.append(ev.call)
                    elif isinstance(ev, Usage):
                        result.usage["prompt_tokens"] += ev.prompt_tokens
                        result.usage["output_tokens"] += ev.output_tokens
                    elif isinstance(ev, ModelTurn):
                        raw = ev.raw
                    elif isinstance(ev, Finish):
                        pass
            except ProviderError as exc:
                result.timings["llm_ms"] = round(result.timings.get("llm_ms", 0.0) + _ms(llm0), 1)
                if exc.kind == "malformed" and tier == "fast":
                    tier = "strong"  # one escalation to the stronger model before giving up
                    streamed = ""
                    yield {"event": "retract", "data": {}}
                    continue
                result.outcome = f"provider_{exc.kind}"
                msg = ERROR_TEXT.get(exc.kind, ERROR_TEXT["outage"])
                if result.envelopes:
                    msg += "\n\nHere is what I retrieved before that:\n" + render.fallback(
                        result.envelopes
                    )
                result.final_text = msg
                yield {
                    "event": "error",
                    "data": {"code": f"PROVIDER_{exc.kind.upper()}", "message": msg},
                }
                return
            result.timings["llm_ms"] = round(result.timings.get("llm_ms", 0.0) + _ms(llm0), 1)
            if not decls:
                calls = []  # tools were withheld: ignore any call the model still emits by name

            if not calls and not text.strip():
                # The model produced no words. Never end a turn silently.
                result.outcome = "fallback"
                if denied_seen:
                    final = (
                        "I can't do that with your current role: the school system refused "
                        "access to that information. Ask an administrator if you need it."
                    )
                elif result.envelopes:
                    final = render.fallback(result.envelopes)
                else:
                    final = "I could not complete that request. Please try rephrasing it."
                result.final_text = final
                yield {"event": "answer_replaced", "data": {"text": final, "reason": "fallback"}}
                return

            if not calls:
                final = text
                s0 = time.perf_counter()
                final, replaced = self._verify(turn, system, final, views, prepared, result)
                if replaced and not regen_used and result.outcome == "unverified":
                    regen_used = True  # one regeneration attempt, then the templated fallback below
                    messages.append(ChatMsg(role="assistant", text=text))
                    messages.append(
                        ChatMsg(
                            role="user",
                            text="Your last answer contained values that are not in the tool results. Rewrite it using only the tool results above; do not add numbers.",
                        )
                    )
                    result.provider_calls += 1
                    retry_text = ""
                    try:
                        async for ev in generate_with_retry(
                            self.provider,
                            system,
                            messages,
                            decls,
                            GenConfig(
                                tier=tier,
                                max_output_tokens=lim.max_output_tokens,
                                temperature=0.0,
                                timeout_s=lim.llm_timeout_s,
                            ),
                        ):
                            if isinstance(ev, TextDelta):
                                retry_text += ev.text
                            elif isinstance(ev, Usage):
                                result.usage["prompt_tokens"] += ev.prompt_tokens
                                result.usage["output_tokens"] += ev.output_tokens
                    except ProviderError:
                        retry_text = ""
                    result.outcome = "ok"
                    final, replaced = self._verify(
                        turn, system, retry_text, views, prepared, result
                    )
                    if replaced:
                        final = (
                            render.fallback(result.envelopes)
                            if result.envelopes
                            else "I could not verify an answer, so I am not giving one."
                        )
                        result.outcome = "fallback"
                result.timings["serialize_ms"] = round(
                    result.timings.get("serialize_ms", 0.0) + _ms(s0), 1
                )
                result.final_text = final
                if final != streamed:
                    yield {
                        "event": "answer_replaced",
                        "data": {"text": final, "reason": result.outcome},
                    }
                return

            # ---- tool step
            if streamed:
                streamed = ""
                yield {
                    "event": "retract",
                    "data": {},
                }  # narration before a tool call is not an answer
            if total_calls + len(calls) > lim.max_tool_calls:
                result.outcome = "tool_limit"
                msg = "I reached the limit for lookups in one request. " + (
                    render.fallback(result.envelopes)
                    if result.envelopes
                    else "Please narrow the request."
                )
                result.final_text = msg
                yield {"event": "error", "data": {"code": "TOOL_LIMIT", "message": msg}}
                return
            total_calls += len(calls)
            messages.append(ChatMsg(role="assistant", text=text, tool_calls=calls, raw=raw))
            keys = [c.name + json.dumps(c.args, sort_keys=True, default=str) for c in calls]
            if all(k in done_calls for k in keys):
                # The model asked for exactly what it already has. Do not run it again: tell it
                # to answer from the earlier result, and withhold tools so it must write text.
                messages.append(
                    ChatMsg(
                        role="tool",
                        tool_results=[
                            ToolResult(
                                c.id,
                                c.name,
                                "<tool_data>identical call already completed; "
                                "answer now from the earlier result</tool_data>",
                            )
                            for c in calls
                        ],
                    )
                )
                decls = []
                continue
            for c in calls:
                yield {"event": "tool_start", "data": {"id": c.id, "name": c.name, "args": c.args}}
            outcomes = await asyncio.gather(
                *(self._run_tool(turn, c, allowed, result) for c in calls)
            )
            for k, (_c, env_, _e) in zip(keys, outcomes, strict=True):
                if env_.get("ok"):
                    done_calls.add(k)
                elif (env_.get("error") or {}).get("code") in _DENIED_CODES or "permission" in str(
                    (env_.get("error") or {}).get("message", "")
                ).lower():
                    decls = []  # access was refused: stop probing other tools, explain instead
                    denied_seen = True
            tool_results: list[ToolResult] = []
            s0 = time.perf_counter()
            for call, env, _elapsed in outcomes:
                for out in self._after_tool(turn, call, env, result):
                    yield out
                if call.name in WRITE_TOOLS and env.get("ok"):
                    prepared = True
                view = safety.llm_view(call.name, env)
                views.append(view)
                tool_results.append(
                    ToolResult(call.id, call.name, safety.wrap_tool_data(call.name, view))
                )
            result.timings["serialize_ms"] = round(
                result.timings.get("serialize_ms", 0.0) + _ms(s0), 1
            )
            messages.append(ChatMsg(role="tool", tool_results=tool_results))

        result.outcome = "step_limit"
        msg = "I could not finish within the allowed number of steps. " + (
            render.fallback(result.envelopes) if result.envelopes else ""
        )
        result.final_text = msg.strip()
        yield {"event": "error", "data": {"code": "STEP_LIMIT", "message": result.final_text}}

    def _verify(
        self,
        turn: TurnInput,
        system: str,
        final: str,
        views: list[dict[str, Any]],
        prepared: bool,
        result: TurnResult,
    ) -> tuple[str, bool]:
        """Returns (text, replaced). Sets result.outcome to 'unverified' when numbers do not trace."""
        cleaned, leaked = safety.redact_secrets(final)
        if leaked or safety.echoes_system_prompt(cleaned, system):
            result.outcome = "output_blocked"
            return safety.REFUSAL, True
        facts = f"{turn.facts.today} {turn.facts.academic_year} {turn.facts.policy}"
        problems = checker.verify(
            cleaned,
            user_text=turn.text,
            tool_views=views,
            facts=facts,
            prepared_action=prepared,
            max_list_index=self.limits.preview_rows,
        )
        if problems:
            log.info(
                "answer_unverified", problems=len(problems), correlation_id=turn.correlation_id
            )
            result.outcome = "unverified"
            return cleaned, True
        return cleaned, False


def event_json(event: Event) -> str:
    return json.dumps(event["data"], ensure_ascii=False, default=str, separators=(",", ":"))
