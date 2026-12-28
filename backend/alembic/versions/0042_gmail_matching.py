"""Gmail matching (Phase 4): conversations linked to applications, saved jobs and discovered jobs; corrections

- gmail_thread_links: one row per (conversation, target). A target is a saved job (job_id: its application, if any,
  follows from it) or a discovered posting (discovered_job_id; job_id is filled in once that posting is saved).
  status linked (at most one per conversation) / suggested (automatic only) / rejected (the applicant's "not this
  one", never suggested or linked again automatically); source auto / manual. `evidence` = rule codes only (url,
  requisition, employer, title, correspondent): no email content. CASCADE with the conversation and the target.
- gmail_messages.manual_category / manual_action: the applicant's correction of a received message's classification
  (kept across reclassification; NULL = the automatic one).
- gmail_threads.decision may now hold any state the applicant sets (needs_action, reply_sent, waiting_for_employer,
  informational, handled, dismissed); it still holds until a newer incoming message.
Downgrade drops the links and corrections and clears decisions other than handled / dismissed.

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MANUAL_CATEGORIES = ("offer", "interview", "assessment", "request", "rejection", "confirmation", "outreach",
                     "follow_up", "uncertain")
DECISIONS = ("needs_action", "reply_sent", "waiting_for_employer", "informational", "handled", "dismissed")


def upgrade() -> None:
    op.create_table(
        "gmail_thread_links",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("thread_id", sa.Uuid(), sa.ForeignKey("gmail_threads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("jobs.id", ondelete="CASCADE"), nullable=True),
        sa.Column("discovered_job_id", sa.Uuid(), sa.ForeignKey("discovered_jobs.id", ondelete="CASCADE"),
                  nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("evidence", ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("job_id IS NOT NULL OR discovered_job_id IS NOT NULL", name="ck_gmail_thread_links_target"),
        sa.CheckConstraint("status IN ('linked', 'suggested', 'rejected')", name="ck_gmail_thread_links_status"),
        sa.CheckConstraint("source IN ('auto', 'manual')", name="ck_gmail_thread_links_source"),
        sa.CheckConstraint("status <> 'suggested' OR source = 'auto'", name="ck_gmail_thread_links_suggested_auto"),
        sa.CheckConstraint("status <> 'rejected' OR source = 'manual'", name="ck_gmail_thread_links_rejected_manual"),
    )
    op.create_index("uq_gmail_thread_links_linked", "gmail_thread_links", ["thread_id"], unique=True,
                    postgresql_where=sa.text("status = 'linked'"))
    op.create_index("uq_gmail_thread_links_job", "gmail_thread_links", ["thread_id", "job_id"], unique=True,
                    postgresql_where=sa.text("job_id IS NOT NULL"))
    op.create_index("uq_gmail_thread_links_discovered", "gmail_thread_links", ["thread_id", "discovered_job_id"],
                    unique=True, postgresql_where=sa.text("job_id IS NULL"))
    op.create_index("ix_gmail_thread_links_job_id", "gmail_thread_links", ["job_id"])

    op.add_column("gmail_messages", sa.Column("manual_category", sa.Text(), nullable=True))
    op.add_column("gmail_messages", sa.Column("manual_action", sa.Text(), nullable=True))
    op.create_check_constraint("ck_gmail_messages_manual_category", "gmail_messages",
                               f"manual_category IS NULL OR manual_category IN {MANUAL_CATEGORIES}")
    op.create_check_constraint("ck_gmail_messages_manual_action", "gmail_messages",
                               "manual_action IS NULL OR (manual_action IN ('reply', 'task') "
                               "AND manual_category IS NOT NULL)")

    op.drop_constraint("ck_gmail_threads_decision", "gmail_threads", type_="check")
    op.create_check_constraint("ck_gmail_threads_decision", "gmail_threads", f"decision IS NULL OR decision IN {DECISIONS}")


def downgrade() -> None:
    op.execute("UPDATE gmail_threads SET decision = NULL, decided_at = NULL "
               "WHERE decision NOT IN ('handled', 'dismissed')")
    op.drop_constraint("ck_gmail_threads_decision", "gmail_threads", type_="check")
    op.create_check_constraint("ck_gmail_threads_decision", "gmail_threads",
                               "decision IS NULL OR decision IN ('handled', 'dismissed')")
    for name in ("ck_gmail_messages_manual_action", "ck_gmail_messages_manual_category"):
        op.drop_constraint(name, "gmail_messages", type_="check")
    op.drop_column("gmail_messages", "manual_action")
    op.drop_column("gmail_messages", "manual_category")
    op.drop_table("gmail_thread_links")
