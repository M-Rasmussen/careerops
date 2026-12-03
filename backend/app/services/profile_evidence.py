"""Stage 2D.7A: add one accomplishment, in the applicant's own words, to an existing employment or project record of My
Profile (from "Requirements to Verify"). Deterministic, no model call. The text is composed from the form's fields
without rewriting; nothing about it is verified: it's the applicant's own account (user-attested), like everything
else they type into My Profile. It becomes one bullet line of the record's description, inside the chosen client/
context group, and is written through `applicant_profile.update_record` (profile lock, validation).

Concurrency without a new table: the preview returns the SHA-256 of the record's description (`base_sha256`). Saving
needs the current description to still be that one (else 409: review again); a repeated save finds the exact line
already there and changes nothing (idempotent). Existing drafts never see the change:
their evidence was copied when they were generated."""

import hashlib
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy.orm import Session

from app.agent.requirements import stem
from app.agent.resume_facts import BULLET, Fact, canonical, is_group_heading, split_facts
from app.models import ApplicantExperience, ApplicantProject
from app.schemas import ApplicantExperienceUpdate, ApplicantProjectUpdate
from app.services import applicant_profile as profile
from app.services.applicant_profile import get_profile, lock_profile

MAX_TEXT = 300  # one resume line (the draft editor's limit for a bullet)
Source = Literal["experience", "projects"]
_Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_TEXT)]


class AccomplishmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Source
    record_id: uuid.UUID
    group: Annotated[str, StringConstraints(max_length=200)] | None = None  # a group heading of that employment record
    action: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TEXT)]  # what you did
    technologies: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]] = \
        Field(default_factory=list, max_length=15)
    result: _Text | None = None
    context: _Text | None = None
    requirement: Annotated[str, StringConstraints(max_length=300)] | None = None  # only to refuse copying it


class AccomplishmentSave(AccomplishmentInput):
    base_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    confirmed: Literal[True]  # the applicant confirmed the exact text is accurate


class TargetError(Exception):
    """The record or group doesn't exist (404 / 422)."""


class StaleRecordError(Exception):
    pass


@dataclass(frozen=True)
class Preview:
    text: str
    record_name: str
    group: str | None
    issues: list[dict[str, str]]
    new_skills: list[str]  # technologies named that aren't in My Profile's skills (offered separately, never added)
    base_sha256: str
    description: str | None  # the record's description after the insertion (None when blocked)

    @property
    def blocked(self) -> bool:
        return any(i["severity"] == "blocking" for i in self.issues)


def sha(description: str | None) -> str:
    return hashlib.sha256((description or "").encode()).hexdigest()


def _sentence(text: str | None) -> str:
    text = " ".join((text or "").split())
    return text if not text or text[-1] in ".!?" else text + "."


def compose(data: AccomplishmentInput) -> str:
    """The applicant's words, joined as sentences; nothing reworded, added or inferred."""
    techs = ", ".join(dict.fromkeys(" ".join(t.split()) for t in data.technologies))
    parts = [_sentence(data.action), _sentence(data.result), f"Technologies: {techs}." if techs else "", _sentence(data.context)]
    return " ".join(p for p in parts if p)


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold()).split())


def _stems(text: str) -> set[str]:
    return {stem(w) for w in _norm(text).split() if len(w) > 2}


def groups(description: str | None) -> list[str]:
    """The client/context group headings of an employment description, as written."""
    return [f.text for f in _heads(split_facts("X", description, grouped=True))]


def _heads(facts: tuple[Fact, ...]) -> list[Fact]:
    return [f for f in facts if f.kind == "context" and is_group_heading(f.text)]


def _lines(description: str | None) -> tuple[list[str], list[int]]:
    """All lines, and the index of the line behind each fact (the same lines `split_facts` reads)."""
    lines = (description or "").splitlines()
    return lines, [i for i, ln in enumerate(lines) if ln.strip() and BULLET.sub("", ln, count=1).strip()]


def insert(description: str | None, text: str, group: str | None, grouped: bool) -> str:
    """The description with `text` as a new bullet line: at the end of `group`, or (no group) after the ungrouped lines
    before the first group heading, or at the end. Uses the record's own bullet marker."""
    lines, at = _lines(description)
    facts = split_facts("X", description, grouped=grouped)
    marker = next((m.group(0).lstrip() for ln in reversed(lines) if (m := BULLET.match(ln))), "- ")
    new = f"{marker}{text}"
    heads = _heads(facts) if grouped else []
    if group is not None:
        index = next(i for i, f in enumerate(facts) if f in heads and f.text == group)
        members = [i for i, f in enumerate(facts) if f.group == facts[index].id]
        position = at[(members or [index])[-1]] + 1
    elif heads:
        position = at[facts.index(heads[0])]  # before the first heading: ungrouped
    else:
        position = len(lines)
    return "\n".join([*lines[:position], new, *lines[position:]])


def _reading(facts: tuple[Fact, ...]) -> list[tuple[str, str, str | None]]:
    by_id = {f.id: f.text for f in facts}
    return [(f.kind, f.text, by_id.get(f.group) if f.group else None) for f in facts]


def _record(session: Session, source: Source, record_id: uuid.UUID, lock: bool = False) -> Any:
    model = ApplicantExperience if source == "experience" else ApplicantProject
    row = session.get(model, record_id, with_for_update=lock)
    if row is None:
        raise TargetError("Record not found")
    return row


def preview(session: Session, data: AccomplishmentInput) -> Preview:
    row = _record(session, data.source, data.record_id)
    grouped = data.source == "experience"
    name = row.employer if grouped else row.name
    text = compose(data)
    issues: list[dict[str, str]] = []

    def issue(severity: str, code: str, message: str) -> None:
        issues.append({"severity": severity, "code": code, "message": message})

    before = split_facts("X", row.description, grouped=grouped)
    known = groups(row.description) if grouped else []
    if data.group is not None and data.group not in known:
        raise TargetError("That client or context group isn't in this record any more. Reload and choose again.")
    if len(text) > MAX_TEXT:
        issue("blocking", "too_long", f"This is {len(text)} characters; one resume line is at most {MAX_TEXT}. Shorten it.")
    if data.requirement and (_norm(data.requirement) in _norm(text) or _norm(text) in _norm(data.requirement)):
        issue("blocking", "copies_requirement", "This repeats the job requirement. Describe what you did, in your own words.")
    elif data.requirement:
        req, own = _stems(data.requirement), _stems(text)
        if own and len(req & own) / len(req | own) >= 0.7:
            issue("warning", "close_to_requirement", "This is very close to the job requirement's wording. Make sure it "
                  "describes what you actually did.")
    accomplishments = [f for f in before if f.kind == "accomplishment"]
    if any(_norm(f.text) == _norm(text) for f in accomplishments):
        issue("blocking", "duplicate", f"{name} already has this accomplishment.")
    else:
        own = _stems(text)
        for f in accomplishments:
            other = _stems(f.text)
            if own and other and len(own & other) / len(own | other) >= 0.7:
                issue("warning", "near_duplicate", f"Very similar to an existing accomplishment: \"{f.text}\"")
                break
    if grouped:
        for g in known:
            label = re.sub(r"^(client|customer|engagement|project|account)\s*[:\-–]\s*", "", g.rstrip(":"), flags=re.I).strip()
            if g != data.group and label and re.search(rf"(?<!\w){re.escape(label)}(?!\w)", text, re.IGNORECASE):
                issue("warning", "other_group", f"This mentions {label}, but it will be saved under "
                      f"{data.group or 'no client/context group'}. Check the group.")
    end_year = row.end_year or (datetime.now(UTC).year if (row.is_current if grouped else row.is_ongoing) else None)
    for year in sorted({int(y) for y in re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", text)}):
        if (row.start_year and year < row.start_year) or (end_year and year > end_year):
            issue("warning", "outside_dates", f"This mentions {year}, outside the dates of {name}. Check the record "
                  "or the example.")
    have = {canonical(sk.name) for sk in get_profile(session).skills}
    new_skills = [t for t in dict.fromkeys(" ".join(t.split()) for t in data.technologies) if canonical(t) not in have]

    description = None
    if not any(i["severity"] == "blocking" for i in issues):
        description = insert(row.description, text, data.group, grouped)
        after = split_facts("X", description, grouped=grouped)
        added = [f for f in after if f.text == text]
        rest = tuple(f for f in after if f is not added[-1]) if added else after
        if not added or added[-1].kind != "accomplishment" or _reading(rest) != _reading(before):
            issue("blocking", "structure", "Adding this line here would change how the record's other lines are read. "
                  "Add it from My Profile instead.")
            description = None
        elif grouped:
            head = {f.id: f.text for f in after}.get(added[-1].group or "")
            if head != data.group:
                issue("blocking", "structure", "This line wouldn't land in the chosen group. Add it from My Profile instead.")
                description = None
    return Preview(text, name, data.group, issues, new_skills, sha(row.description), description)


def save(session: Session, data: AccomplishmentSave) -> tuple[bool, Any]:
    """(saved, record), under the exclusive profile lock. The description must still be the one previewed; if it
    changed and already holds this exact accomplishment, it's a repeated save and nothing changes."""
    lock_profile(session)
    row = _record(session, data.source, data.record_id, lock=True)
    if sha(row.description) != data.base_sha256:
        text = compose(data)
        if any(f.text == text for f in split_facts("X", row.description)):
            return False, profile.COLLECTIONS[data.source].read.model_validate(row)
        raise StaleRecordError
    result = preview(session, data)
    if result.description is None:
        raise ValueError(next(i["message"] for i in result.issues if i["severity"] == "blocking"))
    update = (ApplicantExperienceUpdate if data.source == "experience" else ApplicantProjectUpdate)(
        description=result.description)
    return True, profile.update_record(session, data.source, data.record_id, update)


def targets(session: Session) -> list[dict[str, Any]]:
    """My Profile's employment and project records, with each employment record's client/context groups."""
    p = get_profile(session)
    return [{"source": "experience", "id": r.id, "name": r.employer, "title": r.title, "groups": groups(r.description)}
            for r in p.experience] + \
        [{"source": "projects", "id": r.id, "name": r.name, "title": r.role, "groups": []} for r in p.projects]
