"""application drafts: a 'preparing' status on the existing applications table

- applications.status may be 'preparing': the user started preparing an application. It is NOT a submission.
- applications.applied_date becomes nullable, but only for 'preparing' rows (CHECK); every submitted status still
  requires it. Existing rows already have it, so they satisfy the new constraint unchanged.
- applications.preparation_started_at: when preparation began (required for 'preparing').
- The existing unique job_id constraint keeps one application record (draft or submitted) per saved job.

Additive: no existing row is modified.

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUS_CHECK = "status IN ('preparing', 'applied', 'interviewing', 'offer', 'rejected', 'withdrawn')"
DRAFT_CHECK = (
    "(status = 'preparing' AND applied_date IS NULL AND follow_up_date IS NULL AND preparation_started_at IS NOT NULL)"
    " OR (status <> 'preparing' AND applied_date IS NOT NULL)"
)


def upgrade() -> None:
    op.add_column("applications", sa.Column("preparation_started_at", sa.DateTime(timezone=True), nullable=True))
    op.alter_column("applications", "applied_date", existing_type=sa.Date(), nullable=True)
    op.drop_constraint("ck_applications_status", "applications", type_="check")
    op.create_check_constraint("ck_applications_status", "applications", STATUS_CHECK)
    op.create_check_constraint("ck_applications_draft_dates", "applications", DRAFT_CHECK)


def downgrade() -> None:
    # Refuses (via the restored constraints) while any draft exists; delete drafts deliberately first.
    op.drop_constraint("ck_applications_draft_dates", "applications", type_="check")
    op.drop_constraint("ck_applications_status", "applications", type_="check")
    op.create_check_constraint(
        "ck_applications_status", "applications", "status IN ('applied', 'interviewing', 'offer', 'rejected', 'withdrawn')"
    )
    op.alter_column("applications", "applied_date", existing_type=sa.Date(), nullable=False)
    op.drop_column("applications", "preparation_started_at")
