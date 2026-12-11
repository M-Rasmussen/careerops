"""rendered document versions: provenance of resumes rendered from approvals (Stage 2D.4C)

New table only; nothing existing is touched. See models.RenderedDocumentVersion.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "rendered_document_versions",
        sa.Column("version_id", sa.Uuid(), sa.ForeignKey("document_versions.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("approval_id", sa.Uuid(), nullable=False),
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("draft_id", sa.Uuid(), nullable=False),
        sa.Column("draft_version", sa.Integer(), nullable=False),
        sa.Column("format", sa.String(10), nullable=False),
        sa.Column("renderer_version", sa.String(40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("format IN ('pdf', 'docx')", name="ck_rendered_document_versions_format"),
        sa.UniqueConstraint("approval_id", "format", "renderer_version", name="uq_rendered_document_versions_render"),
    )
    # Provenance never changes; it goes only with its document version.
    op.execute("""
        CREATE FUNCTION rendered_document_versions_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'rendered document provenance is immutable' USING ERRCODE = 'check_violation';
        END $$;
        CREATE TRIGGER trg_rendered_document_versions_immutable BEFORE UPDATE ON rendered_document_versions
            FOR EACH ROW EXECUTE FUNCTION rendered_document_versions_immutable();
    """)


def downgrade() -> None:
    op.drop_table("rendered_document_versions")
    op.execute("DROP FUNCTION rendered_document_versions_immutable()")
