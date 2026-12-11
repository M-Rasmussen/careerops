"""Résumé revision reliability and standing preferences

- resume_preparations.requests: the applicant's change requests waiting for a revision, in order (JSONB list of
  {verbatim, instruction, checklist, message_id, at}). A request leaves the list only when a revision that included it
  succeeds, so requests arriving while a revision runs, failures and restarts never lose one. Existing queued or
  failed revisions keep their instruction as one request.
- document_drafts.verification: what was checked after generation (requested changes applied / not applied /
  unverified; later the rendered page count). Additive: earlier drafts have none.
- applicant_profiles.resume_preferences: the applicant's standing résumé-writing preferences, used for every
  application (≤ 4,000 characters).

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("resume_preparations", sa.Column("requests", postgresql.JSONB(), nullable=False,
                                                   server_default=sa.text("'[]'::jsonb")))
    op.create_check_constraint("ck_resume_preparations_requests", "resume_preparations", "jsonb_typeof(requests) = 'array'")
    op.execute("""
        UPDATE resume_preparations
           SET requests = jsonb_build_array(jsonb_build_object(
                 'verbatim', instruction, 'instruction', instruction, 'checklist', '[]'::jsonb,
                 'message_id', NULL, 'at', to_char(updated_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')))
         WHERE task = 'revise' AND status IN ('queued', 'preparing', 'failed') AND instruction IS NOT NULL
    """)
    op.add_column("document_drafts", sa.Column("verification", postgresql.JSONB(), nullable=True))
    op.add_column("applicant_profiles", sa.Column("resume_preferences", sa.Text(), nullable=True))
    op.create_check_constraint("ck_applicant_profiles_resume_preferences", "applicant_profiles",
                               "char_length(resume_preferences) <= 4000")


def downgrade() -> None:
    op.drop_constraint("ck_applicant_profiles_resume_preferences", "applicant_profiles", type_="check")
    op.drop_column("applicant_profiles", "resume_preferences")
    op.drop_column("document_drafts", "verification")
    op.drop_constraint("ck_resume_preparations_requests", "resume_preparations", type_="check")
    op.drop_column("resume_preparations", "requests")
