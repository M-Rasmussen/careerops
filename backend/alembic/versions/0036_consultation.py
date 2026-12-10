"""Résumé consultation: a ready_to_generate status and an id for every waiting change request

- resume_preparations.status may be 'ready_to_generate': the consultation has what it needs and the résumé waits for
  the applicant's Generate (needs_attention stays the consultation itself).
- Every entry of resume_preparations.requests gets an "id" (text UUID) so one waiting request can be removed.
Downgrade: ready_to_generate rows go back to needs_attention; the ids stay (an extra key earlier code ignores).

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-10
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_resume_preparations_status", "resume_preparations", type_="check")
    op.create_check_constraint(
        "ck_resume_preparations_status", "resume_preparations",
        "status IN ('queued', 'preparing', 'needs_attention', 'ready_to_generate', 'ready', 'failed')")
    op.execute("""
        UPDATE resume_preparations SET requests = (
            SELECT jsonb_agg(CASE WHEN r ? 'id' THEN r ELSE r || jsonb_build_object('id', gen_random_uuid()::text) END
                             ORDER BY n)
            FROM jsonb_array_elements(requests) WITH ORDINALITY AS e(r, n))
        WHERE jsonb_array_length(requests) > 0""")


def downgrade() -> None:
    op.execute("UPDATE resume_preparations SET status = 'needs_attention' WHERE status = 'ready_to_generate'")
    op.drop_constraint("ck_resume_preparations_status", "resume_preparations", type_="check")
    op.create_check_constraint("ck_resume_preparations_status", "resume_preparations",
                               "status IN ('queued', 'preparing', 'needs_attention', 'ready', 'failed')")
