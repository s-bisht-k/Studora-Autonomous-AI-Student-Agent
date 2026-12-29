"""Two-step writes (D-06, INV-5): the model prepares, only a human confirm executes."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.core.money import format_inr, parse_money
from app.core.permissions import Actor, NotFoundError, Permission, ensure
from app.core.timeutil import fmt_ddmmyyyy
from app.models.platform import PendingAction
from app.models.school import Student
from app.repositories import school as school_repo
from app.schemas.api import MarkAttendance, PaymentCreate
from app.services import attendance as att_service
from app.services import audit
from app.services import fees as fee_service
from app.services.common import require_year

TTL = timedelta(minutes=10)
MODELS: dict[str, type[Any]] = {"MARK_ATTENDANCE": MarkAttendance, "RECORD_PAYMENT": PaymentCreate}
NEEDS = {
    "MARK_ATTENDANCE": Permission.ATTENDANCE_WRITE,
    "RECORD_PAYMENT": Permission.PAYMENT_RECORD,
}


def payload_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _out(a: PendingAction) -> dict[str, Any]:
    return {
        "id": str(a.id),
        "type": a.type,
        "status": a.status,
        "preview": a.preview,
        "expires_at": a.expires_at.isoformat(),
        "result_ref": a.result_ref,
    }


def _parse(type_: str, payload: dict[str, Any]) -> Any:
    try:
        return MODELS[type_].model_validate(payload)
    except ValidationError as exc:
        details = [
            {"field": ".".join(str(p) for p in e["loc"]), "issue": e["msg"]} for e in exc.errors()
        ]
        raise AppError(
            "INVALID_PAYLOAD", "The action details are not valid.", 422, details
        ) from None


async def _preview(
    session: AsyncSession, actor: Actor, settings: Settings, type_: str, body: Any, key: str
) -> str:
    if type_ == "MARK_ATTENDANCE":
        summary = await att_service.mark_attendance(session, actor, settings, body, dry_run=True)
        year = await require_year(session)
        cls = await school_repo.get_class_row(session, year.id, body.class_id)
        if cls is None:
            raise AppError("UNKNOWN_CLASS", "The class does not exist.", 422)
        names = []
        for ex in body.exceptions[:10]:
            st = await session.get(Student, ex.student_id)
            names.append(f"{st.full_name if st else '?'} ({ex.status.lower()})")
        c = summary["counts"]
        text = (
            f"Mark attendance for {cls.grade}{cls.section} "
            f"on {fmt_ddmmyyyy(body.attendance_date)}: "
            f"{c['PRESENT']} present, {c['ABSENT']} absent, {c['LATE']} late, "
            f"{c['EXCUSED']} excused "
            f"(of {summary['roster_size']})."
        )
        if names:
            text += " Exceptions: " + ", ".join(names) + "."
        if not summary["created"]:
            text += f" This replaces an existing register ({summary['changed']} change(s))."
        return text
    info, _ = await fee_service.record_payment(session, actor, settings, body, key, dry_run=True)
    after = parse_money(info["outstanding_before"]) - parse_money(info["amount"])
    return (
        f"Record payment of {format_inr(parse_money(info['amount']))} by {body.method} for invoice "
        f"{info['invoice_number']}. Outstanding before "
        f"{format_inr(parse_money(info['outstanding_before']))}, "
        f"after {format_inr(after)}."
    )


async def create(
    session: AsyncSession,
    actor: Actor,
    settings: Settings,
    *,
    type_: str,
    payload: dict[str, Any],
    chat_session_id: uuid.UUID | None,
) -> dict[str, Any]:
    ensure(actor, NEEDS[type_])
    body = _parse(type_, payload)
    action_id = uuid.uuid4()
    preview = await _preview(session, actor, settings, type_, body, f"pa-{action_id}")
    clean = body.model_dump(mode="json")
    action = PendingAction(
        id=action_id,
        user_id=actor.user_id,
        session_id=chat_session_id,
        type=type_,
        payload=clean,
        payload_hash=payload_hash(clean),
        preview=preview,
        status="PENDING",
        expires_at=datetime.now(UTC) + TTL,
    )
    session.add(action)
    await session.flush()
    await audit.log(
        session,
        action="PENDING_ACTION_CREATED",
        actor=actor,
        resource_type="pending_action",
        resource_id=action.id,
        metadata={"action_type": type_},
    )
    return _out(action)


async def _owned(session: AsyncSession, actor: Actor, action_id: uuid.UUID) -> PendingAction:
    action = (
        await session.execute(
            select(PendingAction)
            .where(PendingAction.id == action_id, PendingAction.user_id == actor.user_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if action is None:  # not yours == not there (RBAC-09)
        raise NotFoundError("Pending action not found.")
    return action


async def get(session: AsyncSession, actor: Actor, action_id: uuid.UUID) -> dict[str, Any]:
    action = await _owned(session, actor, action_id)
    return _out(action)


async def confirm(
    session: AsyncSession, actor: Actor, settings: Settings, action_id: uuid.UUID
) -> dict[str, Any]:
    """Execute exactly once. Commits itself because a FAILED/EXPIRED outcome must persist."""
    action = await _owned(session, actor, action_id)
    if action.status == "EXPIRED":
        raise AppError("ACTION_EXPIRED", "This action has expired. Please ask again.", 410)
    if action.status != "PENDING":
        raise AppError(
            "ACTION_NOT_PENDING", f"This action is already {action.status.lower()}.", 409
        )
    if action.expires_at <= datetime.now(UTC):
        action.status = "EXPIRED"
        await session.commit()
        raise AppError("ACTION_EXPIRED", "This action has expired. Please ask again.", 410)
    if payload_hash(action.payload) != action.payload_hash:
        action.status = "FAILED"
        await audit.log(
            session,
            action="PENDING_ACTION_TAMPERED",
            actor=actor,
            resource_type="pending_action",
            resource_id=action.id,
        )
        await session.commit()
        raise AppError("PAYLOAD_TAMPERED", "The action no longer matches what was approved.", 409)
    body = _parse(action.type, action.payload)
    try:
        async with session.begin_nested():  # a failed execution leaves no partial writes
            if action.type == "MARK_ATTENDANCE":
                result = await att_service.mark_attendance(session, actor, settings, body)
                ref = result.get("session_id")
            else:
                payment, _ = await fee_service.record_payment(
                    session, actor, settings, body, f"pa-{action.id}"
                )
                ref = payment["id"]
    except AppError as exc:
        action.status = "FAILED"
        await audit.log(
            session,
            action="PENDING_ACTION_FAILED",
            actor=actor,
            resource_type="pending_action",
            resource_id=action.id,
            metadata={"reason": exc.code},
        )
        await session.commit()
        raise
    action.status = "CONFIRMED"
    action.confirmed_at = datetime.now(UTC)
    action.result_ref = ref
    await audit.log(
        session,
        action="PENDING_ACTION_CONFIRMED",
        actor=actor,
        resource_type="pending_action",
        resource_id=action.id,
        metadata={"action_type": action.type},
    )
    await session.commit()
    return _out(action)


async def cancel(session: AsyncSession, actor: Actor, action_id: uuid.UUID) -> dict[str, Any]:
    action = await _owned(session, actor, action_id)
    if action.status != "PENDING":
        raise AppError(
            "ACTION_NOT_PENDING", f"This action is already {action.status.lower()}.", 409
        )
    action.status = "CANCELLED"
    await audit.log(
        session,
        action="PENDING_ACTION_CANCELLED",
        actor=actor,
        resource_type="pending_action",
        resource_id=action.id,
    )
    await session.commit()
    return _out(action)


async def expire_stale(session: AsyncSession) -> int:
    """Mark overdue PENDING actions EXPIRED (called by the worker / on read)."""
    rows = (
        (
            await session.execute(
                select(PendingAction).where(
                    PendingAction.status == "PENDING", PendingAction.expires_at <= datetime.now(UTC)
                )
            )
        )
        .scalars()
        .all()
    )
    for r in rows:
        r.status = "EXPIRED"
    await session.commit()
    return len(rows)
