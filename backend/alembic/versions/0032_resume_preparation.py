"""Résumé preparation, conversational memory and revisions

- resume_preparations: the AI's résumé work per application (status, task, current draft), a durable queue.
- profile_proposals: what the applicant said in a conversation that adds to or corrects their professional knowledge.
- document_drafts.revision_of / instruction: a draft written as a revision of another, on the applicant's request.
New tables and nullable columns only; existing rows are unchanged.

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("document_drafts", sa.Column("revision_of", sa.Uuid(),
                                               sa.ForeignKey("document_drafts.id", ondelete="SET NULL"), nullable=True))
    op.add_column("document_drafts", sa.Column("instruction", sa.Text(), nullable=True))
    op.create_table(
        "resume_preparations",
        sa.Column("application_id", sa.Uuid(), sa.ForeignKey("applications.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("task", sa.String(12), nullable=False),
        sa.Column("instruction", sa.Text(), nullable=True),
        sa.Column("model_id", sa.String(220), nullable=False),
        sa.Column("draft_id", sa.Uuid(), sa.ForeignKey("document_drafts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("questions_asked", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error", sa.String(500), nullable=True),
        sa.Column("runner", sa.String(36), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("status IN ('queued', 'preparing', 'needs_attention', 'ready', 'failed')",
                           name="ck_resume_preparations_status"),
        sa.CheckConstraint("task IN ('prepare', 'generate', 'revise')", name="ck_resume_preparations_task"),
        sa.CheckConstraint("task <> 'revise' OR instruction IS NOT NULL", name="ck_resume_preparations_instruction"),
    )
    op.create_index("ix_resume_preparations_queue", "resume_preparations", ["status", "updated_at"])
    op.create_table(
        "profile_proposals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(), sa.ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("message_id", sa.Uuid(), sa.ForeignKey("conversation_messages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("action", sa.String(10), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("auto", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("reason", sa.String(300), nullable=True),
        sa.Column("statement_id", sa.Uuid(), sa.ForeignKey("profile_statements.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("action IN ('add', 'correct')", name="ck_profile_proposals_action"),
        sa.CheckConstraint("status IN ('pending', 'accepted', 'dismissed', 'undone')", name="ck_profile_proposals_status"),
    )
    op.create_index("ix_profile_proposals_conversation", "profile_proposals", ["conversation_id"])


def downgrade() -> None:
    op.drop_table("profile_proposals")
    op.drop_table("resume_preparations")
    op.drop_column("document_drafts", "instruction")
    op.drop_column("document_drafts", "revision_of")
