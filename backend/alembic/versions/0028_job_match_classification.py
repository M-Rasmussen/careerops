"""job_matches.classification: experience-fit categories of job-match-v4 (Stage 2D.9E)

Additive. Earlier assessments keep overall_match (strong / moderate / weak / insufficient_information) and are never
converted; new ones store classification instead. overall_match becomes nullable; exactly one of the two is set.
Downgrade refuses while classified assessments exist.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("job_matches", sa.Column("classification", sa.String(30), nullable=True))
    op.alter_column("job_matches", "overall_match", existing_type=sa.String(30), nullable=True)
    op.create_check_constraint(
        "ck_job_matches_classification", "job_matches",
        "classification IN ('strong_match', 'good_match', 'stretch', 'unlikely', 'insufficient_information')")
    op.create_check_constraint("ck_job_matches_result", "job_matches", "(overall_match IS NULL) <> (classification IS NULL)")


def downgrade() -> None:
    if op.get_bind().execute(sa.text("SELECT 1 FROM job_matches WHERE classification IS NOT NULL LIMIT 1")).first():
        raise RuntimeError("Classified assessments exist; refusing to downgrade (they would be lost).")
    op.drop_constraint("ck_job_matches_result", "job_matches", type_="check")
    op.drop_constraint("ck_job_matches_classification", "job_matches", type_="check")
    op.alter_column("job_matches", "overall_match", existing_type=sa.String(30), nullable=False)
    op.drop_column("job_matches", "classification")
