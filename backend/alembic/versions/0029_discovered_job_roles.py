"""discovered_jobs: department and career-role eligibility (Stage 1 of relevance screening)

Additive, nullable. `department` is the provider's own department/team field (filled on the next sync). Role
eligibility (eligible / excluded / unclear, role family, reasons, classifier version) is computed by
`role_eligibility.classify`: on ingestion, when preferences are saved, and by `scripts.classify_roles` for existing rows
(dry run by default). Existing rows stay NULL ("not classified yet") until then; nothing else changes.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("discovered_jobs", sa.Column("department", sa.String(300), nullable=True))
    op.add_column("discovered_jobs", sa.Column("role_eligibility", sa.String(10), nullable=True))
    op.add_column("discovered_jobs", sa.Column("role_family", sa.String(20), nullable=True))
    op.add_column("discovered_jobs", sa.Column("role_reasons", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"),
                                               nullable=False))
    op.add_column("discovered_jobs", sa.Column("role_version", sa.String(20), nullable=True))
    op.create_check_constraint("ck_discovered_jobs_role_eligibility", "discovered_jobs",
                               "role_eligibility IS NULL OR role_eligibility IN ('eligible', 'excluded', 'unclear')")
    op.create_index("ix_discovered_jobs_role_eligibility", "discovered_jobs", ["role_eligibility"])


def downgrade() -> None:
    op.drop_index("ix_discovered_jobs_role_eligibility", table_name="discovered_jobs")
    op.drop_constraint("ck_discovered_jobs_role_eligibility", "discovered_jobs", type_="check")
    for column in ("role_version", "role_reasons", "role_family", "role_eligibility", "department"):
        op.drop_column("discovered_jobs", column)
