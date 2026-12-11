"""Professional knowledge as statements (Stage 1 of the career assistant): every accomplishment or context line of an
employment record or project, and things learned (education, general familiarity), is a `ProfileStatement` with a
stable id and provenance; a job's client/context groups are `ProfileContext`s. My Profile's description text is a view
of them (`render`), and text written to it becomes statement changes (`sync`), so there is one source.

History is never lost: a correction supersedes (the old statement stays, `superseded`), a removal retracts, and both can
be undone (`restore`). Callers own the transaction (nothing here commits); every change takes the profile lock first.
No model call, no network, no logging of statement text."""

import difflib
import re
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.resume_facts import Item, _is_context, is_group_heading, split_facts
from app.models import ApplicantEducation, ApplicantExperience, ApplicantProject, ProfileContext, ProfileStatement
from app.services.applicant_profile import PROFILE_ID, lock_profile
from app.services.resume import skills as skilldb

Record = ApplicantExperience | ApplicantProject
SIMILAR = 0.6  # character similarity at which an edited line is a correction of the line it replaced


class StatementError(ValueError):
    """An invalid change (unknown statement or context, wrong owner, empty or multi-line text)."""


# --- Text <-> statements ---


@dataclass(frozen=True)
class Parsed:
    kind: Literal["heading", "context", "accomplishment"]
    text: str
    heading: int | None = None  # accomplishments: index (in the parsed list) of the heading they fall under


def parse(description: str | None, grouped: bool) -> list[Parsed]:
    """The same reading as resume evidence (`resume_facts.split_facts`): one item per non-empty line, bullet marker
    removed; in a job (`grouped`), a context line that is a group heading becomes a client/context group."""
    out: list[Parsed] = []
    heading_of: dict[str, int] = {}
    for f in split_facts("R", description, grouped=grouped):
        if f.kind == "context" and grouped and is_group_heading(f.text):
            heading_of[f.id] = len(out)
            out.append(Parsed("heading", f.text))
        else:
            out.append(Parsed(f.kind, f.text, heading_of.get(f.group) if f.group else None))
    return out


def _active(record: Record) -> list[ProfileContext | ProfileStatement]:
    items = [*(c for c in record.contexts if c.active), *(s for s in record.statements if s.status == "active")]
    return sorted(items, key=lambda i: i.position)


def render_items(items: list[tuple[str, str]]) -> str | None:
    """(kind, text) in order -> description text that `parse` reads back as the same items: accomplishments as "- "
    bullets, context lines as they are, headings as written (with a colon added only when the heading wouldn't read as
    one otherwise, e.g. a group whose statements were all retracted)."""
    lines = []
    for i, (kind, text) in enumerate(items):
        if kind == "accomplishment":
            lines.append(f"- {text}")
        elif kind == "heading":
            followed = i + 1 < len(items) and items[i + 1][0] == "accomplishment"
            reads = text.endswith(":") or (followed and is_group_heading(text) and _is_context(text, False, True))
            lines.append(text if reads else f"{text}:")
        else:
            lines.append(text)
    return "\n".join(lines) or None


def render(record: Record) -> str | None:
    return render_items([("heading", i.name) if isinstance(i, ProfileContext) else (i.kind, i.text)
                         for i in _active(record)])


def _source(session: Session) -> str:
    return session.info.get("statement_source", "profile")


def _new_statement(record: Record, kind: str, text: str, source: str, **values: Any) -> ProfileStatement:
    s = ProfileStatement(id=uuid.uuid4(), profile_id=PROFILE_ID, kind=kind, text=text, status="active", source=source,
                         technologies=values.pop("technologies", []), source_detail=values.pop("source_detail", {}),
                         **values)
    record.statements.append(s)
    return s


def sync(session: Session, record: Record, description: str | None) -> None:
    """Make the record's active statements read as `description`. Lines matched in order (difflib) keep their statement
    and provenance; a changed line supersedes the one it replaced; a removed line is retracted; a new line is a new
    statement. Headings are matched by name; one that disappears is deactivated."""
    grouped = isinstance(record, ApplicantExperience)
    desired = parse(description, grouped)
    source = _source(session)

    contexts: dict[int, ProfileContext] = {}
    unused = [c for c in sorted(record.contexts, key=lambda c: c.position) if c.active] if grouped else []
    for i, p in enumerate(desired):
        if p.kind == "heading":
            match = next((c for c in unused if c.name == p.text), None)
            if match is not None:
                unused.remove(match)
            else:
                match = ProfileContext(id=uuid.uuid4(), profile_id=PROFILE_ID, name=p.text, active=True, source=source)
                record.contexts.append(match)
            contexts[i] = match
    for c in unused:
        c.active = False

    old = sorted((s for s in record.statements if s.status == "active"), key=lambda s: s.position)
    new = [(i, p) for i, p in enumerate(desired) if p.kind != "heading"]
    result: dict[int, ProfileStatement] = {}
    ops = difflib.SequenceMatcher(a=[s.text for s in old], b=[p.text for _, p in new], autojunk=False).get_opcodes()
    for tag, a1, a2, b1, b2 in ops:
        if tag == "equal":
            for k in range(a2 - a1):
                result[new[b1 + k][0]] = old[a1 + k]
            continue
        # A changed line corrects the line it replaced only when they're alike; otherwise one was removed, one added.
        pairs = {k for k in range(min(a2 - a1, b2 - b1))
                 if difflib.SequenceMatcher(a=old[a1 + k].text, b=new[b1 + k][1].text).ratio() >= SIMILAR}
        for k in range(a2 - a1):
            old[a1 + k].status = "superseded" if k in pairs else "retracted"
        for k in range(b2 - b1):
            i, p = new[b1 + k]
            prior = old[a1 + k] if k in pairs else None
            result[i] = _new_statement(record, p.kind, p.text, source, supersedes_id=prior and prior.id,
                                       technologies=list(prior.technologies) if prior else [])

    for position, (i, p) in enumerate(enumerate(desired), start=1):
        if p.kind == "heading":
            contexts[i].position = position
            continue
        s = result[i]
        s.kind, s.position = p.kind, position
        s.context = contexts.get(p.heading) if p.heading is not None else None


# --- Changes made one statement at a time (detailed experience now; conversation later) ---


def _renumber(record: Record) -> None:
    for position, item in enumerate(_active(record), start=1):
        item.position = position


def _owner(session: Session, source: str, record_id: uuid.UUID) -> Any:
    model = {"experience": ApplicantExperience, "projects": ApplicantProject, "education": ApplicantEducation}[source]
    row = session.get(model, record_id)
    if row is None:
        raise StatementError("Record not found")
    return row


def _clean_text(text: str) -> str:
    text = " ".join(text.split())
    if not text:
        raise StatementError("A statement needs some text.")
    return text


def add(session: Session, *, text: str, source: str, owner: tuple[str, uuid.UUID] | None = None,
        context: str | None = None, kind: str = "accomplishment", technologies: list[str] | None = None,
        source_detail: dict[str, Any] | None = None) -> ProfileStatement:
    """One new active statement. `owner` = ("experience" | "projects" | "education", record id); none = general
    learning. On a job, `context` names one of its client/context groups: the statement goes at the end of that group;
    an ungrouped one goes before the first group (so the description still reads it as ungrouped)."""
    lock_profile(session)
    text = _clean_text(text)
    values: dict[str, Any] = {"technologies": technologies or [], "source_detail": source_detail or {}}
    record = _owner(session, *owner) if owner else None
    if record is None or isinstance(record, ApplicantEducation):
        if kind == "context":
            raise StatementError("Only a job or project has context lines.")
        s = ProfileStatement(id=uuid.uuid4(), profile_id=PROFILE_ID, kind=kind, text=text, status="active",
                             source=source, education_id=record.id if record else None, position=0, **values)
        session.add(s)
        return s
    ctx = None
    if context is not None:
        ctx = next((c for c in record.contexts if c.active and c.name == context), None)
        if ctx is None or not isinstance(record, ApplicantExperience):
            raise StatementError("That client or context group isn't in this record.")
    items = _active(record)
    if ctx is not None:
        mine = [i for i in items if i is ctx or getattr(i, "context", None) is ctx]
        after = max(i.position for i in mine)
    else:
        first = next((i.position for i in items if isinstance(i, ProfileContext)), None)
        after = first - 1 if first is not None else max((i.position for i in items), default=0)
    for i in items:
        if i.position > after:
            i.position += 1
    s = _new_statement(record, kind, text, source, position=after + 1, **values)
    s.context = ctx
    return s


def _get(session: Session, statement_id: uuid.UUID) -> ProfileStatement:
    s = session.get(ProfileStatement, statement_id)
    if s is None:
        raise StatementError("Statement not found")
    return s


def _record_of(session: Session, s: ProfileStatement) -> Record | None:
    if s.experience_id:
        return session.get(ApplicantExperience, s.experience_id)
    return session.get(ApplicantProject, s.project_id) if s.project_id else None


def supersede(session: Session, statement_id: uuid.UUID, text: str, *, source: str,
              source_detail: dict[str, Any] | None = None) -> ProfileStatement:
    """A correction: a new statement in the old one's place (same owner, group, kind and position); the old one is kept
    as superseded."""
    lock_profile(session)
    old = _get(session, statement_id)
    if old.status != "active":
        raise StatementError("Only an active statement can be corrected.")
    text = _clean_text(text)
    old.status = "superseded"
    new = ProfileStatement(id=uuid.uuid4(), profile_id=PROFILE_ID, kind=old.kind, text=text, status="active",
                           source=source, supersedes_id=old.id, position=old.position,
                           technologies=list(old.technologies), source_detail=source_detail or {})
    record = _record_of(session, old)
    if record is None:
        new.education_id = old.education_id
        session.add(new)
    else:
        record.statements.append(new)
        new.context = old.context
    return new


def retract(session: Session, statement_id: uuid.UUID) -> ProfileStatement:
    lock_profile(session)
    s = _get(session, statement_id)
    if s.status != "active":
        raise StatementError("Only an active statement can be retracted.")
    s.status = "retracted"
    return s


def restore(session: Session, statement_id: uuid.UUID) -> ProfileStatement:
    """Undo: a retracted statement becomes active again (in its old place); a superseded one replaces the statement that
    superseded it (which is retracted), i.e. the correction is undone."""
    lock_profile(session)
    s = _get(session, statement_id)
    if s.status == "active":
        return s
    if s.status == "superseded":
        current, successor = s, None
        while successor is None and (later := session.scalar(
                select(ProfileStatement).where(ProfileStatement.supersedes_id == current.id))) is not None:
            successor, current = (later if later.status == "active" else None), later  # follow corrections of corrections
        if successor is not None:
            successor.status = "retracted"
            s.position = successor.position
    if s.context is not None and not s.context.active:
        s.context = None  # its group is gone: never attributed to another client
    s.status = "active"
    record = _record_of(session, s)
    if record is not None:
        session.flush()
        _renumber(record)
    return s


# --- Reading ---


def evidence_items(session: Session) -> dict[uuid.UUID, tuple[Item, ...]]:
    """Every job's and project's active items in order, for resume and matching evidence (keyed by record id)."""
    out: dict[uuid.UUID, tuple[Item, ...]] = {}
    for model in (ApplicantExperience, ApplicantProject):
        for record in session.scalars(select(model)):
            out[record.id] = tuple(
                Item(i.id, "heading", i.name) if isinstance(i, ProfileContext) else
                Item(i.id, i.kind, i.text, i.context_id, tuple(i.technologies))  # type: ignore[arg-type]
                for i in _active(record))
    return out


def shown_skills(text: str, technologies: list[str], vocabulary: list[str]) -> list[str]:
    """Technologies a statement names explicitly, then the ones its text shows (the shared vocabulary, and the
    applicant's own skill names as whole words), once each."""
    found = [*technologies, *skilldb.find_in_text(text)]
    found += [n for n in vocabulary if len(n) > 2 and re.search(rf"(?<![\w+#.]){re.escape(n)}(?![\w+#])", text, re.I)]
    seen: dict[str, str] = {}
    for name in found:
        seen.setdefault((skilldb.lookup(name) or name).casefold(), name)
    return list(seen.values())


def list_statements(session: Session, history: bool = False) -> list[dict[str, Any]]:
    """Every statement (active only unless `history`), with its owner, group and the skills it shows."""
    from app.services.applicant_profile import get_profile
    p = get_profile(session)
    names = {**{r.id: ("experience", r.employer) for r in p.experience}, **{r.id: ("projects", r.name) for r in p.projects},
             **{r.id: ("education", r.institution) for r in p.education}}
    vocabulary = [s.name for s in p.skills]
    q = select(ProfileStatement).order_by(ProfileStatement.experience_id, ProfileStatement.project_id,
                                          ProfileStatement.education_id, ProfileStatement.position,
                                          ProfileStatement.created_at)
    if not history:
        q = q.where(ProfileStatement.status == "active")
    out = []
    for s in session.scalars(q):
        record_id = s.experience_id or s.project_id or s.education_id
        kind, name = names.get(record_id, ("general", None)) if record_id else ("general", None)
        out.append({
            "id": s.id, "owner": {"source": kind, "record_id": record_id, "name": name},
            "context": {"id": s.context.id, "name": s.context.name} if s.context else None,
            "kind": s.kind, "text": s.text, "technologies": s.technologies,
            "skills": shown_skills(s.text, s.technologies, vocabulary), "status": s.status,
            "supersedes_id": s.supersedes_id, "source": s.source, "source_detail": s.source_detail,
            "created_at": s.created_at, "updated_at": s.updated_at})
    return out


def withdrawn_texts(session: Session, limit: int = 200) -> tuple[str, ...]:
    """What the applicant corrected (superseded) or removed (retracted) from My Profile and that no active statement
    still says (a line merely moved or re-saved isn't withdrawn): no longer true, so résumé writing must never state it
    again. Newest first, at most `limit`."""
    def norm(t: str) -> str:
        return " ".join(t.split()).casefold()

    active = {norm(t) for t in session.scalars(select(ProfileStatement.text).where(ProfileStatement.status == "active"))}
    rows = session.scalars(select(ProfileStatement.text).where(ProfileStatement.status.in_(("superseded", "retracted")))
                           .order_by(ProfileStatement.updated_at.desc()))
    return tuple(dict.fromkeys(t for t in rows if norm(t) not in active))[:limit]


def successors(session: Session) -> dict[str, str | None]:
    """For every statement that is no longer active, as evidence sources ("statement:<id>"): the active statement that
    now says it (following the chain of corrections), or None when it was withdrawn."""
    rows = session.execute(select(ProfileStatement.id, ProfileStatement.status, ProfileStatement.supersedes_id)).all()
    status = {r.id: r.status for r in rows}
    successor = {r.supersedes_id: r.id for r in rows if r.supersedes_id is not None}
    out: dict[str, str | None] = {}
    for sid, st in status.items():
        if st == "active":
            continue
        cur, seen = sid, set()
        while cur in successor and cur not in seen and status.get(cur) != "active":
            seen.add(cur)
            cur = successor[cur]
        out[f"statement:{sid}"] = f"statement:{cur}" if status.get(cur) == "active" else None
    return out
