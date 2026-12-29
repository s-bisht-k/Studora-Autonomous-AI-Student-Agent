"""User administration (SUPER_ADMIN only) and the audit-log viewer."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.deps import SessionDep, get_user_service, require
from app.core.pagination import MAX_PAGE_SIZE
from app.core.permissions import Actor, Permission
from app.models.identity import User
from app.schemas.users import (
    AssignClasses,
    AuditLogOut,
    AuditPage,
    UserCreate,
    UserOut,
    UserPage,
    UserPatch,
)
from app.services import audit
from app.services.users import UserService

router = APIRouter(prefix="/api/v1", tags=["admin"])


def _out(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        role=user.role,
        is_active=user.is_active,
        mfa_enabled=user.mfa_enabled,
        last_login_at=user.last_login_at,
        created_at=user.created_at,
    )


@router.post("/users", response_model=UserOut, status_code=201)
async def create_user(
    body: UserCreate,
    session: SessionDep,
    actor: Actor = Depends(require(Permission.USER_MANAGE)),
    service: UserService = Depends(get_user_service),
) -> UserOut:
    user = await service.create(
        session,
        actor,
        email=body.email,
        password=body.password,
        role=body.role,
        full_name=body.full_name,
    )
    return _out(user)


@router.get("/users", response_model=UserPage)
async def list_users(
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
    cursor: Annotated[str | None, Query(max_length=300)] = None,
    actor: Actor = Depends(require(Permission.USER_MANAGE)),
    service: UserService = Depends(get_user_service),
) -> UserPage:
    rows, nxt = await service.list_users(session, actor, limit=limit, cursor=cursor)
    return UserPage(items=[_out(u) for u in rows], next_cursor=nxt)


@router.patch("/users/{user_id}", response_model=UserOut)
async def patch_user(
    user_id: uuid.UUID,
    body: UserPatch,
    session: SessionDep,
    actor: Actor = Depends(require(Permission.USER_MANAGE)),
    service: UserService = Depends(get_user_service),
) -> UserOut:
    user = await service.patch(
        session,
        actor,
        user_id,
        role=body.role,
        is_active=body.is_active,
        password=body.password,
        full_name=body.full_name,
    )
    return _out(user)


@router.post("/users/{user_id}/classes", response_model=list[uuid.UUID])
async def assign_classes(
    user_id: uuid.UUID,
    body: AssignClasses,
    session: SessionDep,
    actor: Actor = Depends(require(Permission.USER_MANAGE)),
    service: UserService = Depends(get_user_service),
) -> list[uuid.UUID]:
    return await service.assign_classes(session, actor, user_id, body.class_ids)


@router.get("/audit-logs", response_model=AuditPage)
async def list_audit_logs(
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
    cursor: Annotated[str | None, Query(max_length=300)] = None,
    action: Annotated[str | None, Query(max_length=60)] = None,
    actor_user_id: uuid.UUID | None = None,
    actor: Actor = Depends(require(Permission.AUDIT_READ)),
) -> AuditPage:
    rows, nxt = await audit.list_logs(
        session, limit=limit, cursor=cursor, action=action, actor_user_id=actor_user_id
    )
    # Reading the audit log is itself audited (K2: AUDIT_READ is an audited capability).
    await audit.log(
        session, action="AUDIT_LOG_READ", actor=actor, resource_type="audit_log",
        metadata={"count": len(rows)},
    )  # fmt: skip
    await session.commit()
    return AuditPage(
        items=[
            AuditLogOut(
                id=r.id, created_at=r.created_at, actor_user_id=r.actor_user_id,
                actor_role=r.actor_role, action=r.action, resource_type=r.resource_type,
                resource_id=r.resource_id, request_id=r.request_id, metadata=r.metadata_,
            )
            for r in rows
        ],
        next_cursor=nxt,
    )  # fmt: skip
