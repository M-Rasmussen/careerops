"""Dashboard email: hidden conversations, completed and repeated tasks, replies across conversations

- gmail_threads.hidden_through: the latest message the applicant had seen when they hid the conversation from the
  Dashboard; only a newer incoming message shows it again. repeated_by: a newer conversation asks for the same task.
  completion_hint_at: a completion confirmation from this employer that names no position (never decides anything).
- gmail_messages.completed_by: the confirmation that completes this request. task_keys: keyed hashes of the stated
  posting ids and of the subject, and the kind of assessment. message_ref / reply_ref: keyed hashes of the message's
  Message-ID and In-Reply-To. No readable email content.

Columns only; existing rows keep everything they have (the next sync classifies them again from what is stored).

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("gmail_threads", sa.Column("hidden_through", sa.DateTime(timezone=True)))
    op.add_column("gmail_threads", sa.Column("completion_hint_at", sa.DateTime(timezone=True)))
    op.add_column("gmail_threads", sa.Column("repeated_by", sa.Uuid()))
    op.create_foreign_key("fk_gmail_threads_repeated_by", "gmail_threads", "gmail_threads", ["repeated_by"], ["id"],
                          ondelete="SET NULL")
    op.add_column("gmail_messages", sa.Column("task_keys", postgresql.ARRAY(sa.Text()), nullable=False,
                                              server_default=sa.text("'{}'::text[]")))
    op.add_column("gmail_messages", sa.Column("message_ref", sa.Text()))
    op.add_column("gmail_messages", sa.Column("reply_ref", sa.Text()))
    op.add_column("gmail_messages", sa.Column("completed_by", sa.Uuid()))
    op.create_foreign_key("fk_gmail_messages_completed_by", "gmail_messages", "gmail_messages", ["completed_by"], ["id"],
                          ondelete="SET NULL")
    op.create_index("ix_gmail_threads_repeated_by", "gmail_threads", ["repeated_by"])
    op.create_index("ix_gmail_messages_message_ref", "gmail_messages", ["message_ref"])
    op.create_index("ix_gmail_messages_reply_ref", "gmail_messages", ["reply_ref"])
    op.create_index("ix_gmail_messages_completed_by", "gmail_messages", ["completed_by"])


def downgrade() -> None:  # what was hidden is forgotten; messages and links stay
    for column in ("completed_by", "reply_ref", "message_ref", "task_keys"):
        op.drop_column("gmail_messages", column)
    for column in ("repeated_by", "completion_hint_at", "hidden_through"):
        op.drop_column("gmail_threads", column)
