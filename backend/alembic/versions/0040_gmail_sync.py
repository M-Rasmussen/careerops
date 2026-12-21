"""Gmail sync (Phase 2): encrypted employment correspondence and a persistent sync checkpoint

- gmail_sync_state: one row (id = 1; created on demand, so a database restored without Gmail data starts over):
  enabled (the applicant started the import), generation (bumped by pause / disconnect / delete: a worker holding an
  older one can't write), the lease of the running worker, the account's keyed hash, the history checkpoint and the
  last successful sync, a time scan in progress (resumable page by page), retry backoff, the last error, the
  downtime-gap warning and the latest run's counters.
- gmail_threads / gmail_messages: one row per conversation and per stored message (Gmail ids unique, so a message is
  stored once). Everything personal is in `content`, sealed with AES-256-GCM (services/encryption; bound to the Gmail
  message id); readable columns are opaque ids, dates, direction, the Spam flag, why it was kept, and keyed hashes of
  the correspondents' addresses (equality lookups only).
- gmail_skipped: Gmail ids examined and not kept (unrelated, job-alert digest, Trash, draft, chat, too old), with no
  content, so a replayed sync doesn't fetch them again; purged after 35 days.
scripts/backup.sh dumps these tables' structure but not their data.

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RELEVANCE = "('recruiting_system', 'job_board', 'employer', 'content', 'known_correspondent', 'thread')"
SKIPPED = "('unrelated', 'digest', 'trash', 'draft', 'chat', 'too_old', 'self')"


def upgrade() -> None:
    op.create_table(
        "gmail_sync_state",
        sa.Column("id", sa.SmallInteger(), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("generation", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("account_hash", sa.Text(), nullable=True),
        sa.Column("history_id", sa.Text(), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_owner", sa.Text(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("scan", JSONB(), nullable=True),
        sa.Column("progress", JSONB(), nullable=True),
        sa.Column("failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("warning", JSONB(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("id = 1", name="ck_gmail_sync_state_single_row"),
        sa.CheckConstraint("(lease_owner IS NULL) = (lease_until IS NULL)", name="ck_gmail_sync_state_lease"),
    )
    op.create_table(
        "gmail_threads",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("gmail_thread_id", sa.Text(), nullable=False, unique=True),
        sa.Column("first_message_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("message_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_gmail_threads_last_message_at", "gmail_threads", ["last_message_at"])
    op.create_table(
        "gmail_messages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("gmail_id", sa.Text(), nullable=False, unique=True),
        sa.Column("thread_id", sa.Uuid(), sa.ForeignKey("gmail_threads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("internal_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("direction", sa.Text(), nullable=False),
        sa.Column("in_spam", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("relevance", sa.Text(), nullable=False),
        sa.Column("party_hashes", ARRAY(sa.Text()), nullable=False, server_default=sa.text("'{}'::text[]")),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("body_truncated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("stored_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("direction IN ('incoming', 'outgoing')", name="ck_gmail_messages_direction"),
        sa.CheckConstraint(f"relevance IN {RELEVANCE}", name="ck_gmail_messages_relevance"),
    )
    op.create_index("ix_gmail_messages_thread", "gmail_messages", ["thread_id"])
    op.create_index("ix_gmail_messages_internal_date", "gmail_messages", ["internal_date"])
    op.create_index("ix_gmail_messages_party_hashes", "gmail_messages", ["party_hashes"], postgresql_using="gin")
    op.create_table(
        "gmail_skipped",
        sa.Column("gmail_id", sa.Text(), primary_key=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("skipped_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(f"reason IN {SKIPPED}", name="ck_gmail_skipped_reason"),
    )
    op.create_index("ix_gmail_skipped_skipped_at", "gmail_skipped", ["skipped_at"])


def downgrade() -> None:
    # Gmail data is excluded from backups and re-imported from Gmail (last 30 days) after an upgrade.
    op.drop_table("gmail_skipped")
    op.drop_table("gmail_messages")
    op.drop_table("gmail_threads")
    op.drop_table("gmail_sync_state")
