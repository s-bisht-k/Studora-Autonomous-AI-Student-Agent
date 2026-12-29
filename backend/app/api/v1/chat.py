"""Chat endpoints (K3 row 27): SSE turn stream, session list/messages/delete (owner only)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Self

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import Field, model_validator

from app.api.deps import SessionDep, get_settings_dep, per_user_limit, require
from app.core.config import Settings
from app.core.errors import AppError
from app.core.permissions import Actor
from app.core.permissions import Permission as P
from app.schemas.auth import StrictModel
from app.services import chat as chat_service
from app.services import voice as voice_service

router = APIRouter(prefix="/api/v1/chat", tags=["chat"])


class QuickEvent(StrictModel):
    type: str = Field(pattern=r"^(confirm|cancel|quick_action)$")
    action_id: str | None = Field(default=None, max_length=64)
    id: str | None = Field(default=None, max_length=40)


class ChatMessageIn(StrictModel):
    session_id: uuid.UUID | None = None
    message: (
        Annotated[str, Field(min_length=1, max_length=chat_service.MAX_MESSAGE_CHARS)] | None
    ) = None
    event: QuickEvent | None = None

    @model_validator(mode="after")
    def _one(self) -> Self:
        if (self.message is None) == (self.event is None):
            raise ValueError("send exactly one of message or event")
        return self


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    return header[7:] if header.lower().startswith("bearer ") else ""


@router.post("/messages", dependencies=[Depends(per_user_limit())])
async def post_message(
    body: ChatMessageIn,
    request: Request,
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.CHAT_USE)),
) -> StreamingResponse:
    rt = getattr(request.app.state, "chat_runtime", None)
    if rt is None:
        raise AppError("CHAT_UNAVAILABLE", "Chat is not available.", 503)
    factory = request.app.state.session_factory
    sid, state, history = await chat_service.prepare_turn(
        factory,
        actor,
        session_id=body.session_id,
        message=body.message,
        has_event=body.event is not None,
    )
    stream = chat_service.stream_turn(
        rt, factory, settings, actor,
        token=_bearer(request), session_id=sid, state=state, history=history,
        message=body.message, event=body.event.model_dump() if body.event else None,
        dashboard_cache=request.app.state.dashboard_cache,
        request_id=getattr(request.state, "request_id", "") or uuid.uuid4().hex,
    )  # fmt: skip
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


async def _read_capped(request: Request, limit: int) -> bytes:
    """Read the raw body; refuse on a declared size, and again while streaming (lying header)."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise AppError("AUDIO_TOO_LARGE", "The recording is too large.", 413)
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > limit:
            raise AppError("AUDIO_TOO_LARGE", "The recording is too large.", 413)
    return bytes(buf)


@router.post("/transcribe", dependencies=[Depends(per_user_limit("RATE_LIMIT_VOICE"))])
async def transcribe(
    request: Request,
    settings: Settings = Depends(get_settings_dep),
    actor: Actor = Depends(require(P.CHAT_USE)),
) -> dict[str, Any]:
    """Voice input: raw ``audio/wav`` body -> text for the user to review. Never sends or acts."""
    rt = getattr(request.app.state, "chat_runtime", None)
    if rt is None:
        raise AppError("VOICE_UNAVAILABLE", "Voice input is not available right now.", 503)
    audio = await _read_capped(request, settings.VOICE_MAX_BYTES)
    result = await voice_service.transcribe(
        rt.provider,
        audio,
        content_type=request.headers.get("content-type", ""),
        max_bytes=settings.VOICE_MAX_BYTES,
        max_seconds=settings.VOICE_MAX_SECONDS,
        timeout_s=float(settings.LLM_TIMEOUT_SECONDS),
    )
    return {
        "text": result.text,
        "duration_seconds": result.duration_seconds,
        "truncated": result.truncated,
    }


@router.get("/sessions")
async def sessions(
    session: SessionDep, actor: Actor = Depends(require(P.CHAT_USE))
) -> list[dict[str, Any]]:
    return await chat_service.list_sessions(session, actor)


@router.get("/sessions/{session_id}/messages")
async def messages(
    session_id: uuid.UUID, session: SessionDep, actor: Actor = Depends(require(P.CHAT_USE))
) -> list[dict[str, Any]]:
    return await chat_service.list_messages(session, actor, session_id)


@router.delete("/sessions/{session_id}", status_code=204)
async def delete_session(
    session_id: uuid.UUID, session: SessionDep, actor: Actor = Depends(require(P.CHAT_USE))
) -> Response:
    await chat_service.delete_session(session, actor, session_id)
    await session.commit()
    return Response(status_code=204)
