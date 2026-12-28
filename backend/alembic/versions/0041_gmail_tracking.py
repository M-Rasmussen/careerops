"""Gmail classification and tracking (Phase 3): readable classification of messages and conversation states

- gmail_messages: category, action ('reply' a reply answers it / 'task' a reply doesn't complete it), the rule ids
  that matched (signals), an explicitly stated deadline date (relative = computed from the message date) and a
  confirmed interview time/date, and the rule version. NULL rule_version = not classified yet (the next sync run
  classifies it from its stored content and minimizes that content).
- gmail_threads: the conversation's category and action state, the open request's deadline, a confirmed interview,
  which messages hold that wording, and the applicant's decision (handled / dismissed) with its time.
Columns only: existing rows keep their data; downgrade drops the columns.

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CATEGORIES = ("offer", "interview", "assessment", "request", "rejection", "confirmation", "outreach", "follow_up",
              "reply", "uncertain")
STATES = ("needs_action", "reply_sent", "waiting_for_employer", "upcoming", "informational", "uncertain", "handled",
          "dismissed")


def upgrade() -> None:
    op.add_column("gmail_messages", sa.Column("category", sa.Text(), nullable=True))
    op.add_column("gmail_messages", sa.Column("action", sa.Text(), nullable=True))
    op.add_column("gmail_messages", sa.Column("signals", ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"),
                                              nullable=False))
    op.add_column("gmail_messages", sa.Column("deadline_on", sa.Date(), nullable=True))
    op.add_column("gmail_messages", sa.Column("deadline_relative", sa.Boolean(), server_default=sa.text("false"),
                                              nullable=False))
    op.add_column("gmail_messages", sa.Column("interview_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("gmail_messages", sa.Column("interview_on", sa.Date(), nullable=True))
    op.add_column("gmail_messages", sa.Column("rule_version", sa.Integer(), nullable=True))
    op.create_check_constraint("ck_gmail_messages_category", "gmail_messages",
                               f"category IS NULL OR category IN {CATEGORIES}")
    op.create_check_constraint("ck_gmail_messages_action", "gmail_messages", "action IS NULL OR action IN ('reply', 'task')")

    op.add_column("gmail_threads", sa.Column("category", sa.Text(), nullable=True))
    op.add_column("gmail_threads", sa.Column("action_state", sa.Text(), nullable=True))
    op.add_column("gmail_threads", sa.Column("deadline_on", sa.Date(), nullable=True))
    op.add_column("gmail_threads", sa.Column("deadline_relative", sa.Boolean(), server_default=sa.text("false"),
                                             nullable=False))
    op.add_column("gmail_threads", sa.Column("interview_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("gmail_threads", sa.Column("interview_on", sa.Date(), nullable=True))
    op.add_column("gmail_threads", sa.Column("action_message_id", sa.Uuid(), nullable=True))
    op.add_column("gmail_threads", sa.Column("event_message_id", sa.Uuid(), nullable=True))
    op.add_column("gmail_threads", sa.Column("decision", sa.Text(), nullable=True))
    op.add_column("gmail_threads", sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint("ck_gmail_threads_category", "gmail_threads", f"category IS NULL OR category IN {CATEGORIES}")
    op.create_check_constraint("ck_gmail_threads_action_state", "gmail_threads",
                               f"action_state IS NULL OR action_state IN {STATES}")
    op.create_check_constraint("ck_gmail_threads_decision", "gmail_threads",
                               "decision IS NULL OR decision IN ('handled', 'dismissed')")
    op.create_check_constraint("ck_gmail_threads_decided", "gmail_threads", "(decision IS NULL) = (decided_at IS NULL)")
    op.create_index("ix_gmail_threads_action_state", "gmail_threads", ["action_state"])


def downgrade() -> None:
    op.drop_index("ix_gmail_threads_action_state", table_name="gmail_threads")
    for name in ("ck_gmail_threads_decided", "ck_gmail_threads_decision", "ck_gmail_threads_action_state",
                 "ck_gmail_threads_category"):
        op.drop_constraint(name, "gmail_threads", type_="check")
    for column in ("decided_at", "decision", "event_message_id", "action_message_id", "interview_on", "interview_at",
                   "deadline_relative", "deadline_on", "action_state", "category"):
        op.drop_column("gmail_threads", column)
    for name in ("ck_gmail_messages_action", "ck_gmail_messages_category"):
        op.drop_constraint(name, "gmail_messages", type_="check")
    for column in ("rule_version", "interview_on", "interview_at", "deadline_relative", "deadline_on", "signals",
                   "action", "category"):
        op.drop_column("gmail_messages", column)
