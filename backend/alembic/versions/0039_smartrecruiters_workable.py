"""Job discovery: SmartRecruiters and Workable employer boards

- job_sources.provider and discovered_jobs.provider also allow 'smartrecruiters' and 'workable' (public posting
  endpoints, imported like Greenhouse/Lever/Ashby boards once the employer's ownership is verified).
Downgrade refuses while any such board or posting exists (they'd violate the restored CHECKs).

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BOARDS = ("'greenhouse', 'lever', 'lever_eu', 'ashby'", "'workday'")
JOBS = ("'greenhouse', 'lever', 'lever_eu', 'ashby'", "'himalayas', 'jsearch'")
NEW = "'smartrecruiters', 'workable'"


def _checks(new: bool) -> None:
    extra = f", {NEW}" if new else ""
    for table, name, (ats, rest) in (("job_sources", "ck_job_sources_provider", BOARDS),
                                     ("discovered_jobs", "ck_discovered_jobs_provider", JOBS)):
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, f"provider IN ({ats}{extra}, {rest})")


def upgrade() -> None:
    _checks(new=True)


def downgrade() -> None:
    bind = op.get_bind()
    for table in ("job_sources", "discovered_jobs"):
        if bind.execute(sa.text(f"SELECT 1 FROM {table} WHERE provider IN ({NEW}) LIMIT 1")).first():
            raise RuntimeError(f"{table} has SmartRecruiters or Workable rows; remove them before downgrading.")
    _checks(new=False)
