"""Cover letters: AI-written cover letters as document drafts of kind 'cover_letter'

- document_drafts.kind also allows 'cover_letter' (same lifecycle, idempotency, evidence and immutability triggers).
- One generating draft per application AND kind (was: per application), so a cover letter can be written while a
  résumé is, but never two cover letters (or two résumés) at once.
- cover_letters: one row per application (no row = no cover letter work yet): `draft_id` = the current cover letter
  (Restore points it at an earlier revision; SET NULL if that draft goes), `requests` = cover letter changes from the
  conversation, waiting for the applicant's Update cover letter. Deleted with its application.
Downgrade refuses while any cover letter draft exists (they'd violate the restored CHECK); it drops cover_letters and
its pending requests.

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_document_drafts_kind", "document_drafts", type_="check")
    op.create_check_constraint("ck_document_drafts_kind", "document_drafts", "kind IN ('resume', 'cover_letter')")
    op.drop_index("uq_document_drafts_one_generating", table_name="document_drafts")
    op.create_index("uq_document_drafts_one_generating", "document_drafts", ["application_id", "kind"], unique=True,
                    postgresql_where=sa.text("status = 'generating'"))
    op.create_table(
        "cover_letters",
        sa.Column("application_id", sa.Uuid(), sa.ForeignKey("applications.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("draft_id", sa.Uuid(), sa.ForeignKey("document_drafts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("requests", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM document_drafts WHERE kind = 'cover_letter'")):
        raise RuntimeError("Cover letter drafts exist; downgrading would violate the restored kind check.")
    op.drop_table("cover_letters")
    op.drop_index("uq_document_drafts_one_generating", table_name="document_drafts")
    op.create_index("uq_document_drafts_one_generating", "document_drafts", ["application_id"], unique=True,
                    postgresql_where=sa.text("status = 'generating'"))
    op.drop_constraint("ck_document_drafts_kind", "document_drafts", type_="check")
    op.create_check_constraint("ck_document_drafts_kind", "document_drafts", "kind IN ('resume')")
