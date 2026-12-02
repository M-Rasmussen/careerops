"""AI usage ledger: cost accounting columns on agent_runs

Adds nullable / defaulted columns only; existing runs (job matching) become cost_status 'none' and keep every value.
Constraints keep a reservation, a reported cost and an assumed (estimated) charge consistent; see models.AgentRun.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHECKS = {
    "ck_agent_runs_cost_status": "cost_status IN ('none', 'reserved', 'reported', 'assumed')",
    "ck_agent_runs_cost_amounts": "(estimated_cost_usd IS NULL OR estimated_cost_usd >= 0) AND "
                                  "(reported_cost_usd IS NULL OR reported_cost_usd >= 0)",
    "ck_agent_runs_reserved": "cost_status <> 'reserved' OR (status = 'running' AND estimated_cost_usd IS NOT NULL)",
    "ck_agent_runs_assumed": "cost_status <> 'assumed' OR estimated_cost_usd IS NOT NULL",
    "ck_agent_runs_reported": "cost_status <> 'reported' OR reported_cost_usd IS NOT NULL",
}


def upgrade() -> None:
    op.add_column("agent_runs", sa.Column("operation_id", sa.Uuid(), nullable=True))
    op.add_column("agent_runs", sa.Column("cost_status", sa.String(10), server_default="none", nullable=False))
    op.add_column("agent_runs", sa.Column("estimated_cost_usd", sa.Numeric(12, 6), nullable=True))
    op.add_column("agent_runs", sa.Column("reported_cost_usd", sa.Numeric(12, 6), nullable=True))
    op.add_column("agent_runs", sa.Column("provider_request_id", sa.String(200), nullable=True))
    for name, condition in CHECKS.items():
        op.create_check_constraint(name, "agent_runs", condition)
    op.create_index("ix_agent_runs_operation_id", "agent_runs", ["operation_id"])


def downgrade() -> None:
    # Drops the cost columns (and so the recorded costs); the runs themselves are kept.
    op.drop_index("ix_agent_runs_operation_id", table_name="agent_runs")
    for name in CHECKS:
        op.drop_constraint(name, "agent_runs", type_="check")
    for column in ("provider_request_id", "reported_cost_usd", "estimated_cost_usd", "cost_status", "operation_id"):
        op.drop_column("agent_runs", column)
