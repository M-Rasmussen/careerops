"""applicant profile: contact details, links, education, employment history, skills, common answers

New tables only; no existing table or row is touched. The profile is a single row (id = 1), like
candidate_profiles; child records reference it with ON DELETE CASCADE and have stable UUIDs.

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MONTH_CHECK = "({p}_month IS NULL OR ({p}_month BETWEEN 1 AND 12 AND {p}_year IS NOT NULL))"
YEAR_CHECK = "({p}_year IS NULL OR {p}_year BETWEEN 1900 AND 2100)"
RANGE_CHECK = (
    "end_year IS NULL OR start_year IS NULL OR "
    "end_year * 100 + COALESCE(end_month, 12) >= start_year * 100 + COALESCE(start_month, 1)"
)


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    ]


def _child() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("profile_id", sa.Integer(), sa.ForeignKey("applicant_profiles.id", ondelete="CASCADE"), nullable=False),
    ]


def _dates(table: str) -> list:
    return [
        sa.Column("start_year", sa.Integer(), nullable=True),
        sa.Column("start_month", sa.Integer(), nullable=True),
        sa.Column("end_year", sa.Integer(), nullable=True),
        sa.Column("end_month", sa.Integer(), nullable=True),
        sa.CheckConstraint(MONTH_CHECK.format(p="start") + " AND " + MONTH_CHECK.format(p="end"), name=f"ck_{table}_months"),
        sa.CheckConstraint(YEAR_CHECK.format(p="start") + " AND " + YEAR_CHECK.format(p="end"), name=f"ck_{table}_years"),
        sa.CheckConstraint(RANGE_CHECK, name=f"ck_{table}_date_order"),
    ]


def upgrade() -> None:
    s = lambda n: sa.Column(n[0], sa.String(n[1]), nullable=True)  # noqa: E731
    op.create_table(
        "applicant_profiles",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        *[s(c) for c in (("first_name", 100), ("middle_name", 100), ("last_name", 100), ("preferred_name", 100),
                         ("email", 254), ("phone", 40), ("street_address", 200), ("city", 100), ("region", 100),
                         ("postal_code", 20), ("country", 100))],
        sa.Column("work_authorized_us", sa.Boolean(), nullable=True),
        sa.Column("requires_sponsorship", sa.Boolean(), nullable=True),
        sa.Column("willing_to_relocate", sa.Boolean(), nullable=True),
        s(("preferred_workplace", 10)),
        s(("preferred_employment_type", 40)),
        sa.Column("earliest_start_date", sa.Date(), nullable=True),
        s(("notice_period", 100)),
        s(("desired_compensation", 100)),
        sa.Column("preferred_locations", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        *_timestamps(),
        sa.CheckConstraint("id = 1", name="ck_applicant_profiles_singleton"),
        sa.CheckConstraint(
            "preferred_workplace IS NULL OR preferred_workplace IN ('remote', 'hybrid', 'onsite', 'flexible')",
            name="ck_applicant_profiles_preferred_workplace",
        ),
    )
    op.create_table(
        "applicant_links",
        *_child(),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        s(("label", 100)),
        sa.Column("url", sa.String(2048), nullable=False),
        *_timestamps(),
        sa.CheckConstraint("kind IN ('linkedin', 'github', 'portfolio', 'website', 'other')", name="ck_applicant_links_kind"),
        sa.UniqueConstraint("profile_id", "url", name="uq_applicant_links_url"),
    )
    op.create_index("uq_applicant_links_single_kind", "applicant_links", ["profile_id", "kind"], unique=True,
                    postgresql_where=sa.text("kind IN ('linkedin', 'github')"))
    op.create_table(
        "applicant_education",
        *_child(),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("institution", sa.String(200), nullable=False),
        s(("degree", 100)),
        s(("field_of_study", 200)),
        *_dates("applicant_education"),
        sa.Column("currently_attending", sa.Boolean(), nullable=False),
        s(("location", 200)),
        sa.Column("notes", sa.Text(), nullable=True),
        *_timestamps(),
    )
    op.create_index("ix_applicant_education_profile", "applicant_education", ["profile_id"])
    op.create_table(
        "applicant_experience",
        *_child(),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("employer", sa.String(200), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        s(("employment_type", 40)),
        *_dates("applicant_experience"),
        sa.Column("is_current", sa.Boolean(), nullable=False),
        s(("location", 200)),
        s(("workplace_type", 10)),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("technologies", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        *_timestamps(),
        sa.CheckConstraint("NOT is_current OR end_year IS NULL", name="ck_applicant_experience_current_open"),
        sa.CheckConstraint("workplace_type IS NULL OR workplace_type IN ('remote', 'hybrid', 'onsite')",
                           name="ck_applicant_experience_workplace"),
    )
    op.create_index("ix_applicant_experience_profile", "applicant_experience", ["profile_id"])
    op.create_table(
        "applicant_skills",
        *_child(),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("category", sa.String(100), nullable=False),
        s(("proficiency", 20)),
        sa.Column("years_experience", sa.Integer(), nullable=True),
        *_timestamps(),
        sa.CheckConstraint("proficiency IS NULL OR proficiency IN ('beginner', 'intermediate', 'advanced', 'expert')",
                           name="ck_applicant_skills_proficiency"),
        sa.CheckConstraint("years_experience IS NULL OR years_experience BETWEEN 0 AND 70", name="ck_applicant_skills_years"),
    )
    op.create_index("uq_applicant_skills_name", "applicant_skills", ["profile_id", sa.text("lower(name)")], unique=True)


def downgrade() -> None:
    # Drops the applicant profile tables and their rows only; nothing else is touched.
    for table in ("applicant_skills", "applicant_experience", "applicant_education", "applicant_links", "applicant_profiles"):
        op.drop_table(table)
