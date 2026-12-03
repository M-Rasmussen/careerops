"""applicant_evidence_entries: detailed experience in the applicant's own words (Stage 2D.8A)

A new table only; nothing existing changes. Each entry belongs to one employment record (optionally under one of its
client/context headings) or one project and goes with it (CASCADE). Resume drafts already generated keep the evidence
they copied; entries reach only later generations and matching runs.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "applicant_evidence_entries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("profile_id", sa.Integer(), sa.ForeignKey("applicant_profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("experience_id", sa.Uuid(), sa.ForeignKey("applicant_experience.id", ondelete="CASCADE"), nullable=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("applicant_projects.id", ondelete="CASCADE"), nullable=True),
        sa.Column("group_heading", sa.String(200), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("technologies", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("result", sa.Text(), nullable=True),
        sa.Column("context", sa.Text(), nullable=True),
        sa.Column("requirement", sa.String(300), nullable=True),
        sa.Column("provenance", sa.String(30), server_default="user_provided", nullable=False),
        sa.Column("idempotency_key", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("idempotency_key", name="uq_applicant_evidence_idempotency_key"),
        sa.CheckConstraint("(experience_id IS NULL) <> (project_id IS NULL)", name="ck_applicant_evidence_one_record"),
        sa.CheckConstraint("group_heading IS NULL OR experience_id IS NOT NULL", name="ck_applicant_evidence_group_job"),
        sa.CheckConstraint("char_length(body) BETWEEN 1 AND 20000", name="ck_applicant_evidence_body"),
        sa.CheckConstraint("result IS NULL OR char_length(result) <= 5000", name="ck_applicant_evidence_result"),
        sa.CheckConstraint("context IS NULL OR char_length(context) <= 5000", name="ck_applicant_evidence_context"),
        sa.CheckConstraint("provenance = 'user_provided'", name="ck_applicant_evidence_provenance"),
    )
    op.create_index("ix_applicant_evidence_experience", "applicant_evidence_entries", ["experience_id"])
    op.create_index("ix_applicant_evidence_project", "applicant_evidence_entries", ["project_id"])


def downgrade() -> None:
    op.drop_table("applicant_evidence_entries")
