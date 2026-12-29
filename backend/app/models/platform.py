"""Audit log, pending actions, result sets, report jobs, chat."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models._common import created_at_column, one_of, pk_column


class AuditLog(Base):
    """Append-only. No FK cascade; rows are never deleted by the app."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_logs_actor_user_id_created_at", "actor_user_id", "created_at"),
        Index("ix_audit_logs_resource_type_resource_id", "resource_type", "resource_id"),
    )

    id: Mapped[uuid.UUID] = pk_column()
    created_at: Mapped[datetime] = created_at_column()
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    actor_role: Mapped[str | None] = mapped_column(String(20))
    action: Mapped[str] = mapped_column(String(60), nullable=False)
    resource_type: Mapped[str | None] = mapped_column(String(40))
    resource_id: Mapped[str | None] = mapped_column(String(64))
    request_id: Mapped[str | None] = mapped_column(String(64))
    ip_hash: Mapped[str | None] = mapped_column(String(64))
    # "metadata" is reserved by SQLAlchemy's declarative base, hence metadata_.
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )


class ChatSession(Base):
    __tablename__ = "chat_sessions"

    id: Mapped[uuid.UUID] = pk_column()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    title: Mapped[str | None] = mapped_column(String(200))
    # Compact follow-up context (last class, range, result_set_id...). Never rows, never PII.
    state: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = created_at_column()
    last_active_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )


class ChatMessage(Base):
    """Message text only. Tool result rows are never stored (Phase 7 rule)."""

    __tablename__ = "chat_messages"
    __table_args__ = (one_of("role", ("user", "assistant"), "role_valid"),)

    id: Mapped[uuid.UUID] = pk_column()
    # Users may delete their own chat: messages go with the session (not financial data).
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(10), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = created_at_column()


class PendingAction(Base):
    __tablename__ = "pending_actions"
    __table_args__ = (
        one_of("type", ("MARK_ATTENDANCE", "RECORD_PAYMENT"), "type_valid"),
        one_of(
            "status", ("PENDING", "CONFIRMED", "CANCELLED", "EXPIRED", "FAILED"), "status_valid"
        ),
        Index("ix_pending_actions_user_id_status_expires_at", "user_id", "status", "expires_at"),
    )

    id: Mapped[uuid.UUID] = pk_column()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="SET NULL")
    )
    type: Mapped[str] = mapped_column(String(20), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    preview: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="PENDING")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result_ref: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = created_at_column()


class ResultSet(Base):
    """A validated query spec, not data (D-07)."""

    __tablename__ = "result_sets"
    __table_args__ = (
        Index("ix_result_sets_owner_user_id_expires_at", "owner_user_id", "expires_at"),
        CheckConstraint("row_count_at_creation >= 0", name="row_count_nonneg"),
    )

    id: Mapped[uuid.UUID] = pk_column()
    owner_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    query_spec: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    row_count_at_creation: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = created_at_column()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ReportJob(Base):
    __tablename__ = "report_jobs"
    __table_args__ = (
        one_of(
            "status",
            ("QUEUED", "PROCESSING", "COMPLETED", "FAILED", "EXPIRED", "CANCELLED"),
            "status_valid",
        ),
        CheckConstraint("attempts >= 0", name="attempts_nonneg"),
        Index("ix_report_jobs_status_created_at", "status", "created_at"),
        Index("ix_report_jobs_owner_user_id_spec_hash", "owner_user_id", "spec_hash"),
    )

    id: Mapped[uuid.UUID] = pk_column()
    owner_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    spec: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    spec_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, server_default="QUEUED")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    row_count: Mapped[int | None] = mapped_column(Integer)
    storage_key: Mapped[str | None] = mapped_column(String(64))
    file_size: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = created_at_column()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
