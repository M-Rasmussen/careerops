"""Hybrid conversational memory (Stage 3). The assistant proposes facts the applicant stated in their latest message;
deterministic checks decide what happens to each one. The model never decides what is saved:
- saved at once (`auto`): clear, additive, in the applicant's own words, attributed to one of their jobs/projects/
  education or general knowledge, no duplicate or conflict;
- left for the applicant to confirm in the conversation (pending, with the reason): corrections of a statement,
  facts that conflict with a similar statement, uncertain wording, an unknown record or client group;
- dropped: duplicates, and anything with numbers or wording the applicant didn't say (never an AI assumption).
Saved facts are profile_statements (source "conversation", the message quoted in source_detail): they outlive the
conversation and its application and reach every application at once. Undo retracts them (a correction: the old
statement comes back). Callers own the transaction."""

import re
import uuid
from datetime import UTC, datetime
from difflib import SequenceMatcher
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.assistant_chat import Fact
from app.models import ProfileProposal, ProfileStatement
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


class ProposalError(Exception):
    """A proposal that can't be confirmed, dismissed or undone in its state (409) or isn't found (404)."""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9][a-z0-9+#.\-]*[a-z0-9+#]|[a-z0-9]", text.casefold())
            if len(w) > 2 and w not in STOPWORDS}


def _norm(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def assess(fact: Fact, message: str, refs: dict[str, Any], statements: list[dict[str, Any]]) -> dict[str, Any] | None:
    """What to do with one proposed fact: None = drop; else {action, auto, reason, payload}. Pure."""
    text = " ".join(fact.text.split())
    # Numbers and wording must come from the applicant's message: the assistant's inferences are never facts.
    if any(n not in NUMBER.findall(message) for n in NUMBER.findall(text)):
        return None
    words = _words(text)
    if not words or len(words & _words(message)) < 0.7 * len(words):
        return None
    reasons: list[str] = []
    owner: tuple[str, Any] | None = None
    if fact.about and fact.about[0] in OWNERS and fact.about in refs:
        owner = (OWNERS[fact.about[0]], refs[fact.about])
    elif fact.about != "general":
        reasons.append("It isn't clear which job or project this belongs to.")
    expected = {"experience": "experience", "project": "projects"}.get(fact.nature)
    if expected and (owner is None or owner[0] != expected):
        reasons.append("It isn't clear which job or project this belongs to.")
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
    if UNSURE.search(message):
        reasons.append("You sounded unsure, so I didn't save it automatically.")
    same_owner = [s for s in statements if s["owner"]["record_id"] == (owner[1] if owner else None)]
    for s in statements:
        if _norm(s["text"]) == _norm(text):
            return None
    for s in same_owner:
        ratio = SequenceMatcher(None, _norm(s["text"]), _norm(text)).ratio()
        if ratio >= DUPLICATE:
            return None
        if ratio >= SIMILAR and NUMBER.findall(s["text"]) != NUMBER.findall(text):
            reasons.append(f"It differs from what's saved: “{s['text']}”.")
    payload: dict[str, Any] = {"text": text, "kind": kind, "nature": fact.nature, "context": context,
                               "owner": [owner[0], str(owner[1])] if owner else None}
    action = "add"
    if fact.corrects:
        target = refs.get(fact.corrects)
        old = next((s for s in statements if s["id"] == target), None)
        if old is None:
            reasons.append("It seems to correct something, but I couldn't tell what.")
        else:
            action = "correct"
            payload |= {"corrects": str(old["id"]), "old_text": old["text"]}
            reasons.append(f"This replaces “{old['text']}”.")
    return {"action": action, "auto": not reasons, "reason": " ".join(dict.fromkeys(reasons))[:300] or None,
            "payload": payload}


def _apply(session: Session, proposal: ProfileProposal, quote: str, application_id: uuid.UUID | None) -> None:
    p = proposal.payload
    detail = {"conversation_id": str(proposal.conversation_id), "message_id": str(proposal.message_id),
              "application_id": str(application_id) if application_id else None, "proposal_id": str(proposal.id),
              "nature": p["nature"], "quote": quote[:2_000]}
    if proposal.action == "correct":
        s = profile_statements.supersede(session, uuid.UUID(p["corrects"]), p["text"], source="conversation",
                                         source_detail=detail)
    else:
        owner = (p["owner"][0], uuid.UUID(p["owner"][1])) if p["owner"] else None
        s = profile_statements.add(session, text=p["text"], source="conversation", owner=owner,
                                   context=p["context"], kind=p["kind"], source_detail=detail)
    session.flush()
    proposal.statement_id, proposal.status = s.id, "accepted"


def capture(session: Session, *, conversation_id: uuid.UUID, message_id: uuid.UUID, message: str,
            application_id: uuid.UUID | None, facts: list[Fact], refs: dict[str, Any],
            statements: list[dict[str, Any]]) -> list[ProfileProposal]:
    """Records the proposals for one applicant message and saves the ones the checks allow. Takes the profile lock."""
    lock_profile(session)
    out: list[ProfileProposal] = []
    for fact in facts:
        decision = assess(fact, message, refs, statements)
        if decision is None:
            continue
        proposal = ProfileProposal(id=uuid.uuid4(), conversation_id=conversation_id, message_id=message_id,
                                   action=decision["action"], status="pending", auto=decision["auto"],
                                   payload=decision["payload"], reason=decision["reason"], created_at=datetime.now(UTC))
        session.add(proposal)
        if decision["auto"]:
            try:
                with session.begin_nested():
                    _apply(session, proposal, message, application_id)
            except profile_statements.StatementError:
                proposal.status, proposal.auto = "pending", False
                proposal.reason = "It couldn't be saved automatically."
        out.append(proposal)
        statements = [*statements, {"id": None, "text": decision["payload"]["text"], "context": None,
                                    "owner": {"record_id": uuid.UUID(decision["payload"]["owner"][1])
                                              if decision["payload"]["owner"] else None}}]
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
    from app.models import ConversationMessage
    quote = session.get(ConversationMessage, p.message_id).content  # type: ignore[union-attr]
    try:
        _apply(session, p, quote, application_id)
    except profile_statements.StatementError as exc:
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
    if p.status != "accepted" or p.statement_id is None:
        raise ProposalError("Only something that was saved can be undone.")
    statement = session.get(ProfileStatement, p.statement_id)
    if statement is None or statement.status != "active":
        raise ProposalError("This has since been changed in My Profile.")
    if p.action == "correct":
        profile_statements.restore(session, uuid.UUID(p.payload["corrects"]))
    else:
        profile_statements.retract(session, statement.id)
    p.status = "undone"
    return p
