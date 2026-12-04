"""Automatic AI matching of discovered jobs (Stage 2D.9B): the durable queue, and assessments of discovered jobs

Additive. `job_matches.job_id` becomes nullable: an assessment is of a saved job (job_id, as before) or of a discovered
job (discovered_job_id), exactly one. Existing rows all have job_id, so they satisfy the new CHECK unchanged.
`agent_runs.discovered_job_id` links a run to the discovered job it assessed. New tables: `match_tasks` (the queue)
and `matching_queue_state` (one row: pause switch, local model outage). Nothing is rewritten or deleted.

Downgrade refuses while assessments of discovered jobs exist (job_id would have to be NOT NULL again).

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agent_runs", sa.Column("discovered_job_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("agent_runs_discovered_job_id_fkey", "agent_runs", "discovered_jobs", ["discovered_job_id"], ["id"],
                          ondelete="RESTRICT")
    op.create_index("ix_agent_runs_discovered_job_id", "agent_runs", ["discovered_job_id"])

    op.add_column("job_matches", sa.Column("discovered_job_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("job_matches_discovered_job_id_fkey", "job_matches", "discovered_jobs", ["discovered_job_id"], ["id"],
                          ondelete="RESTRICT")
    op.alter_column("job_matches", "job_id", existing_type=sa.Uuid(), nullable=True)
    op.create_check_constraint("ck_job_matches_subject", "job_matches", "(job_id IS NULL) <> (discovered_job_id IS NULL)")
    op.create_check_constraint("ck_job_matches_discovered_profile", "job_matches",
                               "discovered_job_id IS NULL OR profile_source = 'my_profile'")
    op.create_index("ix_job_matches_discovered_job_id", "job_matches", ["discovered_job_id", "created_at"])

    op.create_table(
        "match_tasks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("discovered_job_id", sa.Uuid(), sa.ForeignKey("discovered_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("origin", sa.String(10), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("run_after", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_type", sa.String(40), nullable=True),
        sa.Column("outcome", sa.String(40), nullable=True),
        sa.Column("match_id", sa.Uuid(), sa.ForeignKey("job_matches.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('queued', 'running', 'done', 'failed', 'cancelled')", name="ck_match_tasks_status"),
        sa.CheckConstraint("origin IN ('discovery', 'reassess', 'job', 'retry')", name="ck_match_tasks_origin"),
        sa.CheckConstraint("attempts >= 0", name="ck_match_tasks_attempts"),
        sa.CheckConstraint("status <> 'running' OR locked_at IS NOT NULL", name="ck_match_tasks_lease"),
    )
    op.create_index("uq_match_tasks_queued", "match_tasks", ["discovered_job_id"], unique=True,
                    postgresql_where=sa.text("status = 'queued'"))
    op.create_index("uq_match_tasks_running", "match_tasks", ["discovered_job_id"], unique=True,
                    postgresql_where=sa.text("status = 'running'"))
    op.create_index("ix_match_tasks_claim", "match_tasks", ["status", "priority", "run_after"])
    op.create_index("ix_match_tasks_job_created", "match_tasks", ["discovered_job_id", "created_at"])

    op.create_table(
        "matching_queue_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("paused", sa.Boolean(), nullable=False),
        sa.Column("provider_unavailable_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("provider_error_type", sa.String(40), nullable=True),
        sa.Column("outages", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_matching_queue_state_singleton"),
    )


def downgrade() -> None:
    conn = op.get_bind()
    if conn.execute(sa.text("SELECT 1 FROM job_matches WHERE discovered_job_id IS NOT NULL LIMIT 1")).first():
        raise RuntimeError("Assessments of discovered jobs exist; refusing to downgrade (they would be lost).")
    op.drop_table("matching_queue_state")
    op.drop_table("match_tasks")
    op.drop_index("ix_job_matches_discovered_job_id", table_name="job_matches")
    op.drop_constraint("ck_job_matches_discovered_profile", "job_matches", type_="check")
    op.drop_constraint("ck_job_matches_subject", "job_matches", type_="check")
    op.alter_column("job_matches", "job_id", existing_type=sa.Uuid(), nullable=False)
    op.drop_constraint("job_matches_discovered_job_id_fkey", "job_matches", type_="foreignkey")
    op.drop_column("job_matches", "discovered_job_id")
    op.drop_index("ix_agent_runs_discovered_job_id", table_name="agent_runs")
    op.drop_constraint("agent_runs_discovered_job_id_fkey", "agent_runs", type_="foreignkey")
    op.drop_column("agent_runs", "discovered_job_id")
