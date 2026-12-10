"""Applicant profile persistence. Values are personal data: nothing here logs them, and nothing here sends them anywhere
(no AI provider, no employer site). The profile is independent of application drafts."""

import uuid
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import Base
from app.models import (
    ApplicantEducation, ApplicantExperience, ApplicantLink, ApplicantProfile, ApplicantProject, ApplicantSkill,
)
from app.schemas import (
    ApplicantEducationCreate, ApplicantEducationRead, ApplicantExperienceCreate, ApplicantExperienceRead,
    ApplicantLinkCreate, ApplicantLinkRead, ApplicantProfileRead, ApplicantProfileUpdate, ApplicantProjectCreate,
    ApplicantProjectRead, ApplicantSkillCreate, ApplicantSkillRead, ProfileCompleteness,
)

PROFILE_ID = 1  # single-user app (same convention as candidate_profiles)


class RecordNotFoundError(Exception):
    pass


class DuplicateRecordError(Exception):
    pass


@dataclass(frozen=True)
class Collection:
    model: type[Base]
    create: type[BaseModel]
    read: type[BaseModel]
    ordered: bool  # user-controlled order (position column)
    duplicate: str  # message when a unique constraint rejects a record (never echoes the value)

    def order_by(self) -> list[Any]:
        m: Any = self.model
        return [m.position, m.created_at, m.id] if self.ordered else [m.category, func.lower(m.name), m.id]


COLLECTIONS: dict[str, Collection] = {
    "links": Collection(ApplicantLink, ApplicantLinkCreate, ApplicantLinkRead, True,
                        "That link is already in your profile (only one LinkedIn and one GitHub profile are allowed)."),
    "education": Collection(ApplicantEducation, ApplicantEducationCreate, ApplicantEducationRead, True, "Duplicate record."),
    "experience": Collection(ApplicantExperience, ApplicantExperienceCreate, ApplicantExperienceRead, True, "Duplicate record."),
    "skills": Collection(ApplicantSkill, ApplicantSkillCreate, ApplicantSkillRead, False,
                         "That skill is already in your profile."),
    "projects": Collection(ApplicantProject, ApplicantProjectCreate, ApplicantProjectRead, True, "Duplicate record."),
}


def completeness(p: ApplicantProfileRead) -> ProfileCompleteness:
    """Deterministic: a section counts only when its core information is present. Informational only. Projects are
    optional (not everyone has them), so they don't count."""
    sections = {
        "contact": bool(p.first_name and p.last_name and p.email),
        "links": bool(p.links),
        "education": bool(p.education),
        "experience": bool(p.experience),
        "skills": bool(p.skills),
        "questions": p.work_authorized_us is not None and p.requires_sponsorship is not None,
    }
    return ProfileCompleteness(sections=sections, completed=sum(sections.values()), total=len(sections))


def list_records(session: Session, name: str) -> list[Any]:
    c = COLLECTIONS[name]
    return [c.read.model_validate(r) for r in session.scalars(select(c.model).order_by(*c.order_by()))]


def get_profile(session: Session) -> ApplicantProfileRead:
    """Never creates a row: an unsaved profile is returned empty."""
    row = session.get(ApplicantProfile, PROFILE_ID)
    profile = ApplicantProfileRead.model_validate(row) if row else ApplicantProfileRead()
    profile = profile.model_copy(update={name: list_records(session, name) for name in COLLECTIONS})
    return profile.model_copy(update={"completeness": completeness(profile)})


PROFILE_LOCK = 4_041_003  # pg advisory lock key: profile writes (exclusive) vs. a generation's capture (shared)


def lock_profile(session: Session, shared: bool = False) -> None:
    """Held until the caller's transaction ends. Every My Profile write takes it exclusively, and a resume generation
    takes it shared while it reads the profile, so a generation never captures half of a concurrent edit."""
    fn = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    session.execute(text(f"SELECT {fn}(:key)"), {"key": PROFILE_LOCK})


def _ensure_profile(session: Session) -> None:
    session.execute(insert(ApplicantProfile).values(id=PROFILE_ID).on_conflict_do_nothing(index_elements=["id"]))


def update_profile(session: Session, data: ApplicantProfileUpdate) -> ApplicantProfileRead:
    lock_profile(session)
    _ensure_profile(session)
    row = session.scalar(select(ApplicantProfile).where(ApplicantProfile.id == PROFILE_ID).with_for_update())
    for field, value in data.model_dump(exclude_unset=True).items():  # only declared fields (extra="forbid")
        setattr(row, field, value)
    session.commit()
    session.expire_all()
    return get_profile(session)


def _commit(session: Session, c: Collection) -> None:
    try:
        session.commit()
    except IntegrityError:
        # Inputs are validated first, so only the unique constraints can fail here.
        session.rollback()
        raise DuplicateRecordError(c.duplicate) from None


def create_record(session: Session, name: str, data: BaseModel) -> Any:
    c = COLLECTIONS[name]
    m: Any = c.model
    lock_profile(session)
    _ensure_profile(session)
    values = data.model_dump(mode="json")  # URLs as plain strings
    if c.ordered:
        values["position"] = (session.scalar(select(func.max(m.position))) or 0) + 1
    row = m(id=uuid.uuid4(), profile_id=PROFILE_ID, **values)
    session.add(row)
    _commit(session, c)
    session.refresh(row)
    return c.read.model_validate(row)


def _get(session: Session, c: Collection, record_id: uuid.UUID) -> Any:
    row = session.get(c.model, record_id)
    if row is None:
        raise RecordNotFoundError
    return row


def update_record(session: Session, name: str, record_id: uuid.UUID, patch: BaseModel) -> Any:
    """Merges the patch into the stored record and re-validates the whole record (raises pydantic ValidationError)."""
    c = COLLECTIONS[name]
    lock_profile(session)
    row = _get(session, c, record_id)
    merged = {f: getattr(row, f) for f in c.create.model_fields} | patch.model_dump(exclude_unset=True)
    data = c.create.model_validate(merged)
    for field, value in data.model_dump(mode="json").items():
        setattr(row, field, value)
    _commit(session, c)
    session.refresh(row)
    return c.read.model_validate(row)


def delete_record(session: Session, name: str, record_id: uuid.UUID) -> None:
    c = COLLECTIONS[name]
    lock_profile(session)
    session.delete(_get(session, c, record_id))
    session.commit()


def reorder(session: Session, name: str, ids: list[uuid.UUID]) -> list[Any]:
    """`ids` must list every record of the collection exactly once, in the new order."""
    c = COLLECTIONS[name]
    m: Any = c.model
    lock_profile(session)
    rows = {r.id: r for r in session.scalars(select(m).with_for_update())}
    if len(ids) != len(set(ids)) or set(ids) != set(rows):
        raise ValueError("ids must list every record exactly once")
    for position, record_id in enumerate(ids, start=1):
        rows[record_id].position = position
    session.commit()
    return list_records(session, name)


MAX_PREFERENCES = 4_000


def resume_preferences(session: Session) -> str:
    """The applicant's standing résumé-writing preferences ("" when none): sent with every résumé generation,
    revision and assistant reply, for every application."""
    return session.scalar(select(ApplicantProfile.resume_preferences).where(ApplicantProfile.id == PROFILE_ID)) or ""


def set_resume_preferences(session: Session, text_: str) -> str:
    """Replaces them (the applicant's own words, kept as written; surrounding whitespace dropped). Callers commit."""
    value = text_.strip()
    if len(value) > MAX_PREFERENCES:
        raise ValueError(f"Résumé preferences can be at most {MAX_PREFERENCES:,} characters.")
    lock_profile(session)
    _ensure_profile(session)
    row = session.scalar(select(ApplicantProfile).where(ApplicantProfile.id == PROFILE_ID).with_for_update())
    row.resume_preferences = value or None  # type: ignore[union-attr]
    return value
