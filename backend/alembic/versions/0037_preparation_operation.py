"""Phase 5: one durable, bounded budget per résumé preparation operation

- resume_preparations.provider_calls: outbound model requests (attempts, failed or not) consumed by the current
  operation (writer, independent review, combined correction). Reserved and committed before each request, so a
  worker retry, lease expiry or restart never gets a fresh allowance. The CHECK makes a fifth request impossible.
- resume_preparations.operation: the operation's progress (stage, candidate draft, review and correction state and
  results), so recovery resumes after the last step and never repeats one that was dispatched.
Both reset only when the applicant starts a new operation (Prepare, Generate, Retry, a new revision).
Downgrade drops both columns, and that data is lost: each operation's consumed request count and its recorded progress
(candidate, review result, correction state). Completed and failed preparations lose nothing they need: their drafts,
verification and status stay. Downgrading while a preparation is queued or preparing is NOT safe: its count is lost,
so the earlier code would start that step with a fresh in-memory allowance, and its progress is lost, so finished
stages could run again. Downgrade only when no preparation is queued or preparing.

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("resume_preparations", sa.Column("provider_calls", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("resume_preparations", sa.Column("operation", JSONB(), nullable=False,
                                                   server_default=sa.text("'{}'::jsonb")))
    op.create_check_constraint("ck_resume_preparations_provider_calls", "resume_preparations",
                               "provider_calls BETWEEN 0 AND 4")


def downgrade() -> None:
    op.drop_constraint("ck_resume_preparations_provider_calls", "resume_preparations", type_="check")
    op.drop_column("resume_preparations", "operation")
    op.drop_column("resume_preparations", "provider_calls")
