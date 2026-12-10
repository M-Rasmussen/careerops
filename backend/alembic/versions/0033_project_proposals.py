"""Conversational memory: project proposals (a project the applicant described, created or updated in My Profile)

Only widens the action CHECK of profile_proposals; existing rows are unchanged.

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-10
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_profile_proposals_action", "profile_proposals", type_="check")
    op.create_check_constraint("ck_profile_proposals_action", "profile_proposals", "action IN ('add', 'correct', 'project')")


def downgrade() -> None:
    op.execute("DELETE FROM profile_proposals WHERE action = 'project'")
    op.drop_constraint("ck_profile_proposals_action", "profile_proposals", type_="check")
    op.create_check_constraint("ck_profile_proposals_action", "profile_proposals", "action IN ('add', 'correct')")
