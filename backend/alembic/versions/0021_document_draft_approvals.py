"""document draft approvals: immutable approvals of exact resume draft revisions (Stage 2D.4B)

New table only; nothing existing is touched. See models.DocumentDraftApproval.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "document_draft_approvals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("application_id", sa.Uuid(), sa.ForeignKey("applications.id", ondelete="CASCADE"), nullable=False),
        sa.Column("draft_id", sa.Uuid(), sa.ForeignKey("document_drafts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("draft_version", sa.Integer(), nullable=False),
        sa.Column("model_id", sa.String(220), nullable=False),
        sa.Column("prompt_version", sa.String(40), nullable=False),
        sa.Column("snapshot_version", sa.Integer(), nullable=False),
        sa.Column("applicant_info_version", sa.Integer(), nullable=False),
        sa.Column("content", postgresql.JSONB(), nullable=False),
        sa.Column("evidence", postgresql.JSONB(), nullable=False),
        sa.Column("resume", postgresql.JSONB(), nullable=False),
        sa.Column("contact", postgresql.JSONB(), nullable=False),
        sa.Column("report", postgresql.JSONB(), nullable=False),
        sa.Column("warnings_acknowledged", sa.Boolean(), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("draft_version >= 1", name="ck_document_draft_approvals_version"),
        sa.UniqueConstraint("draft_id", "draft_version", name="uq_document_draft_approvals_revision"),
    )
    op.create_index("ix_document_draft_approvals_application", "document_draft_approvals", ["application_id"])
    # An approval is a record of what was approved: never changed afterwards (deleted only with its draft/application).
    op.execute("""
        CREATE FUNCTION document_draft_approvals_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'document draft approvals are immutable' USING ERRCODE = 'check_violation';
        END $$;
        CREATE TRIGGER trg_document_draft_approvals_immutable BEFORE UPDATE ON document_draft_approvals FOR EACH ROW
            EXECUTE FUNCTION document_draft_approvals_immutable();
    """)


def downgrade() -> None:
    # Drops every approval (the drafts themselves are kept).
    op.drop_table("document_draft_approvals")
    op.execute("DROP FUNCTION document_draft_approvals_immutable()")
