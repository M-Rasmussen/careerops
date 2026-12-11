"""rendered document provenance: approval fingerprint and copied approval metadata (Stage 2D.4E)

Adds columns to rendered_document_versions; nothing else changes. Existing rows are backfilled only from their approval
when it still exists (fingerprint computed with the same "approval-content-v1" rules as
services.resume_documents.approval_fingerprint, written out here so this migration never changes with the app).
A row whose approval no longer exists keeps the new columns empty: nothing is invented. A CHECK keeps the copied
metadata all set or all empty, and a trigger now also refuses deleting provenance while its document version exists.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-03
"""

import hashlib
import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ALL_OR_NONE = (
    "(approval_sha256 IS NULL AND fingerprint_version IS NULL AND model_id IS NULL AND prompt_version IS NULL "
    "AND approved_at IS NULL AND warnings_acknowledged IS NULL) OR (approval_sha256 IS NOT NULL AND fingerprint_version "
    "IS NOT NULL AND model_id IS NOT NULL AND prompt_version IS NOT NULL AND approved_at IS NOT NULL AND "
    "warnings_acknowledged IS NOT NULL)"
)


def _fingerprint_v1(resume: dict, contact: dict) -> str:
    canonical = json.dumps({"contact": contact, "format": "approval-content-v1", "resume": resume}, sort_keys=True,
                           ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def upgrade() -> None:
    for column in (sa.Column("approval_sha256", sa.String(64)), sa.Column("fingerprint_version", sa.String(40)),
                   sa.Column("model_id", sa.String(220)), sa.Column("prompt_version", sa.String(40)),
                   sa.Column("approved_at", sa.DateTime(timezone=True)), sa.Column("warnings_acknowledged", sa.Boolean())):
        op.add_column("rendered_document_versions", column)

    conn = op.get_bind()
    rows = conn.execute(sa.text(
        "SELECT r.version_id, a.resume, a.contact, a.model_id, a.prompt_version, a.approved_at, a.warnings_acknowledged "
        "FROM rendered_document_versions r JOIN document_draft_approvals a ON a.id = r.approval_id")).all()
    if rows:  # provenance is insert-only: this one-time backfill is the only update ever made to it
        op.execute("ALTER TABLE rendered_document_versions DISABLE TRIGGER trg_rendered_document_versions_immutable")
        for r in rows:
            conn.execute(sa.text(
                "UPDATE rendered_document_versions SET approval_sha256 = :sha, fingerprint_version = 'approval-content-v1', "
                "model_id = :model, prompt_version = :prompt, approved_at = :approved, warnings_acknowledged = :ack "
                "WHERE version_id = :version"),
                {"sha": _fingerprint_v1(r.resume, r.contact), "model": r.model_id, "prompt": r.prompt_version,
                 "approved": r.approved_at, "ack": r.warnings_acknowledged, "version": r.version_id})
        op.execute("ALTER TABLE rendered_document_versions ENABLE TRIGGER trg_rendered_document_versions_immutable")

    op.create_check_constraint("ck_rendered_document_versions_provenance", "rendered_document_versions", ALL_OR_NONE)
    op.create_check_constraint("ck_rendered_document_versions_sha256", "rendered_document_versions",
                               "approval_sha256 ~ '^[0-9a-f]{64}$'")
    # Provenance goes only with its document version (FK CASCADE); deleting it on its own is refused.
    op.execute("""
        CREATE FUNCTION rendered_document_versions_kept() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF EXISTS (SELECT 1 FROM document_versions WHERE id = OLD.version_id) THEN
                RAISE EXCEPTION 'rendered document provenance is kept while its document version exists'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN OLD;
        END $$;
        CREATE TRIGGER trg_rendered_document_versions_kept BEFORE DELETE ON rendered_document_versions
            FOR EACH ROW EXECUTE FUNCTION rendered_document_versions_kept();
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_rendered_document_versions_kept ON rendered_document_versions")
    op.execute("DROP FUNCTION rendered_document_versions_kept()")
    op.drop_constraint("ck_rendered_document_versions_sha256", "rendered_document_versions")
    op.drop_constraint("ck_rendered_document_versions_provenance", "rendered_document_versions")
    for name in ("warnings_acknowledged", "approved_at", "prompt_version", "model_id", "fingerprint_version",
                 "approval_sha256"):
        op.drop_column("rendered_document_versions", name)
