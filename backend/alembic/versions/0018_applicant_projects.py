"""applicant projects: a structured Projects collection in My Profile

New table only; no existing table or row is touched. Application snapshots (application_applicant_info.snapshot, JSONB)
need no data migration: a stored schema_version 1 snapshot reads as having no projects and is written as version 2 on
its next save; projects reach an application only through the selective refresh.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "applicant_projects"
MONTH_CHECK = "({p}_month IS NULL OR ({p}_month BETWEEN 1 AND 12 AND {p}_year IS NOT NULL))"
YEAR_CHECK = "({p}_year IS NULL OR {p}_year BETWEEN 1900 AND 2100)"
RANGE_CHECK = (
    "end_year IS NULL OR start_year IS NULL OR "
    "end_year * 100 + COALESCE(end_month, 12) >= start_year * 100 + COALESCE(start_month, 1)"
)


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("profile_id", sa.Integer(), sa.ForeignKey("applicant_profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("role", sa.String(200), nullable=True),
        sa.Column("url", sa.String(2048), nullable=True),
        sa.Column("start_year", sa.Integer(), nullable=True),
        sa.Column("start_month", sa.Integer(), nullable=True),
        sa.Column("end_year", sa.Integer(), nullable=True),
        sa.Column("end_month", sa.Integer(), nullable=True),
        sa.Column("is_ongoing", sa.Boolean(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("technologies", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(MONTH_CHECK.format(p="start") + " AND " + MONTH_CHECK.format(p="end"), name=f"ck_{TABLE}_months"),
        sa.CheckConstraint(YEAR_CHECK.format(p="start") + " AND " + YEAR_CHECK.format(p="end"), name=f"ck_{TABLE}_years"),
        sa.CheckConstraint(RANGE_CHECK, name=f"ck_{TABLE}_date_order"),
        sa.CheckConstraint("NOT is_ongoing OR end_year IS NULL", name="ck_applicant_projects_ongoing_open"),
    )
    op.create_index("ix_applicant_projects_profile", TABLE, ["profile_id"])


def downgrade() -> None:
    # Drops the projects table and its rows only; application snapshots keep any projects they copied.
    op.drop_table(TABLE)
