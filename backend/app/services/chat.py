"""Chat service: sessions, persistence (message text only) and the SSE turn stream."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent import router as agent_router
from app.agent import safety
from app.agent.orchestrator import TurnInput, TurnResult
from app.agent.prompts import PromptFacts, policy_text
from app.agent.runtime import ChatRuntime
from app.agent.session_state import SessionState, trim_history
from app.core.config import Settings
from app.core.errors import AppError
from app.core.metrics import METRICS
from app.core.permissions import Actor, NotFoundError, Permission, ensure
from app.core.timeutil import fmt_ddmmyyyy, school_today
from app.models.platform import ChatMessage, ChatSession
from app.repositories import attendance as att_repo
from app.repositories import school as school_repo
from app.services import pending_actions as pa_service

log = structlog.get_logger("app.chat")
MAX_MESSAGE_CHARS = 2000


def sse(event: str, data: dict[str, Any]) -> bytes:
    body = json.dumps(data, ensure_ascii=False, default=str, separators=(",", ":"))
    return f"event: {event}\ndata: {body}\n\n".encode()


# ------------------------------------------------------------------ sessions (owner only, D-20)
async def _owned(session: AsyncSession, actor: Actor, session_id: uuid.UUID) -> ChatSession:
    row = (
        await session.execute(
            select(ChatSession).where(
                ChatSession.id == session_id, ChatSession.user_id == actor.user_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError("Chat session not found.")
    return row


async def list_sessions(
    session: AsyncSession, actor: Actor, limit: int = 50
) -> list[dict[str, Any]]:
    ensure(actor, Permission.CHAT_USE)
    rows = (
        (
            await session.execute(
                select(ChatSession)
                .where(ChatSession.user_id == actor.user_id)
                .order_by(ChatSession.last_active_at.desc())
                .limit(max(1, min(limit, 100)))
            )
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": str(r.id),
            "title": r.title,
            "created_at": r.created_at.isoformat(),
            "last_active_at": r.last_active_at.isoformat(),
        }
        for r in rows
    ]


async def list_messages(
    session: AsyncSession, actor: Actor, session_id: uuid.UUID
) -> list[dict[str, Any]]:
    ensure(actor, Permission.CHAT_USE)
    await _owned(session, actor, session_id)
    rows = (
        (
            await session.execute(
                select(ChatMessage)
                .where(ChatMessage.session_id == session_id)
                .order_by(ChatMessage.created_at, ChatMessage.id)
            )
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": str(m.id),
            "role": m.role,
            "content": m.content,
            "created_at": m.created_at.isoformat(),
        }
        for m in rows
    ]


async def delete_session(session: AsyncSession, actor: Actor, session_id: uuid.UUID) -> None:
    ensure(actor, Permission.CHAT_USE)
    row = await _owned(session, actor, session_id)
    await session.delete(row)


async def cleanup_expired(factory: async_sessionmaker[AsyncSession], days: int) -> int:
    """Retention (CHAT_RETENTION_DAYS): delete old sessions; messages cascade."""
    cutoff = datetime.now(UTC) - timedelta(days=days)
    async with factory() as s:
        res = await s.execute(delete(ChatSession).where(ChatSession.last_active_at < cutoff))
        await s.commit()
        return int(getattr(res, "rowcount", 0) or 0)


# ---------------------------------------------------------------- turn preparation
async def prepare_turn(
    factory: async_sessionmaker[AsyncSession],
    actor: Actor,
    *,
    session_id: uuid.UUID | None,
    message: str | None,
    has_event: bool,
) -> tuple[uuid.UUID, SessionState, list[tuple[str, str]]]:
    """Check ownership, create the session if needed, store the user message (before streaming)."""
    ensure(actor, Permission.CHAT_USE)
    async with factory() as s:
        if session_id is None:
            row = ChatSession(
                user_id=actor.user_id, title=safety.clean_text(message or "Action", 60), state={}
            )
            s.add(row)
            await s.flush()
        else:
            row = await _owned(s, actor, session_id)
        history_rows = (
            (
                await s.execute(
                    select(ChatMessage)
                    .where(ChatMessage.session_id == row.id)
                    .order_by(ChatMessage.created_at.desc(), ChatMessage.id)
                    .limit(14)
                )
            )
            .scalars()
            .all()
        )
        history = [(m.role, m.content) for m in reversed(history_rows)]
        state = SessionState.from_dict(row.state)
        if message and not has_event:
            s.add(ChatMessage(session_id=row.id, role="user", content=message))
        row.last_active_at = datetime.now(UTC)
        sid = row.id
        await s.commit()
    return sid, state, trim_history(history)


async def _facts(
    rt: ChatRuntime,
    factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    role: str,
    tools: int,
) -> PromptFacts:
    cached = rt.cached_facts()
    if cached is None:
        async with factory() as s:
            school = await school_repo.get_settings(s)
            year = await school_repo.current_year(s)
            policy = await att_repo.get_policy(s)
            cached = {
                "school_name": school.school_name,
                "academic_year": year.label if year else "current",
                "policy": policy_text(policy.late_weight, policy.excused_counts_in_denominator),
            }
        rt.remember_facts(cached)
    return PromptFacts(
        school_name=cached["school_name"],
        today=fmt_ddmmyyyy(school_today(settings.SCHOOL_TZ))
        + " / "
        + school_today(settings.SCHOOL_TZ).isoformat(),
        academic_year=cached["academic_year"],
        role=role,
        policy=cached["policy"],
        tools=[],
        preview_rows=settings.MCP_MAX_ROWS_TO_LLM,
    )


# ------------------------------------------------------------------ the SSE stream
async def stream_turn(
    rt: ChatRuntime,
    factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    actor: Actor,
    *,
    token: str,
    session_id: uuid.UUID,
    state: SessionState,
    history: list[tuple[str, str]],
    message: str | None,
    event: dict[str, Any] | None,
    dashboard_cache: Any,
    request_id: str,
) -> AsyncIterator[bytes]:
    t0 = time.perf_counter()
    result = TurnResult()
    yield sse(
        "status", {"phase": "received", "session_id": str(session_id)}
    )  # first byte: no LLM, no DB wait
    first_event_ms = round((time.perf_counter() - t0) * 1000, 1)
    cancelled = False
    try:
        today = school_today(settings.SCHOOL_TZ)
        facts = await _facts(rt, factory, settings, actor.role.value, 0)
        turn = TurnInput(
            text=message or "",
            token=token,
            facts=facts,
            state=state,
            history=history,
            correlation_id=request_id,
        )
        routed = agent_router.route(message, event, today)
        if routed is not None and routed.kind in ("confirm", "cancel"):
            async for chunk in _confirm_or_cancel(
                factory, settings, actor, routed, result, dashboard_cache
            ):
                yield chunk
        elif routed is not None:
            async for ev in rt.orchestrator.fast_path(turn, routed, result):
                yield sse(ev["event"], ev["data"])
        elif message:
            async for ev in rt.orchestrator.run(turn, result):
                yield sse(ev["event"], ev["data"])
        else:
            result.outcome = "ignored"
            yield sse(
                "error", {"code": "UNKNOWN_EVENT", "message": "That action is not recognised."}
            )
        if result.final_text:
            state.pending_action_id = (
                state.pending_action_id if routed is None or routed.kind == "tool" else None
            )
    except asyncio.CancelledError:
        cancelled = True
        result.outcome = "aborted"
        raise
    except AppError as exc:
        result.outcome = "error"
        result.final_text = exc.message
        yield sse("error", {"code": exc.code, "message": exc.message})
    except Exception:
        log.error("chat_turn_failed", request_id=request_id, exc_info=True)
        result.outcome = "internal_error"
        result.final_text = "Something went wrong. Quote the request id to support."
        yield sse(
            "error",
            {"code": "INTERNAL_ERROR", "message": result.final_text, "request_id": request_id},
        )
    finally:
        total = round((time.perf_counter() - t0) * 1000, 1)
        for stage in ("llm_ms", "tool_ms", "serialize_ms"):  # PERF-10: always logged
            result.timings.setdefault(stage, 0.0)
        result.timings["total_ms"] = total
        result.timings["first_event_ms"] = first_event_ms
        await asyncio.shield(_persist(factory, actor, session_id, state, result))
        _log_turn(rt, actor, result, request_id)
    if not cancelled:
        yield sse(
            "done",
            {
                "session_id": str(session_id),
                "outcome": result.outcome,
                "usage": result.usage,
                "timings": result.timings,
                "steps": result.steps,
                "tools": result.tools,
            },
        )


async def _confirm_or_cancel(
    factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    actor: Actor,
    routed: agent_router.Route,
    result: TurnResult,
    dashboard_cache: Any,
) -> AsyncIterator[bytes]:
    """Button events never reach the model (AGT-08, AGT-16); same service as the REST endpoint."""
    try:
        action_id = uuid.UUID(str(routed.action_id))
    except ValueError:
        raise AppError("INVALID_ACTION", "That action id is not valid.", 422) from None
    async with factory() as s:
        if routed.kind == "confirm":
            out = await pa_service.confirm(s, actor, settings, action_id)
            if dashboard_cache is not None:
                dashboard_cache.clear()
            text = (
                f"Done. {out['preview']}"
                if out["status"] == "CONFIRMED"
                else f"Action status: {out['status']}."
            )
        else:
            out = await pa_service.cancel(s, actor, action_id)
            text = "Cancelled. Nothing was changed."
    result.final_text = text
    result.outcome = "ok"
    yield sse(
        "action_result",
        {"action_id": str(action_id), "status": out["status"], "result_ref": out.get("result_ref")},
    )
    yield sse("token", {"text": text})


async def _persist(
    factory: async_sessionmaker[AsyncSession],
    actor: Actor,
    session_id: uuid.UUID,
    state: SessionState,
    result: TurnResult,
) -> None:
    """Store the assistant text and compact state. Never tool rows, never prompts."""
    try:
        async with factory() as s:
            row = (
                await s.execute(
                    select(ChatSession).where(
                        ChatSession.id == session_id, ChatSession.user_id == actor.user_id
                    )
                )
            ).scalar_one_or_none()
            if row is None:  # deleted while streaming
                return
            if result.final_text:
                s.add(
                    ChatMessage(session_id=session_id, role="assistant", content=result.final_text)
                )
            row.state = state.to_dict()
            row.last_active_at = datetime.now(UTC)
            await s.commit()
    except Exception:
        log.error("chat_persist_failed", exc_info=True)


def _log_turn(rt: ChatRuntime, actor: Actor, result: TurnResult, request_id: str) -> None:
    """PERF-10: per-stage timings. No prompts, message text or rows (LOG_LLM_PAYLOADS=false)."""
    t = result.timings
    METRICS.inc("chat_turns_total", outcome=str(result.outcome))
    for stage, key in (
        ("llm", "llm_ms"),
        ("tool", "tool_ms"),
        ("serialize", "serialize_ms"),
        ("total", "total_ms"),
    ):
        METRICS.observe("chat_stage_seconds", float(t.get(key) or 0.0) / 1000.0, stage=stage)
    METRICS.inc("llm_units_total", float(result.usage["prompt_tokens"]), kind="prompt")
    METRICS.inc("llm_units_total", float(result.usage["output_tokens"]), kind="output")
    for x in result.tools:
        METRICS.inc("tool_calls_total", tool=str(x["name"]), ok=str(bool(x["ok"])).lower())
        METRICS.observe("tool_duration_seconds", float(x["ms"]) / 1000.0, tool=str(x["name"]))
    log.info(
        "chat_turn",
        request_id=request_id,
        provider=rt.provider.name,
        role=actor.role.value,
        outcome=result.outcome,
        steps=result.steps,
        provider_calls=result.provider_calls,
        in_units=result.usage["prompt_tokens"],
        out_units=result.usage["output_tokens"],
        tools=[(x["name"], x["ms"], x["ok"]) for x in result.tools],
        llm_ms=t.get("llm_ms", 0.0),
        tool_ms=t.get("tool_ms", 0.0),
        serialize_ms=t.get("serialize_ms", 0.0),
        first_event_ms=t.get("first_event_ms"),
        ttft_ms=t.get("first_token_ms"),
        total_ms=t.get("total_ms"),
    )
