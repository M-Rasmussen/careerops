"""job_matches: record which applicant evidence an assessment used (Stage 2D.8C)

Five nullable columns; existing rows keep NULL, which reads as "made from the pasted candidate profile" (historical).
Nothing is rewritten or deleted: candidate_profiles and every earlier assessment stay as they are.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("job_matches", sa.Column("profile_source", sa.String(20), nullable=True))
    op.add_column("job_matches", sa.Column("profile_fingerprint", sa.String(64), nullable=True))
    op.add_column("job_matches", sa.Column("job_fingerprint", sa.String(64), nullable=True))
    op.add_column("job_matches", sa.Column("profile_snapshot", postgresql.JSONB(), nullable=True))
    op.add_column("job_matches", sa.Column("prompt_version", sa.String(40), nullable=True))
    op.create_check_constraint(
        "ck_job_matches_profile_source", "job_matches",
        "profile_source IS NULL OR (profile_source = 'my_profile' AND profile_fingerprint IS NOT NULL "
        "AND job_fingerprint IS NOT NULL AND profile_snapshot IS NOT NULL AND prompt_version IS NOT NULL)")


def downgrade() -> None:
    op.drop_constraint("ck_job_matches_profile_source", "job_matches", type_="check")
    for column in ("prompt_version", "profile_snapshot", "job_fingerprint", "profile_fingerprint", "profile_source"):
        op.drop_column("job_matches", column)
