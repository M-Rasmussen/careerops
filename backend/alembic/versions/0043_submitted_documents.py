"""Submitted documents (Phase 5): the exact résumé and cover-letter versions the applicant confirms were sent

- application_submitted_documents: at most one row per (application, kind), written only by the applicant's
  confirmation: at Mark as applied (`recorded` 'at_submission') or later on the submitted application ('later').
  document_id + version_id = that exact version; both NULL = the applicant confirmed none of that kind was sent. No row
  = not confirmed (the application page proposes the latest available version, marked unconfirmed).
- Same integrity rules as application_document_selections: the version belongs to the document, the document has the
  row's kind, and it's a library document or this application's own (the existing document_selection_owner trigger);
  RESTRICT, so a submitted version and its document can't be deleted. Selections (intent while preparing) are
  unchanged.

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "application_submitted_documents",
        sa.Column("application_id", sa.Uuid(), sa.ForeignKey("applications.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("kind", sa.String(20), primary_key=True),
        sa.Column("document_id", sa.Uuid(), nullable=True),
        sa.Column("version_id", sa.Uuid(), nullable=True),
        sa.Column("recorded", sa.String(20), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["version_id", "document_id"], ["document_versions.id", "document_versions.document_id"],
                                name="fk_submitted_version", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["document_id", "kind"], ["documents.id", "documents.kind"],
                                name="fk_submitted_document_kind", ondelete="RESTRICT"),
        sa.CheckConstraint("kind IN ('resume', 'cover_letter')", name="ck_submitted_documents_kind"),
        sa.CheckConstraint("recorded IN ('at_submission', 'later')", name="ck_submitted_documents_recorded"),
        sa.CheckConstraint("(document_id IS NULL) = (version_id IS NULL)", name="ck_submitted_documents_both"),
    )
    op.create_index("ix_application_submitted_documents_version", "application_submitted_documents", ["version_id"])
    op.execute("CREATE TRIGGER trg_submitted_document_owner BEFORE INSERT OR UPDATE ON application_submitted_documents "
               "FOR EACH ROW EXECUTE FUNCTION document_selection_owner()")


def downgrade() -> None:
    op.drop_table("application_submitted_documents")  # its trigger goes with it; the function stays (selections)
