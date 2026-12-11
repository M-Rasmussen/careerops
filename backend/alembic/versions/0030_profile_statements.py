"""profile_statements and profile_contexts: My Profile's professional knowledge as statements with stable ids

Every line of an employment record's or project's description becomes a statement (an accomplishment or context line),
and a job's client/context headings become contexts, read with the same rules resume evidence uses, so the evidence
generation and matching see is unchanged (same fact ids, kinds, texts and groups). Detailed entries (2D.8A) add their
statements at the end of their group (an exact duplicate of a line already in that record is not added twice); the
entries themselves stay as the text the applicant wrote. The description columns are dropped: the text is a view of
the statements from now on. Drafts, approvals, documents and application snapshots keep the copies they already have.

Downgrade writes each description back from its active statements (detailed-entry statements excluded: the entries are
still there), so formatting is normalized ("- " bullets).

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-10
"""

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SOURCES = "('profile', 'resume_import', 'detailed_experience', 'conversation')"


def _timestamps() -> list[sa.Column]:
    return [sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)]


def upgrade() -> None:
    op.create_table(
        "profile_contexts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("profile_id", sa.Integer(), sa.ForeignKey("applicant_profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("experience_id", sa.Uuid(), sa.ForeignKey("applicant_experience.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("source", sa.String(30), nullable=False),
        *_timestamps(),
        sa.CheckConstraint("char_length(btrim(name)) > 0 AND strpos(name, E'\\n') = 0", name="ck_profile_contexts_name"),
        sa.CheckConstraint(f"source IN {SOURCES}", name="ck_profile_contexts_source"),
    )
    op.create_index("ix_profile_contexts_experience", "profile_contexts", ["experience_id"])
    op.create_table(
        "profile_statements",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("profile_id", sa.Integer(), sa.ForeignKey("applicant_profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("experience_id", sa.Uuid(), sa.ForeignKey("applicant_experience.id", ondelete="CASCADE"), nullable=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("applicant_projects.id", ondelete="CASCADE"), nullable=True),
        sa.Column("education_id", sa.Uuid(), sa.ForeignKey("applicant_education.id", ondelete="CASCADE"), nullable=True),
        sa.Column("context_id", sa.Uuid(), sa.ForeignKey("profile_contexts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("technologies", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(12), server_default="active", nullable=False),
        sa.Column("supersedes_id", sa.Uuid(), sa.ForeignKey("profile_statements.id", ondelete="SET NULL"), nullable=True),
        sa.Column("source", sa.String(30), nullable=False),
        sa.Column("source_detail", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        *_timestamps(),
        sa.CheckConstraint("num_nonnulls(experience_id, project_id, education_id) <= 1", name="ck_profile_statements_owner"),
        sa.CheckConstraint("context_id IS NULL OR experience_id IS NOT NULL", name="ck_profile_statements_context_job"),
        sa.CheckConstraint("kind <> 'context' OR num_nonnulls(experience_id, project_id) = 1",
                           name="ck_profile_statements_context_kind"),
        sa.CheckConstraint("kind IN ('accomplishment', 'context', 'learning')", name="ck_profile_statements_kind"),
        sa.CheckConstraint("status IN ('active', 'superseded', 'retracted')", name="ck_profile_statements_status"),
        sa.CheckConstraint(f"source IN {SOURCES}", name="ck_profile_statements_source"),
        sa.CheckConstraint("char_length(btrim(text)) BETWEEN 1 AND 20000 AND strpos(text, E'\\n') = 0",
                           name="ck_profile_statements_text"),
    )
    for name, column in (("experience", "experience_id"), ("project", "project_id"), ("education", "education_id"),
                         ("supersedes", "supersedes_id")):
        op.create_index(f"ix_profile_statements_{name}", "profile_statements", [column])

    _migrate_descriptions()
    op.drop_column("applicant_experience", "description")
    op.drop_column("applicant_projects", "description")


def _migrate_descriptions() -> None:
    # The reading rules as of this revision (the same functions resume evidence uses).
    from app.agent.resume_facts import split_statements
    from app.services.profile_statements import parse

    bind = op.get_bind()
    contexts = sa.table("profile_contexts", *(sa.column(c) for c in
                        ("id", "profile_id", "experience_id", "name", "position", "active", "source")))
    statements = sa.table("profile_statements", *(sa.column(c) for c in (
        "id", "profile_id", "experience_id", "project_id", "context_id", "kind", "text", "position", "status", "source")),
        sa.column("technologies", postgresql.JSONB), sa.column("source_detail", postgresql.JSONB))
    entries = bind.execute(sa.text(
        "SELECT id, experience_id, project_id, group_heading, body, result, context, technologies, requirement "
        "FROM applicant_evidence_entries ORDER BY created_at, id")).mappings().all()
    for table, column, grouped in (("applicant_experience", "experience_id", True),
                                   ("applicant_projects", "project_id", False)):
        for row in bind.execute(sa.text(f"SELECT id, profile_id, description FROM {table}")).mappings():
            # items: [kind, text, heading index or None, extra values]
            items: list[list] = [[p.kind, p.text, p.heading, {"source": "profile", "source_detail": {}}]
                                 for p in parse(row["description"], grouped)]
            for e in (e for e in entries if e[column] == row["id"]):
                head = next((i for i, it in enumerate(items) if it[0] == "heading" and it[1] == e["group_heading"]),
                            None) if grouped and e["group_heading"] else None
                texts = [*split_statements(e["body"]), *split_statements(e["result"]), *split_statements(e["context"])]
                for n, text in enumerate(texts, start=1):
                    if any(it[0] != "heading" and it[1] == text for it in items):
                        continue  # already a line of this record: not added twice
                    detail = {"entry_id": str(e["id"]), "part": n,
                              **({"requirement": e["requirement"]} if e["requirement"] else {})}
                    item = ["accomplishment", text, head, {"source": "detailed_experience", "source_detail": detail,
                                                           "technologies": list(e["technologies"] or [])}]
                    if head is None:  # ungrouped: before the first heading (or at the end when there's none)
                        at = next((i for i, it in enumerate(items) if it[0] == "heading"), len(items))
                    else:  # the end of its group
                        at = head + 1
                        while at < len(items) and items[at][0] == "accomplishment" and items[at][2] == head:
                            at += 1
                    items.insert(at, item)
                    for it in items:  # heading indexes after the insertion point shift by one
                        if it[2] is not None and it[2] >= at:
                            it[2] += 1
            ids = [uuid.uuid4() for _ in items]
            for position, (it, item_id) in enumerate(zip(items, ids, strict=True), start=1):
                kind, text, head, extra = it
                if kind == "heading":
                    bind.execute(contexts.insert().values(id=item_id, profile_id=row["profile_id"], experience_id=row["id"],
                                                          name=text, position=position, active=True, source="profile"))
                    continue
                bind.execute(statements.insert().values(
                    id=item_id, profile_id=row["profile_id"], **{column: row["id"]},
                    context_id=ids[head] if head is not None else None, kind=kind, text=text,
                    technologies=extra.get("technologies", []), position=position, status="active",
                    source=extra["source"], source_detail=extra["source_detail"]))


def downgrade() -> None:
    from app.services.profile_statements import render_items

    bind = op.get_bind()
    op.add_column("applicant_experience", sa.Column("description", sa.Text(), nullable=True))
    op.add_column("applicant_projects", sa.Column("description", sa.Text(), nullable=True))
    for table, column in (("applicant_experience", "experience_id"), ("applicant_projects", "project_id")):
        for (record_id,) in bind.execute(sa.text(f"SELECT id FROM {table}")):
            rows = bind.execute(sa.text(
                "SELECT 'heading' AS kind, name AS text, position FROM profile_contexts "
                "WHERE experience_id = :id AND active AND :column = 'experience_id' "
                "UNION ALL SELECT kind, text, position FROM profile_statements "
                f"WHERE {column} = :id AND status = 'active' AND source <> 'detailed_experience' "
                "ORDER BY position"), {"id": record_id, "column": column}).all()
            bind.execute(sa.text(f"UPDATE {table} SET description = :d WHERE id = :id"),
                         {"d": render_items([(r.kind, r.text) for r in rows]), "id": record_id})
    op.drop_table("profile_statements")
    op.drop_table("profile_contexts")
