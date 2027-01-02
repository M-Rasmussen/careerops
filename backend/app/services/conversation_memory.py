"""Hybrid conversational memory (Stage 3). The assistant proposes facts the applicant stated in their latest message;
deterministic checks decide what happens to each one. The model never decides what is saved:
- saved at once (`auto`): clear, additive, in the applicant's own words, attributed to one of their jobs/projects/
  education or general knowledge, no duplicate or conflict;
- corrections and withdrawals of a statement (Phase 3): saved at once only when `unambiguous` (the message says it
  isn't true, names that statement and no other, points to no other job/project/client, and isn't about this one
  résumé or job); a withdrawal also never when the message offers a replacement (that's a correction); else left to
  confirm. A correction may keep the old statement's own words and numbers (the unchanged part is already confirmed);
- left for the applicant to confirm in the conversation (pending, with the reason): other corrections, facts that
  conflict with a similar statement, uncertain wording, an unknown record or client group;
- dropped: duplicates, and anything with numbers or wording the applicant didn't say (never an AI assumption).
  Wording is compared after a narrow normalization (`_canon`: number words up to twenty and "1,200" as digits,
  hyphens as spaces, crude stems), so "two concurrent jobs" and "2 concurrent jobs" are the same fact.
Saved facts are profile_statements (source "conversation", the message quoted in source_detail): they outlive the
conversation and its application and reach every application at once. Undo retracts them (a correction: the old
statement comes back).

Projects the applicant describes are matched to My Profile's projects by name or repository link, else created (a
"project" proposal: its record id is chosen up front so the project's facts can point to it); only links, years and
technologies the applicant wrote are kept. A fact of a personal project with no clear project goes to the only project
of that message (or the only one it names); otherwise it waits with `needs_project`, and the applicant picks the
project once for the whole message (`resolve`). Everything of one message is one group (shown, confirmed and undone
together). Callers own the transaction."""

import re
import uuid
from datetime import UTC, datetime
from difflib import SequenceMatcher
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pydantic import ValidationError

from app.agent.assistant_chat import Fact, ProjectInfo, Withdrawal
from app.agent.revision_check import stem
from app.models import ApplicantExperience, ApplicantProject, ConversationMessage, ProfileProposal, ProfileStatement
from app.schemas import ApplicantProjectCreate
from app.services.applicant_profile import PROFILE_ID
from app.services import profile_statements
from app.services.applicant_profile import lock_profile

OWNERS = {"X": "experience", "P": "projects", "E": "education"}
STOPWORDS = frozenset("the and for with that this was were are have has had from into onto our their its about over "
                      "also using used use which who what when where while then than they them some more most very "
                      "just such each other through across".split())
UNSURE = re.compile(r"\b(if i|i could|i would|i might|i may have|maybe|perhaps|not sure|i think|i guess|probably|"
                    r"hypothetically|would have|could have|i plan|i want to|i hope)\b", re.I)
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
DUPLICATE, SIMILAR = 0.9, 0.6
# A denial ("I don't have experience with GraphQL") is never a fact to save; as a correction it takes the old one back.
DENIAL = re.compile(r"\b(did not|didn't|do not|don't|does not|doesn't|never|have not|haven't|has not|hasn't|"
                    r"was not|wasn't|no (?:\w+ ){0,2}experience|not (?:used|worked|confirmed))\b", re.IGNORECASE)
PERSONAL = re.compile(r"\b(personal|side|hobby) projects?\b", re.IGNORECASE)
# The applicant says a statement isn't true (anymore): needed before a correction or withdrawal is saved without asking.
# "Don't mention X" alone isn't enough: that may be about one résumé only.
TRUTH = re.compile(r"\b(wrong|incorrect|inaccurate|untrue|not (?:true|accurate|correct|right)|no longer|not anymore|"
                   r"outdated|obsolete|out of date|(?:was|were|has been|have been|got) (?:removed|dropped|deleted|"
                   r"taken out|replaced)|(?:doesn't|does not|don't|do not) exist|never (?:did|had|used|built)|mistake|"
                   r"correction)\b|, not \$?\d", re.IGNORECASE)
# About this one résumé / job, not about what's true: never changes My Profile without the applicant confirming.
SCOPE = re.compile(r"\b(this|the target|the current) (?:r[ée]sum[ée]|cv|job|role|position|posting|employer|version)\b|"
                   r"\b(?:not |ir)relevant\b|\b(?:in|not )appropriate\b|\bonly (?:on|for|from) this\b", re.IGNORECASE)
# The message gives a replacement ("it was GitLab CI, not GitHub Actions"): a correction, never a whole withdrawal.
REPLACES = re.compile(r"\b(instead|rather than|actually|should (?:be|say|read)|replaced (?:it )?with|changed (?:it )?to)\b|"
                      r",\s*not\b|\bnot\s+\w+(?:\s+\w+)?,\s*but\b|\b(?:part|rest) (?:is|was) (?:right|correct|true|accurate)\b|"
                      r"\bit (?:was|is)\s+(?!(?:removed|dropped|deleted|replaced|taken|never|not|no|wrong|incorrect|"
                      r"inaccurate|outdated|obsolete|untrue)\b)\w+", re.IGNORECASE)
NAMED = 0.5  # share of a statement's words the applicant's message must contain to name it
_NUMBER_WORDS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen twenty".split())}


class ProposalError(Exception):
    """A proposal that can't be confirmed, dismissed or undone in its state (409) or isn't found (404)."""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9][a-z0-9+#.\-]*[a-z0-9+#]|[a-z0-9]", text.casefold())
            if len(w) > 2 and w not in STOPWORDS}


def _canon(text: str) -> str:
    """Harmless differences of representation removed (for comparing the applicant's words with a proposed fact only):
    number words up to twenty as digits, thousands separators dropped ("1,200" = "1200"), hyphens as spaces."""
    text = re.sub(r"\b(\w+)\b", lambda m: _NUMBER_WORDS.get(m.group(1).casefold(), m.group(1)), text)
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    return re.sub(r"(?<=\w)-(?=\w)", " ", text)


def _terms(text: str) -> set[str]:
    return {stem(w) for w in _words(_canon(text))}


def unsure(text: str, message: str) -> bool:
    """Uncertainty in the sentences this fact comes from ("not sure how many" next to another fact doesn't count)."""
    words = _words(text)
    sentences = [x for x in re.split(r"(?<=[.!?])\s+|\n+", message) if x.strip()]
    source = [x for x in sentences if words and len(words & _words(x)) >= 0.5 * len(words)] or [message]
    return any(UNSURE.search(x) for x in source)


def _norm(text: str) -> str:
    return " ".join(re.findall(r"\w+", _canon(text).casefold()))


def assess(fact: Fact, message: str, refs: dict[str, Any], statements: list[dict[str, Any]],
           projects: dict[str, Any] | None = None, default_project: Any = None) -> dict[str, Any] | None:
    """What to do with one proposed fact: None = drop; else {action, auto, reason, payload}. Pure. `projects`: this
    message's project keys -> project record ids (existing or about to be created); `default_project`: the one project
    a fact of a personal project goes to when it names none."""
    text = " ".join(fact.text.split())
    corrected = refs.get(fact.corrects) if fact.corrects else None
    old = next((s for s in statements if corrected is not None and s["id"] == corrected), None)
    # Numbers and wording must come from the applicant's message (a correction may keep the corrected statement's own
    # unchanged words and numbers): the assistant's inferences are never facts.
    support = f"{message}\n{old['text']}" if old else message
    if any(n not in NUMBER.findall(_canon(support)) for n in NUMBER.findall(_canon(text))):
        return None
    words = _terms(text)
    if not words or len(words & _terms(support)) < 0.7 * len(words) or (old and not words & _terms(message)):
        return None
    reasons: list[str] = []
    owner: tuple[str, Any] | None = None
    projects = projects or {}
    if DENIAL.search(text) and not fact.corrects:
        return None  # "I haven't used X": never saved as experience or a skill
    # The fact's own words outrank the model's label: "in my personal projects" is project work, not a job.
    nature = "project" if fact.nature == "experience" and PERSONAL.search(text) else fact.nature
    fact = fact.model_copy(update={"nature": nature})
    if fact.about in projects:
        owner = ("projects", projects[fact.about])
    elif fact.about and fact.about[0] in OWNERS and fact.about in refs:
        owner = (OWNERS[fact.about[0]], refs[fact.about])
    elif fact.nature == "project" and default_project is not None:
        owner = ("projects", default_project)
    elif fact.about != "general" or fact.nature in ("experience", "project"):
        reasons.append("Which job or project is this part of?")
    expected = {"experience": "experience", "project": "projects"}.get(fact.nature)
    if expected and owner is not None and owner[0] != expected:
        reasons.append("Which job or project is this part of?")
    kind = "accomplishment" if expected and owner and owner[0] == expected else "learning"
    if kind == "learning" and owner and owner[0] != "education":
        owner = None  # familiarity / learning is general knowledge unless it's part of an education
    context = None
    if fact.client_or_context and owner and owner[0] == "experience":
        names = {s["context"]["name"].casefold(): s["context"]["name"]
                 for s in statements if s["context"] and s["owner"]["record_id"] == owner[1]}
        context = names.get(fact.client_or_context.strip().casefold())
        if context is None:
            reasons.append(f"“{fact.client_or_context}” isn't one of this job's client groups, so it would be saved "
                           "without one.")
    if unsure(text, message):
        reasons.append("You sounded unsure, so I didn't save it automatically.")
    same_owner = [s for s in statements if s["owner"]["record_id"] == (owner[1] if owner else None)]
    for s in statements:
        if _norm(s["text"]) == _norm(text):
            return None
    for s in same_owner:
        if corrected is not None and s["id"] == corrected:
            continue  # the statement being corrected is what it replaces, not a duplicate of it
        ratio = SequenceMatcher(None, _norm(s["text"]), _norm(text)).ratio()
        same_numbers = NUMBER.findall(_canon(s["text"])) == NUMBER.findall(_canon(text))
        if ratio >= DUPLICATE and same_numbers:
            return None
        if ratio >= SIMILAR and not same_numbers:  # "2 concurrent jobs" vs "4 concurrent jobs": a conflict, never dropped
            reasons.append(f"It differs from what's saved: “{s['text']}”.")
    if expected and owner is None:
        kind = "accomplishment"  # waits for the applicant to choose the job or project
    payload: dict[str, Any] = {"text": text, "kind": kind, "nature": fact.nature, "context": context,
                               "owner": [owner[0], str(owner[1])] if owner else None,
                               "technologies": mentioned(fact.technologies, message)}
    if expected and owner is None:
        payload["needs_record"] = expected
    action = "add"
    if fact.corrects:
        if old is None:
            reasons.append("It seems to correct something, but I couldn't tell what.")
        elif DENIAL.search(text):  # "I didn't use SQL at Example Bank": the old statement is taken back, nothing replaces it
            action = "correct"
            payload |= {"corrects": str(old["id"]), "old_text": old["text"], "retract": True}
            if not unambiguous(old, message, statements) or REPLACES.search(message):
                reasons.append(f"This removes “{old['text']}”.")
        else:
            action = "correct"
            payload |= {"corrects": str(old["id"]), "old_text": old["text"]}
            if not unambiguous(old, message, statements):
                reasons.append(f"This replaces “{old['text']}”.")
    elif fact.corrects is None and DENIAL.search(text):
        return None
    return {"action": action, "auto": not reasons, "reason": " ".join(dict.fromkeys(reasons))[:300] or None,
            "payload": payload}


def _share(text: str, message: str) -> float:
    words = _terms(text)
    return len(words & _terms(message)) / len(words) if words else 0.0


def _names(s: dict[str, Any]) -> set[str]:
    """The job/project and client group a statement belongs to, as the applicant would name them."""
    return {_norm(n) for n in ((s.get("owner") or {}).get("name"), (s.get("context") or {}).get("name")) if n and _norm(n)}


def unambiguous(old: dict[str, Any], message: str, statements: list[dict[str, Any]]) -> bool:
    """Whether a correction / withdrawal of `old` may be saved without asking: the message says something isn't true
    (`TRUTH`) and isn't about one résumé or job (`SCOPE`); it names `old` (≥ NAMED of its words); no other statement is
    named as well (≥ NAMED, or every word it matched in `old`), unless the message names `old`'s job/project/client and not the other's; and it names no other
    job/project/client instead of `old`'s. Deterministic: anything else waits for the applicant."""
    if TRUTH.search(message) is None or SCOPE.search(message) or _share(old["text"], message) < NAMED:
        return False
    said = f" {_norm(message)} "
    named = {n for s in statements for n in _names(s) if f" {n} " in said}  # whole words: "Data" isn't in "database"
    if named and not (_names(old) & named):
        return False  # the message points to another job, project or client
    hit = _terms(old["text"]) & _terms(message)  # what the message says about `old`
    rivals = [s for s in statements if s["id"] != old["id"]  # another statement it describes just as well
              and (_share(s["text"], message) >= NAMED or hit <= _terms(s["text"]) & _terms(message))]
    return all(_names(old) & named and not _names(s) & named for s in rivals)


def assess_withdrawal(item: Withdrawal, message: str, refs: dict[str, Any],
                      statements: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A statement the applicant says is no longer true, with nothing replacing it: taken back (retracted; Undo brings
    it back). None = drop: an unknown statement, or a message that never says anything isn't true (a request to leave
    something off one résumé is a résumé change, not a withdrawal). Saved at once only when the message clearly names
    it; otherwise it waits for the applicant to confirm. Pure."""
    target = refs.get(item.statement)
    old = next((s for s in statements if target is not None and s["id"] == target), None)
    if old is None or TRUTH.search(message) is None:
        return None
    if SCOPE.search(message) and not re.search(r"\b(no longer|not anymore|never|was removed|wrong|incorrect)\b",
                                               message, re.IGNORECASE):
        return None  # "not right for this job": about this résumé (a résumé change), not about what's true
    source, record_id = old["owner"].get("source"), old["owner"].get("record_id")
    owned = record_id is not None and source in ("experience", "projects", "education")
    payload = {"text": old["text"], "kind": old.get("kind", "accomplishment"),
               "nature": {"experience": "experience", "projects": "project"}.get(source, "learning"),
               "context": old["context"]["name"] if old.get("context") else None,
               "owner": [source, str(record_id)] if owned else None,
               "technologies": [], "corrects": str(old["id"]), "old_text": old["text"], "retract": True}
    clear = unambiguous(old, message, statements) and not REPLACES.search(message)
    return {"action": "correct", "auto": clear, "payload": payload,
            "reason": None if clear else f"Should this be removed from My Profile: “{old['text'][:200]}”?"}


def mentioned(names: list[str], text: str) -> list[str]:
    """The names the applicant actually wrote (case-insensitive, whole words), once each."""
    out: list[str] = []
    for name in (" ".join(n.split()) for n in names):
        if name and re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", text, re.I) and name.casefold() not in map(str.casefold, out):
            out.append(name)
    return out


def _url(value: str | None, text: str) -> str | None:
    return value.strip().rstrip("/.") if value and value.strip().rstrip("/.") in text else None


def _same_url(a: str | None, b: str | None) -> bool:
    return bool(a and b) and a.casefold().rstrip("/") == b.casefold().rstrip("/")  # type: ignore[union-attr]


def assess_project(item: ProjectInfo, message: str, known: str, refs: dict[str, Any],
                   existing: list[dict[str, Any]]) -> dict[str, Any] | None:
    """One project the applicant described: matched to My Profile by ref, name or repository link, else new. Keeps only
    what the applicant wrote (`known`: their messages in this conversation; links, years and technologies from it).
    None = drop (a name they never used). Pure."""
    name = " ".join(item.name.split())
    words = _words(name)
    if not words or len(words & _words(known)) < 0.6 * len(words):
        return None
    numbers = NUMBER.findall(known)
    fields: dict[str, Any] = {
        "role": item.role if item.role and len(_words(item.role) & _words(known)) >= 0.6 * len(_words(item.role) or {1}) else None,
        "start_year": item.start_year if item.start_year and str(item.start_year) in numbers else None,
        "end_year": item.end_year if item.end_year and str(item.end_year) in numbers else None,
        "is_ongoing": item.ongoing and not item.end_year,
        "repository_url": _url(item.repository_url, known), "demo_url": _url(item.demo_url, known),
        "url": _url(item.url, known), "technologies": mentioned(item.technologies, known),
    }
    fields["start_month"] = item.start_month if fields["start_year"] and item.start_month in range(1, 13) else None
    fields["end_month"] = item.end_month if fields["end_year"] and item.end_month in range(1, 13) else None
    match = None
    if item.ref and item.ref in refs:
        match = next((p for p in existing if p["id"] == str(refs[item.ref])), None)
    match = match or next((p for p in existing if _same_url(p.get("repository_url"), fields["repository_url"])), None)
    match = match or next((p for p in existing if SequenceMatcher(None, _norm(p["name"]), _norm(name)).ratio() >= 0.85), None)
    if match is None:
        values = {"name": name, **{k: v for k, v in fields.items() if v not in (None, [], False)}}
        for link in ("repository_url", "demo_url", "url"):  # a link the schema refuses is left out, never guessed
            try:
                ApplicantProjectCreate.model_validate({"name": name, link: values.get(link)})
            except ValidationError:
                values.pop(link, None)
        try:
            ApplicantProjectCreate.model_validate(values)
        except ValidationError:
            values = {"name": name, "technologies": fields["technologies"]}
        return {"record_id": str(uuid.uuid4()), "new": True, "auto": not UNSURE.search(message), "reason": None,
                "payload": {"name": name, "new": True, "record_id": None, "fields": values}}
    changes: dict[str, Any] = {}
    reasons: list[str] = []
    for link in ("repository_url", "demo_url", "url"):
        if fields[link] and not match.get(link):
            changes[link] = fields[link]
        elif fields[link] and not _same_url(fields[link], match.get(link)):
            reasons.append(f"The link differs from the saved one ({match.get(link)}).")
    have = {t.casefold() for t in match.get("technologies") or []}
    if added := [t for t in fields["technologies"] if t.casefold() not in have]:
        changes["technologies"] = added
    for f in ("start_year", "start_month", "end_year", "end_month", "role"):
        if fields[f] and not match.get(f):
            changes[f] = fields[f]
    return {"record_id": match["id"], "new": False, "auto": not reasons, "reason": " ".join(reasons) or None,
            "payload": {"name": match["name"], "new": False, "record_id": match["id"], "changes": changes}}


def _apply_project(session: Session, proposal: ProfileProposal) -> None:
    p = dict(proposal.payload)
    if p["new"]:
        row = ApplicantProject(id=uuid.UUID(p["planned_id"]), profile_id=PROFILE_ID,
                               position=(session.scalar(select(func.max(ApplicantProject.position))) or 0) + 1,
                               **ApplicantProjectCreate.model_validate(p["fields"]).model_dump(mode="json"))
        session.add(row)
        p["record_id"] = p["planned_id"]
    else:
        row = session.get(ApplicantProject, uuid.UUID(p["record_id"]))
        if row is None:
            raise profile_statements.StatementError("That project isn't in My Profile anymore.")
        before: dict[str, Any] = {}
        for field, value in p["changes"].items():
            before[field] = getattr(row, field)
            setattr(row, field, [*row.technologies, *value] if field == "technologies" else value)
        ApplicantProjectCreate.model_validate({f: getattr(row, f) for f in ApplicantProjectCreate.model_fields})
        p["before"] = before
    session.flush()
    proposal.payload, proposal.status = p, "accepted"


def _apply(session: Session, proposal: ProfileProposal, quote: str, application_id: uuid.UUID | None) -> None:
    if proposal.action == "project":
        return _apply_project(session, proposal)
    p = proposal.payload
    detail = {"conversation_id": str(proposal.conversation_id), "message_id": str(proposal.message_id),
              "application_id": str(application_id) if application_id else None, "proposal_id": str(proposal.id),
              "nature": p["nature"], "quote": quote[:2_000]}
    if proposal.action == "correct" and p.get("retract"):
        s = profile_statements.retract(session, uuid.UUID(p["corrects"]))
    elif proposal.action == "correct":
        s = profile_statements.supersede(session, uuid.UUID(p["corrects"]), p["text"], source="conversation",
                                         source_detail=detail)
    else:
        owner = (p["owner"][0], uuid.UUID(p["owner"][1])) if p["owner"] else None
        s = profile_statements.add(session, text=p["text"], source="conversation", owner=owner,
                                   context=p["context"], kind=p["kind"], source_detail=detail,
                                   technologies=p.get("technologies") or [])
    session.flush()
    proposal.statement_id, proposal.status = s.id, "accepted"


def capture(session: Session, *, conversation_id: uuid.UUID, message_id: uuid.UUID, message: str,
            application_id: uuid.UUID | None, facts: list[Fact], refs: dict[str, Any],
            statements: list[dict[str, Any]], projects: list[ProjectInfo] | None = None,
            existing_projects: list[dict[str, Any]] | None = None, known: str = "",
            withdraw: list[Withdrawal] | None = None) -> list[ProfileProposal]:
    """Records the proposals for one applicant message and saves the ones the checks allow. Takes the profile lock.
    `known`: the applicant's own messages in this conversation (for project names, links, years and technologies)."""
    lock_profile(session)
    existing = existing_projects or []
    known = f"{known}\n{message}"
    out: list[ProfileProposal] = []

    def record(action: str, decision: dict[str, Any], payload: dict[str, Any]) -> ProfileProposal:
        proposal = ProfileProposal(id=uuid.uuid4(), conversation_id=conversation_id, message_id=message_id,
                                   action=action, status="pending", auto=decision["auto"], payload=payload,
                                   reason=decision["reason"], created_at=datetime.now(UTC))
        session.add(proposal)
        out.append(proposal)
        return proposal

    keys: dict[str, Any] = {}  # project key -> record id (existing, or planned for a new project)
    pending_projects: dict[str, ProfileProposal] = {}  # record id -> its waiting project proposal
    for item in projects or []:
        decision = assess_project(item, message, known, refs, existing)
        if decision is None or decision["record_id"] in keys.values():
            continue
        keys[item.key] = decision["record_id"]
        payload = decision["payload"]
        if decision["new"]:
            payload["planned_id"] = decision["record_id"]
        elif not payload["changes"]:
            continue  # nothing new about a known project: its facts still go to it
        proposal = record("project", decision, payload)
        if decision["auto"]:
            try:
                with session.begin_nested():
                    _apply(session, proposal, message, application_id)
            except (profile_statements.StatementError, ValidationError):
                proposal.status, proposal.auto, proposal.reason = "pending", False, "It couldn't be saved automatically."
        if proposal.status == "pending":
            pending_projects[decision["record_id"]] = proposal
    named = [p["id"] for p in existing if _norm(p["name"]) and _norm(p["name"]) in _norm(message)]
    candidates = set(keys.values()) or set(named)
    default = next(iter(candidates)) if len(candidates) == 1 else None
    if not candidates:  # conversation context: the project the applicant mentioned last
        last = {p["id"]: _norm(known).rfind(_norm(p["name"])) for p in existing if _norm(p["name"])}
        last = {k: v for k, v in last.items() if v >= 0}
        default = max(last, key=last.__getitem__) if last else None
    for fact in facts:
        decision = assess(fact, message, refs, statements, keys, default)
        if decision is None:
            continue
        owner = decision["payload"]["owner"]
        waiting = pending_projects.get(owner[1]) if owner else None
        if waiting is not None:  # its project waits for the applicant: so does the fact
            decision["auto"] = False
            decision["reason"] = decision["reason"] or f"Part of the project “{waiting.payload['name']}”."
            decision["payload"]["project_proposal"] = str(waiting.id)
        proposal = record(decision["action"], decision, decision["payload"])
        if decision["auto"]:
            try:
                with session.begin_nested():
                    _apply(session, proposal, message, application_id)
            except profile_statements.StatementError:
                proposal.status, proposal.auto = "pending", False
                proposal.reason = "It couldn't be saved automatically."
        statements = [*statements, {"id": None, "text": decision["payload"]["text"], "context": None,
                                    "owner": {"record_id": uuid.UUID(owner[1]) if owner else None}}]
    handled = {p.payload.get("corrects") for p in out if p.action == "correct"}
    for item in withdraw or []:
        decision = assess_withdrawal(item, message, refs, statements)
        if decision is None or decision["payload"]["corrects"] in handled:
            continue
        handled.add(decision["payload"]["corrects"])
        proposal = record("correct", decision, decision["payload"])
        if decision["auto"]:
            try:
                with session.begin_nested():
                    _apply(session, proposal, message, application_id)
            except profile_statements.StatementError:
                proposal.status, proposal.auto = "pending", False
                proposal.reason = "It couldn't be saved automatically."
    return out


def for_conversation(session: Session, conversation_id: uuid.UUID) -> list[ProfileProposal]:
    return list(session.scalars(select(ProfileProposal).where(ProfileProposal.conversation_id == conversation_id)
                                .order_by(ProfileProposal.created_at, ProfileProposal.id)))


def _proposal(session: Session, conversation_id: uuid.UUID, proposal_id: uuid.UUID) -> ProfileProposal:
    p = session.get(ProfileProposal, proposal_id, with_for_update=True)
    if p is None or p.conversation_id != conversation_id:
        raise ProposalError("Not found", 404)
    return p


def confirm(session: Session, conversation_id: uuid.UUID, proposal_id: uuid.UUID,
            application_id: uuid.UUID | None) -> ProfileProposal:
    lock_profile(session)
    p = _proposal(session, conversation_id, proposal_id)
    if p.status != "pending":
        raise ProposalError("This has already been handled.")
    if needs_record(p):
        raise ProposalError("Choose the job or project these details belong to.", 422)
    quote = session.get(ConversationMessage, p.message_id).content  # type: ignore[union-attr]
    try:
        project = session.get(ProfileProposal, uuid.UUID(p.payload["project_proposal"])) \
            if p.payload.get("project_proposal") else None
        if project is not None and project.status == "pending":
            _apply(session, project, quote, application_id)  # a project's detail saves the project with it
        _apply(session, p, quote, application_id)
    except (profile_statements.StatementError, ValidationError) as exc:
        raise ProposalError(f"It can't be saved: {exc}") from None
    return p


def dismiss(session: Session, conversation_id: uuid.UUID, proposal_id: uuid.UUID) -> ProfileProposal:
    p = _proposal(session, conversation_id, proposal_id)
    if p.status != "pending":
        raise ProposalError("This has already been handled.")
    p.status = "dismissed"
    return p


def undo(session: Session, conversation_id: uuid.UUID, proposal_id: uuid.UUID) -> ProfileProposal:
    """Takes back a saved fact: an addition is retracted; a correction brings the earlier statement back."""
    lock_profile(session)
    p = _proposal(session, conversation_id, proposal_id)
    if p.status == "dismissed" and p.payload.get("application_only"):  # stop using it for this application
        p.status = "undone"
        return p
    if p.status == "accepted" and p.action == "project":
        for fact in session.scalars(select(ProfileProposal).where(  # its facts from the same message go with it
                ProfileProposal.message_id == p.message_id, ProfileProposal.status == "accepted",
                ProfileProposal.action != "project")):
            if fact.payload.get("owner") == ["projects", p.payload["record_id"]]:
                undo(session, conversation_id, fact.id)
        _undo_project(session, p)
        return p
    if p.status != "accepted" or p.statement_id is None:
        raise ProposalError("Only something that was saved can be undone.")
    statement = session.get(ProfileStatement, p.statement_id)
    if p.payload.get("retract"):  # the removed statement comes back
        if statement is None or statement.status != "retracted":
            raise ProposalError("This has since been changed in My Profile.")
        profile_statements.restore(session, statement.id)
        p.status = "undone"
        return p
    if statement is None or statement.status != "active":
        raise ProposalError("This has since been changed in My Profile.")
    if p.action == "correct":
        profile_statements.restore(session, uuid.UUID(p.payload["corrects"]))
    else:
        profile_statements.retract(session, statement.id)
    p.status = "undone"
    return p


def application_items(session: Session, application_id: uuid.UUID,
                      existing: dict[uuid.UUID, tuple[Any, ...]]) -> dict[uuid.UUID, list[Any]]:
    """Details the applicant confirmed for this application's résumé only, as evidence items of their job or project
    (in the order they were said): source "conversation:<proposal id>", under the job's client group when it still
    exists. Skipped: anything My Profile already says (exact text), records no longer in My Profile."""
    from app.agent.resume_facts import Item
    from app.models import Conversation, ProfileContext
    rows = session.scalars(select(ProfileProposal).join(Conversation, Conversation.id == ProfileProposal.conversation_id)
                           .where(Conversation.application_id == application_id, ProfileProposal.action == "add",
                                  ProfileProposal.status == "dismissed")
                           .order_by(ProfileProposal.created_at, ProfileProposal.id))
    out: dict[uuid.UUID, list[Any]] = {}
    for p in rows:
        payload = p.payload
        if not payload.get("application_only") or not payload.get("owner"):
            continue
        record_id = uuid.UUID(payload["owner"][1])
        if record_id not in existing:
            continue
        if any(_norm(getattr(i, "text", "")) == _norm(payload["text"]) for i in existing[record_id]):
            continue
        context = None
        if payload.get("context") and payload["owner"][0] == "experience":
            context = session.scalar(select(ProfileContext.id).where(
                ProfileContext.experience_id == record_id, ProfileContext.name == payload["context"],
                ProfileContext.active.is_(True)))
        out.setdefault(record_id, []).append(Item(p.id, "accomplishment", payload["text"], context,
                                                  tuple(payload.get("technologies") or ()), origin="conversation"))
    return out


def needs_record(p: ProfileProposal) -> str | None:
    """The job/project a waiting detail still needs ("experience" / "projects"); also for details recorded before
    projects were recognized (no owner, a job or project detail)."""
    if p.action != "add" or p.status != "pending":
        return None
    if p.payload.get("needs_record"):
        return p.payload["needs_record"]
    if p.payload.get("owner") is None and "needs_record" not in p.payload:
        return {"experience": "experience", "project": "projects"}.get(p.payload.get("nature", ""))
    return None


def _group(session: Session, conversation_id: uuid.UUID, message_id: uuid.UUID) -> list[ProfileProposal]:
    rows = list(session.scalars(select(ProfileProposal).where(ProfileProposal.conversation_id == conversation_id,
                                                              ProfileProposal.message_id == message_id)
                                .order_by(ProfileProposal.created_at, ProfileProposal.id).with_for_update()))
    if not rows:
        raise ProposalError("Not found", 404)
    return rows


def resolve(session: Session, conversation_id: uuid.UUID, message_id: uuid.UUID, application_id: uuid.UUID | None, *,
            project_id: uuid.UUID | None = None, new_project: str | None = None,
            experience_id: uuid.UUID | None = None, scope: str = "profile") -> list[ProfileProposal]:
    """Saves everything still waiting from one message, at once. Facts without a job or project go to the one the
    applicant chose: `experience_id` (one of My Profile's jobs), `project_id` (one of its projects) or a new project
    named `new_project`; projects are saved before their facts. The applicant's choice decides whether it's job or
    project work."""
    lock_profile(session)
    rows = _group(session, conversation_id, message_id)
    quote = session.get(ConversationMessage, message_id).content  # type: ignore[union-attr]
    pending = [p for p in rows if p.status == "pending"]
    needs = [p for p in pending if needs_record(p)]
    if sum(x is not None for x in (experience_id, project_id, new_project)) > 1:
        raise ProposalError("Choose one job or project.", 422)
    if needs and experience_id is not None:
        if session.get(ApplicantExperience, experience_id) is None:
            raise ProposalError("That job isn't in My Profile.", 404)
        for p in needs:
            p.payload = {**p.payload, "owner": ["experience", str(experience_id)], "needs_record": None,
                         "kind": "accomplishment", "nature": "experience", "context": None}
        needs = []
    if needs and project_id is None and not (new_project and new_project.strip()):
        raise ProposalError("Choose the job or project these details belong to.", 422)
    if scope == "application":
        # True, but not for My Profile: used by this application's résumés only. Nothing in My Profile changes, so
        # a new project or a correction (both change My Profile records) has to be saved there instead.
        if new_project or any(p.action != "add" for p in pending):
            raise ProposalError("This message adds a project or corrects My Profile: save it there, or choose Not now.",
                                422)
        if project_id is not None and session.get(ApplicantProject, project_id) is None:
            raise ProposalError("That project isn't in My Profile.", 404)
        for p in pending:
            owner = p.payload.get("owner") or (["projects", str(project_id)] if project_id else None)
            if owner is None:
                raise ProposalError("Choose the job or project these details belong to.", 422)
            p.payload = {**p.payload, "owner": owner, "needs_record": None, "kind": "accomplishment",
                         "application_only": True,
                         **({"nature": "project"} if owner[0] == "projects" else {})}
            p.status = "dismissed"  # not saved to My Profile (the flag says it's still true for this application)
        return rows
    if needs and project_id is None:  # a "new" name that's already a project in My Profile: that project
        wanted = _norm(new_project or "")
        project_id = next((r.id for r in session.scalars(select(ApplicantProject)) if _norm(r.name) == wanted), None)
    if needs:
        if project_id is None:
            planned = uuid.uuid4()
            name = " ".join(new_project.split())[:200]  # type: ignore[union-attr]
            created = ProfileProposal(id=uuid.uuid4(), conversation_id=conversation_id, message_id=message_id,
                                      action="project", status="pending", auto=False, reason=None,
                                      created_at=datetime.now(UTC),
                                      payload={"name": name, "new": True, "record_id": None, "planned_id": str(planned),
                                               "fields": {"name": name}})
            session.add(created)
            pending.insert(0, created)
            project_id = planned
        elif session.get(ApplicantProject, project_id) is None:
            raise ProposalError("That project isn't in My Profile.", 404)
        for p in needs:
            p.payload = {**p.payload, "owner": ["projects", str(project_id)], "needs_record": None,
                         "kind": "accomplishment", "nature": "project"}
    try:
        for p in sorted(pending, key=lambda p: p.action != "project"):
            _apply(session, p, quote, application_id)
    except (profile_statements.StatementError, ValidationError) as exc:
        raise ProposalError(f"It can't be saved: {exc}") from None
    return rows


def dismiss_group(session: Session, conversation_id: uuid.UUID, message_id: uuid.UUID) -> list[ProfileProposal]:
    rows = _group(session, conversation_id, message_id)
    for p in rows:
        if p.status == "pending":
            p.status = "dismissed"
    return rows


def undo_group(session: Session, conversation_id: uuid.UUID, message_id: uuid.UUID) -> list[ProfileProposal]:
    """Takes back everything saved from one message: its facts, then the projects it created (deleted only when
    nothing else was added to them since) or the details it added to existing projects."""
    lock_profile(session)
    rows = _group(session, conversation_id, message_id)
    for p in rows:
        if (p.status == "accepted" and p.action != "project") or (
                p.status == "dismissed" and p.payload.get("application_only")):
            undo(session, conversation_id, p.id)
    for p in rows:
        if p.status == "accepted" and p.action == "project":
            _undo_project(session, p)
    return rows


def _undo_project(session: Session, p: ProfileProposal) -> None:
    row = session.get(ApplicantProject, uuid.UUID(p.payload["record_id"]))
    if row is not None and p.payload["new"]:
        session.flush()
        if session.scalar(select(func.count()).select_from(ProfileStatement).where(
                ProfileStatement.project_id == row.id, ProfileStatement.status == "active")):
            raise ProposalError("The project has other details now: remove it in My Profile instead.")
        session.delete(row)
    elif row is not None:
        for field, value in (p.payload.get("before") or {}).items():
            setattr(row, field, value)
    p.status = "undone"
