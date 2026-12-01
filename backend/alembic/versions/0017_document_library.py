"""document library: stored files, documents, immutable versions, per-application selections

New tables only (schema change; no existing row is touched). File bytes are content-addressed by SHA-256 and checked
against their hash by the database. Three triggers enforce what constraints can't express: immutable version identity,
selecting only library or own documents, and documents never moving to another application.

Revision ID: 0017
Revises: 0016
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS = "('resume', 'cover_letter')"
MEDIA = "('application/pdf', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')"
SOURCES = "('upload', 'copied', 'generated')"


def _created() -> sa.Column:
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "document_files",
        sa.Column("sha256", sa.String(64), primary_key=True),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("media_type", sa.String(100), nullable=False),
        _created(),
        sa.CheckConstraint("sha256 = encode(sha256(content), 'hex')", name="ck_document_files_sha256"),
        sa.CheckConstraint("size_bytes > 0 AND size_bytes = octet_length(content)", name="ck_document_files_size"),
        sa.CheckConstraint(f"media_type IN {MEDIA}", name="ck_document_files_media_type"),
    )
    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("application_id", sa.Uuid(), sa.ForeignKey("applications.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("is_master", sa.Boolean(), server_default=sa.false(), nullable=False),
        _created(),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(f"kind IN {KINDS}", name="ck_documents_kind"),
        sa.CheckConstraint("length(btrim(title)) > 0", name="ck_documents_title"),
        sa.CheckConstraint("NOT is_master OR application_id IS NULL", name="ck_documents_master_in_library"),
        sa.UniqueConstraint("id", "kind", name="uq_documents_id_kind"),
    )
    op.create_index("uq_documents_one_master_per_kind", "documents", ["kind"], unique=True, postgresql_where=sa.text("is_master"))
    op.create_index("ix_documents_application_id", "documents", ["application_id"])
    op.create_table(
        "document_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("document_id", sa.Uuid(), sa.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("file_sha256", sa.String(64), sa.ForeignKey("document_files.sha256", ondelete="RESTRICT"), nullable=False),
        sa.Column("original_filename", sa.String(255), nullable=True),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("copied_from_version_id", sa.Uuid(), sa.ForeignKey("document_versions.id", ondelete="SET NULL"), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        _created(),
        sa.CheckConstraint("version_no >= 1", name="ck_document_versions_number"),
        sa.CheckConstraint(f"source IN {SOURCES}", name="ck_document_versions_source"),
        sa.CheckConstraint("page_count IS NULL OR page_count >= 1", name="ck_document_versions_pages"),
        sa.UniqueConstraint("document_id", "version_no", name="uq_document_versions_number"),
        sa.UniqueConstraint("id", "document_id", name="uq_document_versions_id_document"),
    )
    op.create_index("ix_document_versions_file", "document_versions", ["file_sha256"])
    op.create_table(
        "application_document_selections",
        sa.Column("application_id", sa.Uuid(), sa.ForeignKey("applications.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("kind", sa.String(20), primary_key=True),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("selected_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["version_id", "document_id"], ["document_versions.id", "document_versions.document_id"],
                                name="fk_selection_version", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["document_id", "kind"], ["documents.id", "documents.kind"],
                                name="fk_selection_document_kind", ondelete="RESTRICT"),
    )
    op.create_index("ix_application_document_selections_version", "application_document_selections", ["version_id"])

    # A version's identity never changes (notes and the display filename may; copied_from may be cleared by its FK).
    op.execute("""
        CREATE FUNCTION document_versions_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'document versions are immutable' USING ERRCODE = 'check_violation';
        END $$;
        CREATE TRIGGER trg_document_versions_immutable BEFORE UPDATE ON document_versions FOR EACH ROW
            WHEN ((OLD.document_id, OLD.version_no, OLD.file_sha256, OLD.source, OLD.created_at)
                  IS DISTINCT FROM (NEW.document_id, NEW.version_no, NEW.file_sha256, NEW.source, NEW.created_at))
            EXECUTE FUNCTION document_versions_immutable();
    """)
    # An application selects only library documents or its own.
    op.execute("""
        CREATE FUNCTION document_selection_owner() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF EXISTS (SELECT 1 FROM documents d WHERE d.id = NEW.document_id
                       AND d.application_id IS NOT NULL AND d.application_id <> NEW.application_id) THEN
                RAISE EXCEPTION 'document belongs to another application' USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER trg_document_selection_owner BEFORE INSERT OR UPDATE ON application_document_selections
            FOR EACH ROW EXECUTE FUNCTION document_selection_owner();
    """)
    # A document can be detached to the library, never moved to another application (that would break selections).
    op.execute("""
        CREATE FUNCTION documents_owner_fixed() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'a document can only be detached to the library, not moved' USING ERRCODE = 'check_violation';
        END $$;
        CREATE TRIGGER trg_documents_owner_fixed BEFORE UPDATE OF application_id ON documents FOR EACH ROW
            WHEN (NEW.application_id IS NOT NULL AND NEW.application_id IS DISTINCT FROM OLD.application_id)
            EXECUTE FUNCTION documents_owner_fixed();
    """)


def downgrade() -> None:
    op.drop_table("application_document_selections")
    op.drop_table("document_versions")
    op.drop_table("documents")
    op.drop_table("document_files")
    for fn in ("document_versions_immutable", "document_selection_owner", "documents_owner_fixed"):
        op.execute(f"DROP FUNCTION IF EXISTS {fn}()")
