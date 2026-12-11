"""document drafts: persistent AI-generated resume drafts (Stage 2D.2B)

New table only; nothing existing is touched. See models.DocumentDraft.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "document_drafts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("application_id", sa.Uuid(), sa.ForeignKey("applications.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("model_id", sa.String(220), nullable=False),
        sa.Column("prompt_version", sa.String(40), nullable=False),
        sa.Column("idempotency_key", sa.Uuid(), nullable=False),
        sa.Column("snapshot_version", sa.Integer(), nullable=False),
        sa.Column("job_description_sha256", sa.String(64), nullable=False),
        sa.Column("runner", sa.String(36), nullable=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("agent_runs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("evidence", postgresql.JSONB(), nullable=False),
        sa.Column("generated", postgresql.JSONB(), nullable=True),
        sa.Column("content", postgresql.JSONB(), nullable=True),
        sa.Column("report", postgresql.JSONB(), nullable=True),
        sa.Column("error_type", sa.String(40), nullable=True),
        sa.Column("error", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("kind IN ('resume')", name="ck_document_drafts_kind"),
        sa.CheckConstraint("status IN ('generating', 'ready', 'failed', 'discarded')", name="ck_document_drafts_status"),
        sa.CheckConstraint("version >= 1", name="ck_document_drafts_version"),
        sa.CheckConstraint("status <> 'generating' OR generated IS NULL", name="ck_document_drafts_generating"),
        sa.CheckConstraint("status <> 'ready' OR (generated IS NOT NULL AND content IS NOT NULL AND report IS NOT NULL)",
                           name="ck_document_drafts_ready"),
        sa.CheckConstraint("status <> 'failed' OR error_type IS NOT NULL", name="ck_document_drafts_failed"),
        sa.UniqueConstraint("idempotency_key", name="uq_document_drafts_idempotency_key"),
    )
    op.create_index("ix_document_drafts_application", "document_drafts", ["application_id"])
    op.create_index("uq_document_drafts_one_generating", "document_drafts", ["application_id"], unique=True,
                    postgresql_where=sa.text("status = 'generating'"))
    # What the application can't express: identity, evidence and the model's output never change once written; nothing
    # returns to generating, a failed draft can only be discarded, and a discarded one is final.
    op.execute("""
        CREATE FUNCTION document_drafts_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF (OLD.application_id, OLD.kind, OLD.idempotency_key, OLD.model_id, OLD.evidence, OLD.created_at)
                   IS DISTINCT FROM (NEW.application_id, NEW.kind, NEW.idempotency_key, NEW.model_id, NEW.evidence, NEW.created_at)
               OR (OLD.generated IS NOT NULL AND NEW.generated IS DISTINCT FROM OLD.generated) THEN
                RAISE EXCEPTION 'document draft identity, evidence and generated output are immutable'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF NEW.status IS DISTINCT FROM OLD.status AND (OLD.status = 'discarded' OR NEW.status = 'generating'
                                                            OR (OLD.status = 'failed' AND NEW.status <> 'discarded')) THEN
                RAISE EXCEPTION 'document draft status can''t change from % to %', OLD.status, NEW.status
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER trg_document_drafts_guard BEFORE UPDATE ON document_drafts FOR EACH ROW
            EXECUTE FUNCTION document_drafts_guard();
    """)


def downgrade() -> None:
    # Drops the drafts table (and so every draft); usage-ledger rows in agent_runs are kept.
    op.drop_table("document_drafts")
    op.execute("DROP FUNCTION document_drafts_guard()")
