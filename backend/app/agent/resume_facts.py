"""Deterministic evidence for resume generation, built only from an application's applicant snapshot (never the live
My Profile). Pure functions: no database, no network, no logging. The snapshot is read, never changed.

Each employment record becomes X1, X2, ... and each project P1, P2, ... (in the user's order); each line of a
description becomes a numbered fact (X1.1, X1.2, ...), kept word for word. Bullet lines and prose sentences are
accomplishment claims; a short heading-like line ("Platform team:") is context: it can be cited alongside an
accomplishment but never supports a bullet on its own. Nothing substantive is discarded. Education is E1, E2, ...;
skills are referenced by name. Contact details and application answers are not evidence and are never included."""

import re
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

from app.schemas import ApplicantSnapshot
from app.services.resume import skills as skilldb
from app.services.technologies import AMBIGUOUS

FactKind = Literal["accomplishment", "context"]
BULLET = re.compile(r"^\s*(?:[-*•●▪◦‣–—]|\d{1,2}[.)])\s+")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@dataclass(frozen=True)
class Fact:
    id: str  # "X1.3" / "P2.1": record ref + line number
    record: str  # "X1" / "P2"
    kind: FactKind
    text: str  # the source line, bullet marker removed, otherwise verbatim


@dataclass(frozen=True)
class RecordEvidence:
    """An employment record (X) or a project (P). Identity fields are authoritative: they come from the snapshot and
    are never generated."""

    ref: str
    record_id: UUID
    name: str  # employer / project name
    title: str | None  # job title / project role or context
    dates: str  # "Mar 2021 – Present", "2019 – 2020", "" when not given
    location: str | None
    technologies: tuple[str, ...]  # listed on this record (attributable to it)
    facts: tuple[Fact, ...]

    @property
    def text(self) -> str:
        return "\n".join(f.text for f in self.facts)


@dataclass(frozen=True)
class EducationEvidence:
    ref: str
    record_id: UUID
    institution: str
    degree: str | None
    field_of_study: str | None
    dates: str


@dataclass(frozen=True)
class SkillEvidence:
    name: str
    category: str


@dataclass(frozen=True)
class ResumeEvidence:
    experience: tuple[RecordEvidence, ...]
    projects: tuple[RecordEvidence, ...]
    education: tuple[EducationEvidence, ...]
    skills: tuple[SkillEvidence, ...]
    facts: dict[str, Fact] = field(default_factory=dict)  # every fact by id

    def record(self, ref: str) -> RecordEvidence | None:
        return next((r for r in (*self.experience, *self.projects) if r.ref == ref), None)

    @property
    def vocabulary(self) -> tuple[str, ...]:
        """Technology names the applicant uses (skills and every record's list): checked in generated text even when
        the shared vocabulary would ignore them in prose ("Go", "Rust")."""
        names = [s.name for s in self.skills] + [t for r in (*self.experience, *self.projects) for t in r.technologies]
        return tuple(dict.fromkeys(n for n in names if n.strip()))


def _date(year: int | None, month: int | None) -> str | None:
    return None if year is None else (f"{MONTHS[month - 1]} {year}" if month else str(year))


def date_range(start_year: int | None, start_month: int | None, end_year: int | None, end_month: int | None,
               current: bool, current_label: str) -> str:
    start, end = _date(start_year, start_month), _date(end_year, end_month)
    if current and end is None:
        end = current_label
    if start and end:
        return f"{start} – {end}"
    return start or end or ""


def _is_context(line: str, is_bullet: bool, next_is_bullet: bool) -> bool:
    """A short heading introducing bullets ("Platform team:", "Key projects") - not a claim by itself. Conservative:
    any sentence, or a line not followed by bullets, stays an accomplishment."""
    if is_bullet:
        return False
    text = line.strip()
    if text.endswith(":"):
        return len(text) <= 60 and len(text.split()) <= 8
    return next_is_bullet and len(text) <= 40 and len(text.split()) <= 4 and not text.endswith(".") \
        and not any(c.isdigit() for c in text)


def split_facts(ref: str, description: str | None) -> tuple[Fact, ...]:
    lines = [ln for ln in (description or "").splitlines() if ln.strip()]
    bullets = [bool(BULLET.match(ln)) for ln in lines]
    facts = []
    for i, line in enumerate(lines):
        text = BULLET.sub("", line, count=1).strip()
        if not text:
            continue
        kind: FactKind = "context" if _is_context(text, bullets[i], i + 1 < len(lines) and bullets[i + 1]) else "accomplishment"
        facts.append(Fact(f"{ref}.{len(facts) + 1}", ref, kind, text))
    return tuple(facts)


def build_evidence(snapshot: ApplicantSnapshot) -> ResumeEvidence:
    """Works for schema_version 1 (no projects) and 2. Optional fields may be missing; nothing is inferred."""
    experience = tuple(
        RecordEvidence(
            ref=f"X{i}", record_id=r.id, name=r.employer, title=r.title,
            dates=date_range(r.start_year, r.start_month, r.end_year, r.end_month, r.is_current, "Present"),
            location=r.location, technologies=tuple(r.technologies), facts=split_facts(f"X{i}", r.description),
        )
        for i, r in enumerate(snapshot.experience, start=1)
    )
    projects = tuple(
        RecordEvidence(
            ref=f"P{i}", record_id=r.id, name=r.name, title=r.role,
            dates=date_range(r.start_year, r.start_month, r.end_year, r.end_month, r.is_ongoing, "Ongoing"),
            location=None, technologies=tuple(r.technologies), facts=split_facts(f"P{i}", r.description),
        )
        for i, r in enumerate(snapshot.projects, start=1)
    )
    education = tuple(
        EducationEvidence(ref=f"E{i}", record_id=r.id, institution=r.institution, degree=r.degree,
                          field_of_study=r.field_of_study,
                          dates=date_range(r.start_year, r.start_month, r.end_year, r.end_month, r.currently_attending,
                                           "Expected"))
        for i, r in enumerate(snapshot.education, start=1)
    )
    skills = tuple(SkillEvidence(s.name, s.category) for s in snapshot.skills)
    facts = {f.id: f for r in (*experience, *projects) for f in r.facts}
    return ResumeEvidence(experience, projects, education, skills, facts)


# --- Technology attribution ---


def canonical(name: str) -> str:
    return (skilldb.lookup(name) or name).strip().casefold()


def technologies_in(text: str, vocabulary: tuple[str, ...] = ()) -> set[str]:
    """Technologies named in text: the shared vocabulary (unambiguous names, aliases) plus the applicant's own names,
    whole-word. Short or ambiguous names ("Go", "R") must be written exactly as listed."""
    found = {canonical(n) for n in skilldb.find_in_text(text)}
    for name in vocabulary:
        exact = len(name) <= 2 or name in AMBIGUOUS
        if re.search(rf"(?<![\w+#.]){re.escape(name)}(?![\w+#])", text, 0 if exact else re.IGNORECASE):
            found.add(canonical(name))
    return found


def attributable(record: RecordEvidence, vocabulary: tuple[str, ...]) -> set[str]:
    """What a bullet about this record may name: its technologies list and what its own description mentions. Global
    skills don't count: knowing a skill doesn't show it was used at this employer or on this project."""
    return {canonical(t) for t in record.technologies} | technologies_in(record.text, vocabulary)


# --- Stored form (a draft keeps the exact evidence it was generated and checked against) ---


def evidence_to_json(ev: ResumeEvidence) -> dict[str, Any]:
    def record(r: RecordEvidence) -> dict[str, Any]:
        return {"ref": r.ref, "record_id": str(r.record_id), "name": r.name, "title": r.title, "dates": r.dates,
                "location": r.location, "technologies": list(r.technologies),
                "facts": [{"id": f.id, "kind": f.kind, "text": f.text} for f in r.facts]}

    return {
        "experience": [record(r) for r in ev.experience],
        "projects": [record(r) for r in ev.projects],
        "education": [{"ref": e.ref, "record_id": str(e.record_id), "institution": e.institution, "degree": e.degree,
                       "field_of_study": e.field_of_study, "dates": e.dates} for e in ev.education],
        "skills": [{"name": s.name, "category": s.category} for s in ev.skills],
    }


def evidence_from_json(data: dict[str, Any]) -> ResumeEvidence:
    def record(r: dict[str, Any]) -> RecordEvidence:
        return RecordEvidence(
            ref=r["ref"], record_id=UUID(r["record_id"]), name=r["name"], title=r["title"], dates=r["dates"],
            location=r["location"], technologies=tuple(r["technologies"]),
            facts=tuple(Fact(f["id"], r["ref"], f["kind"], f["text"]) for f in r["facts"]))

    experience = tuple(record(r) for r in data["experience"])
    projects = tuple(record(r) for r in data["projects"])
    education = tuple(EducationEvidence(e["ref"], UUID(e["record_id"]), e["institution"], e["degree"], e["field_of_study"],
                                        e["dates"]) for e in data["education"])
    skills = tuple(SkillEvidence(s["name"], s["category"]) for s in data["skills"])
    return ResumeEvidence(experience, projects, education, skills, {f.id: f for r in (*experience, *projects) for f in r.facts})
