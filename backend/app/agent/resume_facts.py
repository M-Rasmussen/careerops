"""Deterministic evidence for resume generation, built only from an application's applicant snapshot (never the live
My Profile). Pure functions: no database, no network, no logging. The snapshot is read, never changed.

Each employment record becomes X1, X2, ... and each project P1, P2, ... (in the user's order); each line of a
description becomes a numbered fact (X1.1, X1.2, ...), kept word for word. Bullet lines and prose sentences are
accomplishment claims; a short heading-like line ("Platform team:") is context: it can be cited alongside an
accomplishment but never supports a bullet on its own. Nothing substantive is discarded. Education is E1, E2, ...;
skills are referenced by name. Contact details and application answers are not evidence and are never included.

Stage 2D.5A adds structure for later composition, without changing any fact id, kind or text: an employment
accomplishment's `group` is the id of the nearest heading above it in the same record (a client or engagement heading
exactly as the applicant wrote it), records carry structured dates (`period`) for date ordering, and projects carry their
labelled links. The prompts' projections (`resume_draft._record_json`) don't include any of it."""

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
    group: str | None = None  # employment accomplishments: id of the heading (context fact) they fall under, if any
    # stable across snapshots: "statement:<id>" / "context:<id>" (My Profile statements), "entry:<entry id>:<n>" (a
    # detailed entry, in evidence stored before statements existed)
    source: str | None = None


@dataclass(frozen=True)
class Period:
    """A record's dates as entered (month None = not stated). `current`: a current job / ongoing project."""

    start: tuple[int, int | None] | None
    end: tuple[int, int | None] | None
    current: bool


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
    period: Period | None = None  # structured dates; None in evidence stored before 2D.5A
    links: tuple[tuple[str, str], ...] = ()  # projects: ("link" | "repository" | "demo", http(s) URL), as labelled
    # jobs: My Profile's employment type as entered ("Contract", "Full-time"); None when not given or in evidence stored
    # before Phase 2 (never inferred). Rendered by resume-render-v4 only; never sent to the writer.
    employment_type: str | None = None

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
    # resume-draft-v7: the applicant's original résumé (master résumé text, contact details removed) as the baseline;
    # "" when there is none or in evidence stored before v7.
    baseline: str = ""
    # resume-draft-v8: the applicant's standing résumé preferences, and statements they corrected or withdrew (no
    # longer true: never to reappear). Empty in evidence stored before v8.
    preferences: str = ""
    withdrawn: tuple[str, ...] = ()
    stated: tuple[str, ...] = ()  # the applicant's requests for this draft, verbatim (their own explicit statements)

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


# First words that make a short context line read as an accomplishment rather than a heading ("Led platform team").
ACTION_WORDS = frozenset(
    "led lead built build ran run wrote write won drove drive made make grew grow cut set own owned develop design "
    "implement create manage improve reduce increase deliver mentor migrate automate support maintain work".split())


def is_group_heading(text: str) -> bool:
    """A context line that may head a group of accomplishments (a client, engagement or team name). Stricter than
    `_is_context`: a short line without a trailing colon that starts like an action ("Led platform team",
    "Mentored interns") is not a group heading."""
    if text.endswith(":"):
        return True
    first = text.split()[0].casefold()
    return not (first in ACTION_WORDS or (len(first) > 3 and first.endswith("ed")))


def split_facts(ref: str, description: str | None, grouped: bool = False) -> tuple[Fact, ...]:
    """`grouped` (employment records): each accomplishment gets the id of the nearest group heading above it. A context
    line that isn't a group heading ends the current group, so nothing is attributed across an unclear boundary."""
    lines = [ln for ln in (description or "").splitlines() if ln.strip()]
    bullets = [bool(BULLET.match(ln)) for ln in lines]
    facts: list[Fact] = []
    group: str | None = None
    for i, line in enumerate(lines):
        text = BULLET.sub("", line, count=1).strip()
        if not text:
            continue
        fid = f"{ref}.{len(facts) + 1}"
        if _is_context(text, bullets[i], i + 1 < len(lines) and bullets[i + 1]):
            group = fid if grouped and is_group_heading(text) else None
            facts.append(Fact(fid, ref, "context", text))
        else:
            facts.append(Fact(fid, ref, "accomplishment", text, group))
    return tuple(facts)


@dataclass(frozen=True)
class Item:
    """One active line of a My Profile job or project, from its professional statements (`profile_statements`):
    a client/context group heading, a context line or an accomplishment, with its stable id."""

    id: UUID
    kind: Literal["heading", "context", "accomplishment"]
    text: str
    context_id: UUID | None = None  # accomplishments: their group (a heading item's id)
    technologies: tuple[str, ...] = ()  # named explicitly by the statement's source
    origin: str = "statement"  # the fact's source prefix: "conversation" = confirmed for one application only


def _item_facts(ref: str, items: tuple[Item, ...], grouped: bool) -> tuple[Fact, ...]:
    """Facts from statements: the same ids, kinds, texts and groups as `split_facts` gives for the description they
    render as, plus a stable `source` ("context:<id>" / "statement:<id>")."""
    facts: list[Fact] = []
    heads: dict[UUID, str] = {}
    for it in items:
        fid = f"{ref}.{len(facts) + 1}"
        if it.kind == "heading":
            heads[it.id] = fid
            facts.append(Fact(fid, ref, "context", it.text, None, f"context:{it.id}"))
        else:
            group = heads.get(it.context_id) if grouped and it.kind == "accomplishment" and it.context_id else None
            facts.append(Fact(fid, ref, "context" if it.kind == "context" else "accomplishment", it.text, group,
                              f"{it.origin}:{it.id}"))
    return tuple(facts)


@dataclass(frozen=True)
class Entry:
    """Detailed experience the applicant wrote for one record (Stage 2D.8A), in their own words. `record_id` is the My
    Profile record id (a snapshot record's `source_id`); `group` a heading line of that job's description, as written."""

    id: UUID
    record_id: UUID
    group: str | None
    body: str
    technologies: tuple[str, ...] = ()
    result: str | None = None
    context: str | None = None


_SENTENCE_END = re.compile(r"(?:(?<=[.!?])|(?<=[.!?][\"')\]]))\s+(?=[\"'(\[]?[A-Z0-9])")


def split_statements(text: str | None) -> list[str]:
    """Each line (bullet marker removed), split after sentence-ending punctuation before a capital or digit. Only the
    whitespace between statements is dropped: nothing is summarized, reworded or cut."""
    out: list[str] = []
    for line in (text or "").splitlines():
        line = BULLET.sub("", line, count=1).strip()
        if line:
            out += [p.strip() for p in _SENTENCE_END.split(line) if p.strip()]
    return out


def _entry_facts(ref: str, facts: tuple[Fact, ...], entries: list[Entry]) -> tuple[Fact, ...]:
    """The record's facts, then each entry's statements (body, result, context) as accomplishments under the entry's
    heading. An entry whose heading no longer exists in the description is ungrouped (never moved to another client)."""
    out = list(facts)
    heads = {f.text: f.id for f in reversed(facts) if f.kind == "context" and is_group_heading(f.text)}  # first wins
    for e in entries:
        group = heads.get(e.group) if e.group and ref.startswith("X") else None
        for n, text in enumerate([*split_statements(e.body), *split_statements(e.result), *split_statements(e.context)],
                                 start=1):
            out.append(Fact(f"{ref}.{len(out) + 1}", ref, "accomplishment", text, group, f"entry:{e.id}:{n}"))
    return tuple(out)


def _with_entry_technologies(names: list[str], entries: list[Entry]) -> tuple[str, ...]:
    out = list(names)
    for t in (t for e in entries for t in e.technologies):
        if t.casefold() not in {n.casefold() for n in out}:
            out.append(t)
    return tuple(out)


def _period(r: Any, current: bool) -> Period:
    def point(year: int | None, month: int | None) -> tuple[int, int | None] | None:
        return None if year is None else (year, month)
    return Period(point(r.start_year, r.start_month), point(r.end_year, r.end_month), current)


def _project_links(r: Any) -> tuple[tuple[str, str], ...]:
    return tuple((label, str(url)) for label, url in (("link", r.url), ("repository", getattr(r, "repository_url", None)),
                                                      ("demo", getattr(r, "demo_url", None))) if url)


def chronological(records: tuple[RecordEvidence, ...]) -> list[RecordEvidence]:
    """Newest first: current records (latest start first), then by end date (or start date when there's no end), then
    start date; a missing month counts as earlier in that year. Records without dates go last. Ties keep the
    applicant's order. Nothing is computed from the dates (no durations)."""
    def value(point: tuple[int, int | None] | None) -> int:
        return -1 if point is None else point[0] * 100 + (point[1] or 0)

    def key(item: tuple[int, RecordEvidence]) -> tuple[int, int, int, int]:
        index, r = item
        p = r.period
        if p is None or (p.start is None and p.end is None):
            return (2 if not (p and p.current) else 0, 0, 0, index)
        latest = p.start if p.current else (p.end or p.start)
        return (0 if p.current else 1, -value(latest), -value(p.start), index)

    return [r for _, r in sorted(enumerate(records), key=key)]


def build_evidence(snapshot: ApplicantSnapshot, entries: tuple[Entry, ...] = (),
                   items: dict[UUID, tuple[Item, ...]] | None = None) -> ResumeEvidence:
    """Works for schema_version 1 (no projects) and 2. Optional fields may be missing; nothing is inferred. `entries`
    (My Profile's detailed experience) attach to the record whose `source_id` they name; their technologies join that
    record's list (which only helps read ambiguous names, never supports a claim on its own). `items` (My Profile's
    statements by record id, the live profile) replace the snapshot's description text and entries: same facts, with
    stable sources; their explicit technologies join the record's list the same way."""
    def mine(r: Any) -> list[Entry]:
        return [e for e in entries if r.source_id is not None and e.record_id == r.source_id]

    def facts(ref: str, r: Any, grouped: bool) -> tuple[Fact, ...]:
        if items is not None:
            return _item_facts(ref, items.get(r.source_id, ()), grouped)
        return _entry_facts(ref, split_facts(ref, r.description, grouped=grouped), mine(r))

    def technologies(r: Any) -> tuple[str, ...]:
        if items is not None:
            out = list(r.technologies)
            for t in (t for it in items.get(r.source_id, ()) for t in it.technologies):
                if t.casefold() not in {n.casefold() for n in out}:
                    out.append(t)
            return tuple(out)
        return _with_entry_technologies(r.technologies, mine(r))

    experience = tuple(
        RecordEvidence(
            ref=f"X{i}", record_id=r.id, name=r.employer, title=r.title,
            dates=date_range(r.start_year, r.start_month, r.end_year, r.end_month, r.is_current, "Present"),
            location=r.location, technologies=technologies(r), facts=facts(f"X{i}", r, True),
            period=_period(r, r.is_current), employment_type=getattr(r, "employment_type", None) or None,
        )
        for i, r in enumerate(snapshot.experience, start=1)
    )
    projects = tuple(
        RecordEvidence(
            ref=f"P{i}", record_id=r.id, name=r.name, title=r.role,
            dates=date_range(r.start_year, r.start_month, r.end_year, r.end_month, r.is_ongoing, "Ongoing"),
            location=None, technologies=technologies(r), facts=facts(f"P{i}", r, False),
            period=_period(r, r.is_ongoing), links=_project_links(r),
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
        out = {"ref": r.ref, "record_id": str(r.record_id), "name": r.name, "title": r.title, "dates": r.dates,
               "location": r.location, "technologies": list(r.technologies),
               "facts": [{"id": f.id, "kind": f.kind, "text": f.text, **({"group": f.group} if f.group else {}),
                          **({"source": f.source} if f.source else {})} for f in r.facts]}
        if r.period is not None:
            out["period"] = {"start": r.period.start and list(r.period.start), "end": r.period.end and list(r.period.end),
                             "current": r.period.current}
        if r.links:
            out["links"] = [list(link) for link in r.links]
        if r.employment_type:
            out["employment_type"] = r.employment_type
        return out

    return {
        "experience": [record(r) for r in ev.experience],
        "projects": [record(r) for r in ev.projects],
        "education": [{"ref": e.ref, "record_id": str(e.record_id), "institution": e.institution, "degree": e.degree,
                       "field_of_study": e.field_of_study, "dates": e.dates} for e in ev.education],
        "skills": [{"name": s.name, "category": s.category} for s in ev.skills],
        **({"baseline_resume": ev.baseline} if ev.baseline else {}),
        **({"preferences": ev.preferences} if ev.preferences else {}),
        **({"withdrawn": list(ev.withdrawn)} if ev.withdrawn else {}),
        **({"stated_requests": list(ev.stated)} if ev.stated else {}),
    }


def evidence_from_json(data: dict[str, Any]) -> ResumeEvidence:
    def record(r: dict[str, Any]) -> RecordEvidence:
        p = r.get("period")  # absent in evidence stored before 2D.5A: read as unknown, never derived afterwards
        return RecordEvidence(
            ref=r["ref"], record_id=UUID(r["record_id"]), name=r["name"], title=r["title"], dates=r["dates"],
            location=r["location"], technologies=tuple(r["technologies"]),
            facts=tuple(Fact(f["id"], r["ref"], f["kind"], f["text"], f.get("group"), f.get("source")) for f in r["facts"]),
            period=p and Period(p["start"] and tuple(p["start"]), p["end"] and tuple(p["end"]), p["current"]),
            links=tuple(tuple(link) for link in r.get("links", ())), employment_type=r.get("employment_type"))

    experience = tuple(record(r) for r in data["experience"])
    projects = tuple(record(r) for r in data["projects"])
    education = tuple(EducationEvidence(e["ref"], UUID(e["record_id"]), e["institution"], e["degree"], e["field_of_study"],
                                        e["dates"]) for e in data["education"])
    skills = tuple(SkillEvidence(s["name"], s["category"]) for s in data["skills"])
    return ResumeEvidence(experience, projects, education, skills, {f.id: f for r in (*experience, *projects) for f in r.facts},
                          data.get("baseline_resume") or "", data.get("preferences") or "",
                          tuple(data.get("withdrawn") or ()), tuple(data.get("stated_requests") or ()))
