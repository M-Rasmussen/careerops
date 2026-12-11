"""Detailed experience from "Requirements to Verify" (Stage 2D.7A, long-form since 2D.8A): the applicant's own account of
work they did, attached to an existing employment record (optionally one of its client/context headings) or project of
My Profile, stored whole in `applicant_evidence_entries` (never rewritten, never verified: provenance
`user_provided`). Deterministic, no model call. Saving also adds its statements (sentences) to the record as
professional statements (`profile_statements`, source "detailed_experience", end of the chosen group), which is what
resume generation and matching read; the entry keeps the text as written. Existing drafts keep the evidence they copied.

Concurrency without extra state: the preview returns a fingerprint of the record's description and entries
(`base_sha256`); saving needs it unchanged (else 409: review again). Every save carries an idempotency key, so a
repeated request returns the entry already saved and changes nothing."""

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.requirements import stem
from app.agent.resume_facts import Entry, ResumeEvidence, build_evidence, canonical, is_group_heading, split_facts, split_statements
from app.models import ApplicantEvidenceEntry, ApplicantExperience, ApplicantProject
from app.services.applicant_info import snapshot_from_profile
from app.services import profile_statements
from app.services.applicant_profile import PROFILE_ID, _ensure_profile, get_profile, lock_profile

MAX_BODY = 20_000
MAX_EXTRA = 5_000
MAX_ENTRIES_PER_RECORD = 30
Source = Literal["experience", "projects"]


def _text(limit: int, required: bool = False) -> Any:
    return Annotated[str, StringConstraints(min_length=1 if required else 0, max_length=limit)]


class EntryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Source
    record_id: uuid.UUID
    group: _text(200) | None = None  # a client/context heading of that employment record
    body: _text(MAX_BODY, required=True)  # "Describe your experience": kept exactly as written (line breaks included)
    technologies: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]] = \
        Field(default_factory=list, max_length=30)
    result: _text(MAX_EXTRA) | None = None
    context: _text(MAX_EXTRA) | None = None
    requirement: _text(300) | None = None  # metadata only (what prompted it); never evidence


class EntrySave(EntryInput):
    base_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    idempotency_key: uuid.UUID
    confirmed: Literal[True]  # the applicant confirmed it's accurate and their own work


class TargetError(Exception):
    """The record or heading doesn't exist (422)."""


class StaleRecordError(Exception):
    pass


@dataclass(frozen=True)
class Preview:
    record_name: str
    group: str | None
    statements: list[str]  # how resume generation and matching will read it (every word kept)
    issues: list[dict[str, str]]
    new_skills: list[str]  # technologies named that aren't in My Profile's skills (offered separately, never added)
    base_sha256: str

    @property
    def blocked(self) -> bool:
        return any(i["severity"] == "blocking" for i in self.issues)


def _clean(data: EntryInput) -> dict[str, Any]:
    """The values as stored: text kept as written (only trailing whitespace trimmed); empty optionals are None."""
    def opt(v: str | None) -> str | None:
        return v.rstrip() or None if v and v.strip() else None
    return {"body": data.body.rstrip(), "result": opt(data.result), "context": opt(data.context),
            "technologies": list(dict.fromkeys(" ".join(t.split()) for t in data.technologies)),
            "group_heading": data.group, "requirement": " ".join(data.requirement.split()) if data.requirement else None}


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold()).split())


def _stems(text: str) -> set[str]:
    return {stem(w) for w in _norm(text).split() if len(w) > 2}


def _similar(a: str, b: str) -> float:
    x, y = _stems(a), _stems(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def groups(description: str | None) -> list[str]:
    """The client/context group headings of an employment description, as written."""
    return [f.text for f in split_facts("X", description, grouped=True) if f.kind == "context" and is_group_heading(f.text)]


def record_groups(row: Any) -> list[str]:
    """A job's active client/context groups, in order."""
    return [c.name for c in sorted(row.contexts, key=lambda c: c.position) if c.active]


def _record(session: Session, source: Source, record_id: uuid.UUID, lock: bool = False) -> Any:
    model = ApplicantExperience if source == "experience" else ApplicantProject
    row = session.get(model, record_id, with_for_update=lock)
    if row is None:
        raise TargetError("Record not found")
    return row


def _entries_of(session: Session, source: Source, record_id: uuid.UUID) -> list[ApplicantEvidenceEntry]:
    column = ApplicantEvidenceEntry.experience_id if source == "experience" else ApplicantEvidenceEntry.project_id
    return list(session.scalars(select(ApplicantEvidenceEntry).where(column == record_id)
                                .order_by(ApplicantEvidenceEntry.created_at, ApplicantEvidenceEntry.id)))


def _fingerprint(row: Any, entries: list[ApplicantEvidenceEntry]) -> str:
    data = {"description": row.description or "", "entries": sorted(str(e.id) for e in entries)}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def preview(session: Session, data: EntryInput) -> Preview:
    row = _record(session, data.source, data.record_id)
    job = data.source == "experience"
    name = row.employer if job else row.name
    values = _clean(data)
    existing = _entries_of(session, data.source, data.record_id)
    issues: list[dict[str, str]] = []

    def issue(severity: str, code: str, message: str) -> None:
        issues.append({"severity": severity, "code": code, "message": message})

    known = record_groups(row) if job else []
    if data.group is not None and data.group not in known:
        raise TargetError("That client or context group isn't in this record any more. Reload and choose again.")
    body = values["body"]
    if not body.strip():
        issue("blocking", "empty", "Describe your experience.")
    if data.requirement:
        if _norm(body) in _norm(data.requirement) or _similar(body, data.requirement) >= 0.8:
            issue("blocking", "copies_requirement", "This repeats the job requirement. Describe what you did, in your "
                  "own words.")
        elif _similar(body, data.requirement) >= 0.6:
            issue("warning", "close_to_requirement", "This is very close to the job requirement's wording. Make sure it "
                  "describes what you actually did.")
    lines = [st.text for st in row.statements if st.status == "active"]
    if any(_norm(e.body) == _norm(body) for e in existing) or _norm(body) in {_norm(t) for t in lines}:
        issue("blocking", "duplicate", f"{name} already has this.")
    else:
        similar = next((e for e in existing if _similar(e.body, body) >= 0.7), None)
        if similar:
            issue("warning", "near_duplicate", f"Very similar to experience already added to {name} "
                  f"({similar.created_at:%b %d, %Y}).")
    if len(existing) >= MAX_ENTRIES_PER_RECORD:
        issue("blocking", "too_many", f"{name} already has {len(existing)} detailed entries. Combine some in My Profile "
              "first.")
    everything = "\n".join(filter(None, [body, values["result"], values["context"]]))
    for g in known:
        label = re.sub(r"^(client|customer|engagement|project|account)\s*[:\-–]\s*", "", g.rstrip(":"), flags=re.I).strip()
        if g != data.group and label and re.search(rf"(?<!\w){re.escape(label)}(?!\w)", everything, re.IGNORECASE):
            issue("warning", "other_group", f"This mentions {label}, but it will be saved under "
                  f"{data.group or 'no client/context group'}. Check the group.")
    current = row.is_current if job else row.is_ongoing
    end_year = row.end_year or (datetime.now(UTC).year if current else None)
    for year in sorted({int(y) for y in re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", everything)}):
        if (row.start_year and year < row.start_year) or (end_year and year > end_year):
            issue("warning", "outside_dates", f"This mentions {year}, outside the dates of {name}. Check the record or "
                  "the description.")
    have = {canonical(s.name) for s in get_profile(session).skills}
    statements = [*split_statements(body), *split_statements(values["result"]), *split_statements(values["context"])]
    return Preview(name, data.group, statements, issues, [t for t in values["technologies"] if canonical(t) not in have],
                   _fingerprint(row, existing))


def save(session: Session, data: EntrySave) -> tuple[bool, ApplicantEvidenceEntry]:
    """(created, entry), under the exclusive profile lock (the same one every My Profile write takes)."""
    lock_profile(session)
    again = session.scalar(select(ApplicantEvidenceEntry).where(ApplicantEvidenceEntry.idempotency_key == data.idempotency_key))
    if again is not None:
        return False, again
    row = _record(session, data.source, data.record_id, lock=True)
    if _fingerprint(row, _entries_of(session, data.source, data.record_id)) != data.base_sha256:
        raise StaleRecordError
    result = preview(session, data)
    if result.blocked:
        raise ValueError(next(i["message"] for i in result.issues if i["severity"] == "blocking"))
    _ensure_profile(session)
    entry = ApplicantEvidenceEntry(
        id=uuid.uuid4(), profile_id=PROFILE_ID, idempotency_key=data.idempotency_key,
        created_at=datetime.now(UTC),  # the order entries are read in (now() would tie within one transaction)
        experience_id=data.record_id if data.source == "experience" else None,
        project_id=data.record_id if data.source == "projects" else None, **_clean(data))
    session.add(entry)
    # The entry keeps what was written; its statements are the knowledge (end of the chosen group).
    for n, text in enumerate(result.statements, start=1):
        profile_statements.add(session, text=text, source="detailed_experience", owner=(data.source, data.record_id),
                               context=data.group, technologies=entry.technologies,
                               source_detail={"entry_id": str(entry.id), "part": n,
                                              **({"requirement": entry.requirement} if entry.requirement else {})})
    session.commit()
    session.refresh(entry)
    return True, entry


def entries(session: Session) -> tuple[Entry, ...]:
    """Every entry as written (oldest first). Evidence reads their statements instead (`profile_statements`)."""
    rows = session.scalars(select(ApplicantEvidenceEntry).order_by(ApplicantEvidenceEntry.created_at, ApplicantEvidenceEntry.id))
    return tuple(Entry(r.id, r.experience_id or r.project_id, r.group_heading, r.body, tuple(r.technologies), r.result,
                       r.context) for r in rows)


def current_evidence(session: Session, application_id: uuid.UUID | None = None) -> ResumeEvidence:
    """My Profile as evidence now (records, then their detailed entries), read under the shared profile lock so a
    concurrent profile write is wholly in or wholly out. The one source for resume generation and job matching.
    `application_id`: also that application's details the applicant confirmed for its résumé only (not My Profile),
    each after its own job's or project's statements; matching never passes one."""
    lock_profile(session, shared=True)
    items = profile_statements.evidence_items(session)
    if application_id is not None:
        from app.services.conversation_memory import application_items
        for record_id, extra in application_items(session, application_id, items).items():
            items[record_id] = (*items.get(record_id, ()), *extra)
    return build_evidence(snapshot_from_profile(get_profile(session)), items=items)


def entry_read(e: ApplicantEvidenceEntry) -> dict[str, Any]:
    return {"id": e.id, "source": "experience" if e.experience_id else "projects", "record_id": e.experience_id or e.project_id,
            "group": e.group_heading, "body": e.body, "technologies": e.technologies, "result": e.result,
            "context": e.context, "requirement": e.requirement, "provenance": e.provenance, "created_at": e.created_at}


def targets(session: Session) -> list[dict[str, Any]]:
    """My Profile's employment and project records, with each employment record's client/context groups."""
    p = get_profile(session)
    rows = {r.id: r for r in session.scalars(select(ApplicantExperience))}
    return [{"source": "experience", "id": r.id, "name": r.employer, "title": r.title, "groups": record_groups(rows[r.id])}
            for r in p.experience] + \
        [{"source": "projects", "id": r.id, "name": r.name, "title": r.role, "groups": []} for r in p.projects]
