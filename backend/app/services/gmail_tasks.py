"""Which stored messages are about the same task: completes earlier assessment requests when a confirmation arrives, and
marks a conversation repeated when a newer one asks for the same thing. Fixed rules, no AI, run after matching.

Same task only on strong evidence: the same stated posting id, the same linked job (when the conversation is about one
posting only), or, for a confirmation, the same Gmail conversation about one posting. Different stated ids or different
kinds of assessment are never the same task, and neither is sharing an employer, a sender or a Gmail conversation: Gmail
puts equal subjects from one sender together, even for two applications. A confirmation from the employer that names no
posting only leaves a hint (`completion_hint_at`); the request stays open."""
import json
import re
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import GmailMessage, GmailThread, GmailThreadLink
from app.services import encryption, gmail_matching, gmail_tracking

KINDS = re.compile(r"\b(coding|technical|cognitive|personality|behaviou?ral|video|take[- ]home|language|typing)\b", re.I)
REMINDER = re.compile(r"\b(?:re|fwd?|(?:\w+ )?reminder|action required|urgent|expir\w+ soon|last chance|don't forget)\b[:!\s-]*",
                      re.I)
ANOTHER = re.compile(r"\b(?:second|another|additional|next) (?:\w+ ){0,2}(?:assessment|test|challenge|exercise)\b", re.I)
TASK_CATEGORIES = ("assessment", "request", "interview", "offer")


def keys(content: dict[str, Any], refs: dict[str, list[str]], lookup: Callable[[str], str]) -> list[str]:
    """A message's readable task keys (keyed hashes, and the kinds of assessment it names)."""
    text = f"{content.get('subject') or ''}\n{content.get('body') or content.get('excerpt') or ''}"
    subject = gmail_matching.norm(REMINDER.sub(" ", str(content.get("subject") or "").replace("’", "'"))).strip()
    return sorted({"id:" + lookup(i) for i in refs["ids"]} | {"kind:" + k.lower() for k in KINDS.findall(text)}
                  | ({"subject:" + lookup(subject)} if subject else set()) | ({"another"} if ANOTHER.search(text) else set()))


def _of(m: Any, prefix: str) -> set[str]:
    return {k for k in m.task_keys if k.startswith(prefix)}


def _compatible(a: Any, b: Any) -> bool:
    return all(not x or not y or x & y for x, y in ((_of(a, p), _of(b, p)) for p in ("id:", "kind:")))


def settle(session: Session, sealer: encryption.Sealer | None, now: datetime) -> dict[str, int]:
    """Recomputes completed_by, repeated_by and completion_hint_at for every conversation, then the state of those that
    changed. The applicant's corrections and decisions are only read."""
    threads = {t.id: t for t in session.scalars(select(GmailThread).order_by(GmailThread.id).with_for_update()
                                                .execution_options(populate_existing=True))}
    received = defaultdict(list)
    for m in session.scalars(select(GmailMessage).where(GmailMessage.direction == "incoming").order_by(
            GmailMessage.internal_date, GmailMessage.gmail_id).execution_options(populate_existing=True)):
        received[m.thread_id].append(m)
    job = {link.thread_id: f"job:{link.job_id or link.discovered_job_id}" for link in session.scalars(
        select(GmailThreadLink).where(GmailThreadLink.status == "linked"))}
    one_posting = {t: len(set().union(*(_of(m, "id:") for m in ms))) <= 1 for t, ms in received.items()}

    def about(m: GmailMessage) -> set[str]:  # what identifies the application a message is about
        return _of(m, "id:") | ({job[m.thread_id]} if m.thread_id in job and one_posting[m.thread_id] else set())

    def category(m: GmailMessage) -> str | None:
        return m.manual_category or m.category
    asked = [m for ms in received.values() for m in ms if gmail_tracking._action(m) and category(m) in TASK_CATEGORIES]
    confirmations = sorted((m for ms in received.values() for m in ms if gmail_tracking.is_completion(m)),
                           key=lambda m: m.internal_date)
    changed: set[Any] = set()
    hints: dict[Any, datetime] = {}
    texts: dict[Any, str] = {}
    for m in asked:
        done = None
        if category(m) == "assessment":
            later = [c for c in confirmations if c.internal_date > m.internal_date and _compatible(m, c)]
            done = next((c for c in later if about(m) & about(c) or c.thread_id == m.thread_id and one_posting[m.thread_id]),
                        None)
            if done is None and later and (hint := next((c for c in later if _names(sealer, c, m, texts)), None)):
                hints[m.thread_id] = hint.internal_date
        if m.completed_by != (done.id if done else None):
            m.completed_by = done.id if done else None
            changed.add(m.thread_id)
    for ms in received.values():  # corrected since: no longer a request
        for m in ms:
            if m.completed_by and m not in asked:
                m.completed_by = None
                changed.add(m.thread_id)

    open_tasks: dict[Any, list[GmailMessage]] = defaultdict(list)
    for m in asked:
        if gmail_tracking._action(m) == "task" and m.completed_by is None:
            open_tasks[m.thread_id].append(m)

    def same(old: GmailMessage, new: GmailMessage) -> bool:
        return (new.internal_date > old.internal_date and category(old) == category(new) and _compatible(old, new)
                and bool(about(old) & about(new)) and "another" not in new.task_keys
                # one application can ask for several things: other requests also need the same subject
                and (category(old) == "assessment" and bool(_of(old, "id:") & _of(new, "id:"))
                     or bool(_of(old, "subject:") & _of(new, "subject:"))))
    for thread_id, thread in threads.items():
        mine = open_tasks.get(thread_id, [])
        newer = [t for t in open_tasks if mine and t != thread_id
                 and all(any(same(old, new) for new in open_tasks[t]) for old in mine)]
        latest = max(newer, key=lambda t: (open_tasks[t][-1].internal_date, str(t)), default=None)
        thread.repeated_by, thread.completion_hint_at = latest, hints.get(thread_id)
    session.flush()
    gmail_tracking.track(session, sorted(changed, key=str), now)
    return {"completed": sum(m.completed_by is not None for m in asked),
            "repeated": sum(t.repeated_by is not None for t in threads.values())}


def _names(sealer: encryption.Sealer | None, confirmation: GmailMessage, request: GmailMessage, texts: dict[Any, str]) -> bool:
    """Whether a confirmation names the employer whose address sent the request (or comes from that same domain)."""
    if sealer is None:
        return False

    def read(m: GmailMessage) -> dict[str, Any]:
        return gmail_tracking._read(sealer, m) or {}

    def domain(content: dict[str, Any]) -> str:
        host = str((content.get("from") or {}).get("address") or "").rsplit("@", 1)[-1]
        return "" if gmail_matching._generic(host) else ".".join(host.split(".")[-2:])
    employer = texts.setdefault(("domain", request.id), domain(read(request)))
    name = employer.split(".")[0]
    if confirmation.id not in texts:
        content = read(confirmation)
        texts[confirmation.id] = re.sub(r"[^a-z0-9]", "", json.dumps(
            [content.get("subject"), content.get("excerpt"), (content.get("from") or {}).get("name"), domain(content)]).lower())
    return len(name) >= 4 and re.sub(r"[^a-z0-9]", "", name) in texts[confirmation.id]
