"""chat_sessions.state: compact structured follow-up context (no row data, no PII)

Revision ID: 0004
Revises: 0003
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "chat_sessions",
        sa.Column(
            "state",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.create_index("ix_chat_sessions_last_active_at", "chat_sessions", ["last_active_at"])


def downgrade() -> None:
    op.drop_index("ix_chat_sessions_last_active_at", table_name="chat_sessions")
    op.drop_column("chat_sessions", "state")
