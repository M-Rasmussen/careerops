"""Diagnostics of structured model calls

agent_runs.diagnostics (JSONB, nullable): finish reasons, reasoning vs answer tokens, answer length and, for a failed
call, the safe cause (Pydantic field paths, error types and numeric limits, or the JSON error position). Never prompt
or response content. Additive: earlier runs have none.

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agent_runs", sa.Column("diagnostics", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_runs", "diagnostics")
