"""Gmail sync: imports employment correspondence into encrypted rows, keeps a persistent checkpoint and recovers after
downtime, never looking back more than 30 days. What is kept is decided by services/gmail_content (fixed rules).

How a run decides what to read (checkpoint = history id + last_success_at, the start of the last complete sync):
- never synced: a time scan of the last 30 days (`initial`);
- checkpoint present: Gmail's change history since it (3 days offline = 3 days of changes);
- history expired (Gmail answers 404, usually after a week or more): a time scan from last_success_at minus a 1-day
  overlap (`expired`);
- last success more than 30 days ago: a scan of the last 30 days only, and a warning naming the uncovered dates.
A scan first reads the mailbox's current history id, so changes made during the scan are caught by history next time.

Guarantees:
- The checkpoint advances only after everything up to it is stored: a scan saves its page token after each complete
  page; history replays from the old id until a run completes. Replays never duplicate: a message is stored once (Gmail
  id unique) and examined-and-skipped ids are remembered without content (gmail_skipped, 35 days).
- One worker at a time: a lease on the state row, claimed with the row locked and renewed by every write. Pause,
  disconnect and delete bump `generation` under the same lock; every write re-checks generation, lease and `enabled`
  first, so a stopped worker stores nothing more (it stops at its next write).
- Read-only: only agent/gmail_api's GET requests. Attachments and links are never fetched; Trash, drafts and chats are
  never kept; Spam is kept when relevant and flagged. Messages older than 30 days are never imported; messages stored
  earlier are never removed by the limit.
- Failures (network, 5xx, rate limits, an ended authorization) keep the checkpoint and the scan position and retry
  with backoff (1 min doubling, at most 1 h, never sooner than Google asked); a different Gmail account than the one
  synced stops the sync.
- Phase 3 (services/gmail_tracking): every kept message is classified and its content minimized before it is stored;
  conversations are recomputed after every change and at the start of every run (interviews that have passed, rows
  not yet classified); retention runs when a run completes.
- Phase 4 (services/gmail_matching): posting references (job-posting URLs, stated requisition ids) are kept, encrypted,
  with the minimized content; matching, then the same-task rules (services/gmail_tasks), run when a run completes,
  before retention. When the rules change, stored messages are classified again from what was kept, never re-read."""
import json
import logging
import threading
import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.agent.gmail_api import GmailApiError, GmailClient, Stopped
from app.models import Company, GmailMessage, GmailSkipped, GmailSyncState, GmailThread
from app.services import encryption, gmail_content, gmail_matching, gmail_tasks, gmail_tracking
from app.services.gmail_account import GmailAccount, GmailError

log = logging.getLogger(__name__)

LOOKBACK = timedelta(days=30)  # hard maximum for the initial import and every recovery scan
OVERLAP = timedelta(days=1)
INTERVAL = timedelta(minutes=15)
LEASE = timedelta(minutes=10)
MAX_BACKOFF = timedelta(hours=1)
SKIPPED_RETENTION = timedelta(days=35)
PAGE = 500  # message ids per list page
CHUNK = 25  # messages stored per transaction
PROCESS = uuid.uuid4().hex  # this API process: a lease held by another process belongs to one that has gone
SKIP_LABELS = {"TRASH": "trash", "DRAFT": "draft", "CHAT": "chat"}


class Superseded(Exception):
    """The run's claim is no longer current (paused, disconnected, deleted, or another worker took over)."""


class AccountMismatch(Exception):
    pass


class NotReady(Exception):
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def read_state(session: Session) -> GmailSyncState:
    return session.get(GmailSyncState, 1) or GmailSyncState(id=1, enabled=False, generation=0, failures=0)


def lock_state(session: Session) -> GmailSyncState:
    session.execute(pg_insert(GmailSyncState).values(id=1).on_conflict_do_nothing(index_elements=["id"]))
    return session.execute(select(GmailSyncState).where(GmailSyncState.id == 1).with_for_update()
                           .execution_options(populate_existing=True)).scalar_one()


def _release(s: GmailSyncState) -> None:
    s.lease_owner = s.lease_until = None


# --- the applicant's actions (callers commit) ---

def start(session: Session, now: datetime) -> None:
    """Starts (or resumes) syncing: the first run imports the last 30 days."""
    s = lock_state(session)
    s.enabled, s.requested_at, s.retry_at, s.failures, s.last_error = True, now, None, 0, None


def request_sync(session: Session, now: datetime) -> None:
    s = lock_state(session)
    if not s.enabled:
        raise NotReady("Start the Gmail import first.")
    s.requested_at, s.retry_at = now, None


def pause(session: Session) -> None:
    s = lock_state(session)
    s.enabled = False
    s.generation += 1
    _release(s)


def dismiss_warning(session: Session) -> None:
    lock_state(session).warning = None


def stop(session: Session, *, delete_data: bool) -> None:
    """Disconnect: a running worker can't write any more. With delete_data, every Gmail record and the sync state go
    (the connection generation keeps counting); applications, jobs and documents are untouched."""
    s = lock_state(session)
    s.generation += 1
    _release(s)
    if delete_data:
        session.execute(delete(GmailMessage))
        session.execute(delete(GmailThread))
        session.execute(delete(GmailSkipped))
        for name in ("account_hash", "history_id", "last_success_at", "last_attempt_at", "requested_at", "next_run_at",
                     "scan", "progress", "retry_at", "last_error", "warning"):
            setattr(s, name, None)
        s.enabled, s.failures = False, 0


# --- status ---

def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def status(session: Session, now: datetime) -> dict[str, Any]:
    s = read_state(session)
    m = GmailMessage
    total, incoming, outgoing, spam = session.execute(select(
        func.count(), func.count().filter(m.direction == "incoming"), func.count().filter(m.direction == "outgoing"),
        func.count().filter(m.in_spam))).one()
    skipped = dict(session.execute(select(GmailSkipped.reason, func.count()).group_by(GmailSkipped.reason)).all())
    scan = s.scan
    return {
        "enabled": bool(s.enabled),
        "running": bool(s.lease_owner and s.lease_until and s.lease_until > now),
        "requested": s.requested_at is not None,  # Start import / Sync now waiting for the worker
        "initial_import_done": s.last_success_at is not None,
        "last_success_at": _iso(s.last_success_at), "last_attempt_at": _iso(s.last_attempt_at),
        "next_run_at": _iso(s.next_run_at), "retry_at": _iso(s.retry_at), "last_error": s.last_error,
        "warning": s.warning,
        "scan": {"reason": scan["reason"], "after": datetime.fromtimestamp(scan["after"], timezone.utc).isoformat()}
        if scan else None,
        "progress": s.progress,
        "counts": {"threads": session.scalar(select(func.count()).select_from(GmailThread)), "messages": total,
                   "incoming": incoming, "outgoing": outgoing, "spam": spam},
        "skipped": {"digest": skipped.get("digest", 0), "unrelated": skipped.get("unrelated", 0)},
        "interval_minutes": int(INTERVAL.total_seconds() // 60), "lookback_days": LOOKBACK.days,
    }


# --- claiming ---

@dataclass(frozen=True)
class Claim:
    owner: str
    generation: int


def _leased_here(s: GmailSyncState, now: datetime) -> bool:
    return bool(s.lease_owner and s.lease_until and s.lease_until > now and s.lease_owner.startswith(PROCESS))


def due(s: GmailSyncState, now: datetime) -> bool:
    if not s.enabled or _leased_here(s, now) or (s.retry_at and s.retry_at > now):
        return False
    return bool(s.requested_at or s.scan or s.next_run_at is None or s.next_run_at <= now)


def claim(factory: Callable[[], Session], now: datetime, owner: str) -> Claim | None:
    """Takes the lease when a run is due (row locked: never two runs). A lease left by another process is taken over;
    that process's worker, if it still exists, fails its next write."""
    with factory() as session:
        s = lock_state(session)
        if not due(s, now):
            session.rollback()
            return None
        s.lease_owner, s.lease_until = owner, now + LEASE
        s.last_attempt_at, s.requested_at = now, None
        s.progress = {"started_at": now.isoformat(), "outcome": "running"}
        result = Claim(owner, s.generation)
        session.commit()
        return result


def run_next(factory: Callable[[], Session], account: GmailAccount, *, client: GmailClient | None = None,
             owner: str | None = None, clock: Callable[[], datetime] = utcnow) -> str | None:
    """One run if one is due: 'done', 'failed', 'superseded', or None when nothing was due."""
    owner = owner or f"{PROCESS}:{threading.current_thread().name}"
    c = claim(factory, clock(), owner)
    if c is None:
        return None
    run = _Run(factory, account, c, client or GmailClient(account.opener, account.access_token), clock)
    try:
        run.execute()
    except (Superseded, Stopped):
        return "superseded"
    except Exception as exc:  # noqa: BLE001 - every failure keeps the checkpoint and is retried with backoff
        try:
            run.fail(exc)
        except Superseded:
            return "superseded"
        return "failed"
    return "done"


def _ms(value: Any) -> datetime:
    return datetime.fromtimestamp(int(value) / 1000, timezone.utc)


def _chunks(items: list[Any], size: int) -> Iterator[list[Any]]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


class _Run:
    def __init__(self, factory: Callable[[], Session], account: GmailAccount, c: Claim, client: GmailClient,
                 clock: Callable[[], datetime]) -> None:
        self.factory, self.account, self.claim, self.client, self.clock = factory, account, c, client, clock
        self.counts: Counter[str] = Counter()
        self.done: set[str] = set()  # ids stored or skipped during this run
        self.sealer = account.data_sealer()
        self.floor = clock() - LOOKBACK
        client.alive = self._alive  # a request waiting out a rate limit gives up once the claim is gone

    def _alive(self) -> bool:
        with self.factory() as session:
            s = read_state(session)
            return s.generation == self.claim.generation and s.lease_owner == self.claim.owner and bool(s.enabled)

    @contextmanager
    def write(self) -> Iterator[tuple[Session, GmailSyncState]]:
        """A transaction that writes only while this run's claim is current (generation, lease, enabled)."""
        with self.factory() as session:
            s = lock_state(session)
            if s.generation != self.claim.generation or s.lease_owner != self.claim.owner or not s.enabled:
                session.rollback()
                raise Superseded()
            s.lease_until = self.clock() + LEASE
            yield session, s
            session.commit()

    def _progress(self, s: GmailSyncState, **extra: Any) -> None:
        s.progress = {**(s.progress or {}), **self.counts, "throttled": self.client.throttled, **extra}

    # --- the run ---

    def execute(self) -> None:
        profile = self.client.profile()
        address = str(profile.get("emailAddress") or "").strip().lower()
        current = str(profile.get("historyId") or "")
        if not address or not current:
            raise GmailApiError("Gmail's profile was incomplete.")
        account_hash = self.account.lookup(address)
        now = self.clock()
        with self.write() as (session, s):
            if s.account_hash and s.account_hash != account_hash:
                raise AccountMismatch()
            s.account_hash = account_hash
        self._reclassify()  # after the account check: it may read stored messages again
        with self.write() as (session, s):
            scan, history_id, last_success = s.scan, s.history_id, s.last_success_at
            domains = {d.lower().removeprefix("www.") for d in session.scalars(
                select(Company.domain).where(Company.domain.is_not(None)))}
            known = set(session.scalars(select(func.unnest(GmailMessage.party_hashes)).distinct()))
            self.threads = set(session.scalars(select(GmailThread.gmail_thread_id)))
        self.ctx = gmail_content.Context(account=address, lookup=self.account.lookup, known=known,
                                         employer_domains=domains)
        if scan:
            self._scan(scan)
        elif history_id is None or last_success is None:
            after = self.floor if last_success is None else max(last_success - OVERLAP, self.floor)
            self._begin(now, current, after, "initial" if last_success is None else "recovery", last_success)
        elif current == history_id:  # nothing changed in the mailbox since the checkpoint
            self._finish(history_id, now)
        elif last_success < self.floor:
            self._begin(now, current, self.floor, "recovery", last_success)
        else:
            try:
                self._history(history_id, now)
            except GmailApiError as exc:
                if not exc.not_found:
                    raise
                self._begin(now, current, max(last_success - OVERLAP, self.floor), "expired", last_success)

    def _begin(self, now: datetime, history_id: str, after: datetime, reason: str, last_success: datetime | None) -> None:
        scan = {"after": int(after.timestamp()), "page_token": None, "history_id": history_id,
                "started_at": now.isoformat(), "reason": reason}
        with self.write() as (_, s):
            s.scan = scan
            if last_success is not None and last_success < self.floor:  # more than 30 days offline
                s.warning = {"from": last_success.isoformat(), "to": self.floor.isoformat()}
            self._progress(s, mode=reason)
        self._scan(scan)

    def _scan(self, scan: dict[str, Any]) -> None:
        query = f"after:{scan['after']} -in:trash -in:chats -in:drafts"
        token = scan.get("page_token")
        while True:
            try:
                ids, following = self.client.list_messages(query, token, PAGE)
            except GmailApiError as exc:
                if not (token and exc.status == 400):
                    raise
                token = None  # an unusable page token: rescan from the start (stored and skipped ids cost nothing)
                continue
            self._examine(ids)
            with self.write() as (_, s):
                s.scan = {**scan, "page_token": following}
                self._progress(s, mode=scan["reason"])
            if not following:
                break
            token = following
        self._finish(scan["history_id"], datetime.fromisoformat(scan["started_at"]))

    def _history(self, start: str, started: datetime) -> None:
        token, latest = None, start
        while True:
            body = self.client.history(start, token)
            latest = str(body.get("historyId") or latest)
            added: list[str] = []
            changes: dict[str, list[str]] = {"trash": [], "untrash": [], "spam": [], "unspam": [], "deleted": []}
            for record in body.get("history") or []:
                for item in record.get("messagesAdded") or []:
                    added.append(item["message"]["id"])
                for item in record.get("labelsAdded") or []:
                    for label, key in (("TRASH", "trash"), ("SPAM", "spam")):
                        if label in (item.get("labelIds") or []):
                            changes[key].append(item["message"]["id"])
                for item in record.get("labelsRemoved") or []:
                    for label, key in (("TRASH", "untrash"), ("SPAM", "unspam")):
                        if label in (item.get("labelIds") or []):
                            changes[key].append(item["message"]["id"])
                for item in record.get("messagesDeleted") or []:
                    changes["deleted"].append(item["message"]["id"])
            self._examine(added)
            self._examine(self._apply(changes))
            token = body.get("nextPageToken")
            if not token:
                break
        self._finish(latest, started)

    def _apply(self, changes: dict[str, list[str]]) -> list[str]:
        """Trash and permanent deletion remove a stored message; Spam moves update its flag. Returns untrashed ids that
        were skipped as Trash, to examine again."""
        gone = set(changes["trash"]) | set(changes["deleted"])
        if not any(changes.values()):
            return []
        with self.write() as (session, s):
            threads = set(session.scalars(select(GmailMessage.thread_id).where(GmailMessage.gmail_id.in_(gone))))
            removed = session.execute(delete(GmailMessage).where(GmailMessage.gmail_id.in_(gone))).rowcount
            session.execute(delete(GmailSkipped).where(GmailSkipped.gmail_id.in_(changes["deleted"])))
            if changes["trash"]:
                session.execute(pg_insert(GmailSkipped).values([{"gmail_id": i, "reason": "trash"} for i in set(changes["trash"])])
                                .on_conflict_do_update(index_elements=["gmail_id"], set_={"reason": "trash"}))
            for ids, flag in ((changes["spam"], True), (changes["unspam"], False)):
                if ids:
                    session.execute(update(GmailMessage).where(GmailMessage.gmail_id.in_(ids)).values(in_spam=flag))
            again = list(session.scalars(delete(GmailSkipped).where(
                GmailSkipped.gmail_id.in_(set(changes["untrash"]) - gone), GmailSkipped.reason == "trash")
                .returning(GmailSkipped.gmail_id)))
            gmail_tracking.track(session, threads, self.clock())
            self.counts["removed"] += removed
            self._progress(s)
        self.done -= set(again)
        return again

    # --- classification (Phase 3) ---

    def _reclassify(self) -> None:
        """Classifies stored messages not classified by the current rules, then recomputes every conversation (an
        interview that has passed is no longer upcoming). Only the stored content is used: nothing is read from Gmail."""
        with self.factory() as session:
            rows = list(session.scalars(select(GmailMessage.id).where(
                GmailMessage.rule_version.is_distinct_from(gmail_tracking.RULE_VERSION))))
        for chunk in _chunks(rows, CHUNK):
            with self.write() as (session, s):
                for m in session.scalars(select(GmailMessage).where(GmailMessage.id.in_(chunk))):
                    try:
                        content = json.loads(self.sealer.open(m.content, f"message:{m.gmail_id}"))
                    except (encryption.Unreadable, ValueError):
                        continue  # left as it is; shown as unreadable
                    result = gmail_tracking.classify(content, m.direction, m.internal_date, m.relevance, previous=m)
                    m.content, m.task_keys = self._seal(content, result, m.gmail_id)
                    for name, value in result.columns().items():
                        setattr(m, name, value)
                    self.counts["classified"] += 1
                self._progress(s)
        with self.write() as (session, _):
            gmail_tracking.track(session, list(session.scalars(select(GmailThread.id))), self.clock())

    # --- examining and storing ---

    def _examine(self, ids: list[str]) -> None:
        for chunk in _chunks(list(dict.fromkeys(ids)), CHUNK):
            with self.factory() as session:
                seen = set(session.scalars(select(GmailMessage.gmail_id).where(GmailMessage.gmail_id.in_(chunk))))
                seen |= set(session.scalars(select(GmailSkipped.gmail_id).where(GmailSkipped.gmail_id.in_(chunk))))
            stored: dict[str, dict[str, Any]] = {}
            skipped: dict[str, str] = {}
            for mid in chunk:
                if mid in seen or mid in self.done or mid in stored:
                    continue
                self.counts["examined"] += 1
                meta = self._get(mid, full=False)
                if meta is None:
                    continue
                labs = gmail_content.labels(meta)
                skip = next((r for label, r in SKIP_LABELS.items() if label in labs), None)
                if skip is None and _ms(meta.get("internalDate", 0)) < self.floor:
                    skip = "too_old"
                if skip:
                    skipped[mid] = skip
                    continue
                if meta.get("threadId") in self.threads:
                    self._keep(stored, mid, "thread")
                    continue
                decision = gmail_content.assess(meta, self.ctx)
                if not decision.keep:
                    skipped[mid] = decision.reason
                    continue
                for ref in self.client.thread(meta["threadId"]):  # the whole conversation, earlier messages included
                    rid = ref["id"]
                    if rid in self.done or rid in stored or SKIP_LABELS.keys() & gmail_content.labels(ref) \
                            or _ms(ref.get("internalDate", 0)) < self.floor:
                        continue
                    self._keep(stored, rid, decision.reason if rid == mid else "thread")
                self._keep(stored, mid, decision.reason)  # in case the thread listing lagged behind
                self.threads.add(meta["threadId"])
            self._commit(stored, skipped)

    def _get(self, mid: str, *, full: bool) -> dict | None:
        try:
            return self.client.message(mid, full=full)
        except GmailApiError as exc:
            if exc.not_found:
                return None  # deleted meanwhile
            raise

    def _keep(self, stored: dict[str, dict[str, Any]], mid: str, relevance: str) -> None:
        if mid in stored:
            return
        message = self._get(mid, full=True)
        if message is None or SKIP_LABELS.keys() & gmail_content.labels(message):
            return
        content, truncated = gmail_content.stored_content(message)
        labs = gmail_content.labels(message)
        outgoing = "SENT" in labs
        parties = [r["address"] for r in content["to"] + content["cc"] if r["address"] != self.ctx.account] \
            if outgoing else [content["from"]["address"]]
        received = _ms(message.get("internalDate", 0))
        direction = "outgoing" if outgoing else "incoming"
        result = gmail_tracking.classify(content, direction, received, relevance)  # in memory; only the minimum is kept
        sealed, task_keys = self._seal(content, result, mid)
        stored[mid] = {
            "gmail_id": mid, "thread": message["threadId"], "internal_date": received, "direction": direction,
            "in_spam": "SPAM" in labs, "relevance": relevance,
            "party_hashes": sorted({self.account.lookup(a) for a in parties if a}),
            "content": sealed, "task_keys": task_keys, "message_ref": self._ref(content["message_id"]),
            "reply_ref": self._ref(content["in_reply_to"]),
            "body_truncated": truncated, **result.columns()}

    def _ref(self, value: str) -> str | None:
        return self.account.lookup(value) if value else None

    def _seal(self, content: dict[str, Any], result: gmail_tracking.Classification, gmail_id: str) -> tuple[bytes, list[str]]:
        """What is kept of a message (minimized, with its posting references), encrypted; and its task keys."""
        refs = gmail_matching.references(content)
        kept = {**gmail_tracking.minimize(content, result), "refs": refs}
        return (self.sealer.seal(json.dumps(kept).encode(), f"message:{gmail_id}"),
                gmail_tasks.keys(content, refs, self.account.lookup))

    def _commit(self, stored: dict[str, dict[str, Any]], skipped: dict[str, str]) -> None:
        with self.write() as (session, s):
            threads: set[Any] = set()
            for rec in stored.values():
                session.execute(pg_insert(GmailThread).values(
                    id=uuid.uuid4(), gmail_thread_id=rec["thread"], first_message_at=rec["internal_date"],
                    last_message_at=rec["internal_date"]).on_conflict_do_nothing(index_elements=["gmail_thread_id"]))
                thread_id = session.scalar(select(GmailThread.id).where(GmailThread.gmail_thread_id == rec["thread"]))
                threads.add(thread_id)
                values = {k: v for k, v in rec.items() if k != "thread"}
                session.execute(pg_insert(GmailMessage).values(id=uuid.uuid4(), thread_id=thread_id, **values)
                                .on_conflict_do_nothing(index_elements=["gmail_id"]))
            if stored:
                session.execute(delete(GmailSkipped).where(GmailSkipped.gmail_id.in_(list(stored))))
            if skipped:
                session.execute(pg_insert(GmailSkipped).values([{"gmail_id": k, "reason": v} for k, v in skipped.items()])
                                .on_conflict_do_nothing(index_elements=["gmail_id"]))
            answered = {rec["reply_ref"] for rec in stored.values()} - {None}  # possibly in another conversation
            threads |= set(session.scalars(select(GmailMessage.thread_id).where(GmailMessage.message_ref.in_(answered))))
            gmail_tracking.track(session, threads, self.clock())
            self.counts["stored"] += len(stored)
            self.counts["outgoing"] += sum(r["direction"] == "outgoing" for r in stored.values())
            self.counts["spam"] += sum(r["in_spam"] for r in stored.values())
            self.counts["skipped_digests"] += sum(v == "digest" for v in skipped.values())
            self.counts["skipped_unrelated"] += sum(v == "unrelated" for v in skipped.values())
            self._progress(s)
        self.done |= set(stored) | set(skipped)
        for rec in stored.values():
            self.ctx.known.update(rec["party_hashes"])

    # --- ending ---

    def _finish(self, history_id: str, success_at: datetime) -> None:
        now = self.clock()
        with self.write() as (session, s):
            s.history_id, s.last_success_at, s.scan = history_id, success_at, None
            s.next_run_at, s.failures, s.retry_at, s.last_error = now + INTERVAL, 0, None, None
            self._progress(s, outcome="done", finished_at=now.isoformat())
            session.execute(delete(GmailSkipped).where(GmailSkipped.skipped_at < now - SKIPPED_RETENTION))
            self.counts.update(gmail_matching.match(session, self.sealer, now))  # before retention: links protect
            self.counts.update(gmail_tasks.settle(session, self.sealer, now))
            self.counts["expired"] += gmail_tracking.purge(session, now, self.account.settings.retention_days)
            self._progress(s)
            _release(s)

    def fail(self, exc: Exception) -> None:
        """Keeps the checkpoint and scan position; retries with backoff (a different account stops the sync)."""
        now = self.clock()
        if isinstance(exc, AccountMismatch):
            message = ("A different Gmail account is connected than the one CareerOps synced. Use Disconnect and "
                       "delete Gmail data before syncing another account.")
        elif isinstance(exc, GmailApiError) and exc.rate_limited:
            message = "Gmail's rate limit was reached. The sync continues later from where it stopped."
        elif isinstance(exc, (GmailApiError, GmailError)):
            message = str(exc)
        else:
            log.exception("Gmail sync failed")
            message = "The Gmail sync failed unexpectedly. It will be retried."
        with self.write() as (_, s):
            s.failures += 1
            s.retry_at = now + min(MAX_BACKOFF, timedelta(minutes=2 ** min(s.failures - 1, 6)))
            if isinstance(exc, GmailApiError) and exc.retry_after:  # never sooner than Google asked
                s.retry_at = max(s.retry_at, now + timedelta(seconds=exc.retry_after))
            s.last_error = message
            if isinstance(exc, AccountMismatch):
                s.enabled = False
            error = {"status": exc.status, "reason": exc.reason} if isinstance(exc, GmailApiError) else None
            self._progress(s, outcome="failed", finished_at=now.isoformat(), error=error)  # codes only, no content
            _release(s)
