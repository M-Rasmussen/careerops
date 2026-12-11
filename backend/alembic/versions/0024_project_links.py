"""applicant projects: labelled GitHub repository and live demo links (Stage 2D.5A)

Two nullable columns; nothing else changes. The existing `url` keeps its value and stays an unlabelled link: its meaning
was never stated, so it is not assumed to be a repository. Application snapshots (JSONB) need no data migration: a stored
project without these keys reads as having neither link; submitted snapshots are never rewritten.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("applicant_projects", sa.Column("repository_url", sa.String(2048), nullable=True))
    op.add_column("applicant_projects", sa.Column("demo_url", sa.String(2048), nullable=True))


def downgrade() -> None:
    op.drop_column("applicant_projects", "demo_url")
    op.drop_column("applicant_projects", "repository_url")
