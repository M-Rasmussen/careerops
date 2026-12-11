"""conversations and conversation_messages: the career assistant's conversations (Stage 2)

New tables only. One conversation per application (deleted with it); application_id NULL is reserved for general
career conversations. Messages are stored as written; nothing here changes My Profile.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "conversations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("application_id", sa.Uuid(), sa.ForeignKey("applications.id", ondelete="CASCADE"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("uq_conversations_application", "conversations", ["application_id"], unique=True,
                    postgresql_where=sa.text("application_id IS NOT NULL"))
    op.create_table(
        "conversation_messages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(), sa.ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.String(12), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("model_id", sa.String(220), nullable=True),
        sa.Column("prompt_version", sa.String(40), nullable=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("agent_runs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_conversation_messages_role"),
        sa.CheckConstraint("char_length(btrim(content)) BETWEEN 1 AND 100000", name="ck_conversation_messages_content"),
        sa.CheckConstraint("role = 'user' OR (model_id IS NOT NULL AND prompt_version IS NOT NULL)",
                           name="ck_conversation_messages_assistant"),
    )
    op.create_index("ix_conversation_messages_conversation", "conversation_messages", ["conversation_id", "created_at"])


def downgrade() -> None:
    op.drop_table("conversation_messages")
    op.drop_table("conversations")
