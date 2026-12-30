"""Gmail sync (Phase 2) against a fictional mailbox: what is kept (and encrypted), the 30-day limit, the persistent
checkpoint and downtime recovery (3 days, 2 weeks, more than 30 days), resuming interrupted work, duplicate and
stale-worker protection, Spam/Trash/sent coverage, disconnect and delete. Gmail is mocked (GET only, asserted)."""
import base64
import io
import json
import re
import urllib.error
import urllib.parse
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, func, select, text, update
from sqlalchemy.orm import Session

from app.agent.gmail_api import Budget, GmailClient
from app.api.gmail import account_for
from app.config import GmailSettings
from app.main import app
from app.models import Application, GmailMessage, GmailThreadLink, Job, GmailSkipped, GmailSyncState, GmailThread
from app.services import gmail_content, gmail_sync, gmail_tracking
from app.services.gmail_account import GmailAccount

ME = "applicant@example.com"
KEY = base64.urlsafe_b64encode(bytes(range(32))).decode()
START = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def _b64(text_: str, charset: str = "utf-8") -> str:
    return base64.urlsafe_b64encode(text_.encode(charset)).decode().rstrip("=")


class Mailbox:
    """A fictional Gmail mailbox answering the read-only endpoints CareerOps uses, with a change history."""

    def __init__(self) -> None:
        self.address = ME
        self.messages: dict[str, dict[str, Any]] = {}
        self.history: list[dict[str, Any]] = []
        self.history_id = 1000
        self.expired_before = 0  # history ids below this are gone (404)
        self.calls: list[tuple[str, dict[str, list[str]]]] = []
        self.fail: Callable[[str, dict[str, list[str]]], int | None] | None = None

    def _record(self, **change: Any) -> None:
        self.history_id += 1
        self.history.append({"id": str(self.history_id), **change})

    def add(self, mid: str, thread: str, when: datetime, *, sender: str, to: str = ME, subject: str,
            labels: tuple[str, ...] = ("INBOX",), body: str = "", html: str | None = None, calendar: str | None = None,
            attachment: bool = False, bulk: bool = False, cc: str | None = None, message_id: str | None = None,
            in_reply_to: str | None = None) -> None:
        headers = [{"name": "From", "value": sender}, {"name": "To", "value": to}, {"name": "Subject", "value": subject}]
        if cc:
            headers.append({"name": "Cc", "value": cc})
        headers += [{"name": n, "value": v} for n, v in (("Message-ID", message_id), ("In-Reply-To", in_reply_to)) if v]
        if bulk:
            headers.append({"name": "List-Unsubscribe", "value": "<mailto:unsubscribe@example.com>"})
        parts: list[dict[str, Any]] = []
        if body:
            parts.append({"mimeType": "text/plain", "headers": [{"name": "Content-Type", "value": "text/plain; charset=utf-8"}],
                          "body": {"data": _b64(body), "size": len(body)}})
        if html:
            parts.append({"mimeType": "text/html", "body": {"data": _b64(html)}})
        if calendar:
            parts.append({"mimeType": "text/calendar", "body": {"data": _b64(calendar)}})
        if attachment:
            parts.append({"mimeType": "application/pdf", "filename": "details.pdf", "body": {"attachmentId": "ATT-1", "size": 9}})
        self.messages[mid] = {"id": mid, "threadId": thread, "labelIds": list(labels),
                              "internalDate": str(int(when.timestamp() * 1000)), "snippet": (body or subject)[:120],
                              "payload": {"mimeType": "multipart/mixed", "headers": headers, "parts": parts}}
        self._record(messagesAdded=[{"message": {"id": mid, "threadId": thread, "labelIds": list(labels)}}])

    def relabel(self, mid: str, add: tuple[str, ...] = (), remove: tuple[str, ...] = ()) -> None:
        m = self.messages[mid]
        m["labelIds"] = [x for x in m["labelIds"] if x not in remove] + list(add)
        ref = {"id": mid, "threadId": m["threadId"], "labelIds": m["labelIds"]}
        if add:
            self._record(labelsAdded=[{"message": ref, "labelIds": list(add)}])
        if remove:
            self._record(labelsRemoved=[{"message": ref, "labelIds": list(remove)}])

    def delete(self, mid: str) -> None:
        m = self.messages.pop(mid)
        self._record(messagesDeleted=[{"message": {"id": mid, "threadId": m["threadId"]}}])

    def opener(self, req: Any, timeout: float | None = None) -> Any:
        url = urllib.parse.urlsplit(req.full_url)
        assert req.get_method() == "GET" and url.netloc == "gmail.googleapis.com", "Gmail is only ever read"
        path = url.path.removeprefix("/gmail/v1/users/me")
        params = urllib.parse.parse_qs(url.query)
        assert "attachments" not in path
        self.calls.append((path, params))
        outcome = self.fail(path, params) if self.fail else None
        if outcome:  # a status, or (status, headers, message)
            status, headers, message = outcome if isinstance(outcome, tuple) else (outcome, {}, "error")
            return self._answer(status, {"error": {"code": status, "message": message, "errors": [
                {"reason": "rateLimitExceeded" if status in (403, 429) else "backendError"}]}}, headers)
        if path == "/profile":
            return self._answer(200, {"emailAddress": self.address, "historyId": str(self.history_id)})
        if path == "/messages":
            return self._answer(200, self._list(params))
        if path.startswith("/messages/"):
            m = self.messages.get(urllib.parse.unquote(path.split("/")[2]))
            if m is None:
                return self._answer(404, {"error": {"code": 404}})
            if params.get("format") == ["metadata"]:
                wanted = {h.lower() for h in params.get("metadataHeaders", [])}
                m = {**m, "payload": {"mimeType": m["payload"]["mimeType"], "headers": [
                    h for h in m["payload"]["headers"] if h["name"].lower() in wanted]}}
            return self._answer(200, m)
        if path.startswith("/threads/"):
            thread = path.split("/")[2]
            members = sorted((m for m in self.messages.values() if m["threadId"] == thread), key=lambda m: int(m["internalDate"]))
            return self._answer(200, {"id": thread, "messages": [
                {k: m[k] for k in ("id", "threadId", "labelIds", "internalDate")} for m in members]})
        if path == "/history":
            start = int(params["startHistoryId"][0])
            if start < self.expired_before:
                return self._answer(404, {"error": {"code": 404, "status": "NOT_FOUND"}})
            return self._answer(200, {"history": [h for h in self.history if int(h["id"]) > start],
                                      "historyId": str(self.history_id)})
        raise AssertionError(f"unexpected request {path}")

    def _list(self, params: dict[str, list[str]]) -> dict[str, Any]:
        query = params["q"][0]
        after = int(re.search(r"after:(\d+)", query).group(1)) * 1000  # type: ignore[union-attr]
        excluded = {"-in:trash": "TRASH", "-in:chats": "CHAT", "-in:drafts": "DRAFT"}
        hidden = {label for word, label in excluded.items() if word in query}
        if params.get("includeSpamTrash") != ["true"]:
            hidden |= {"SPAM", "TRASH"}
        found = sorted((m for m in self.messages.values() if int(m["internalDate"]) >= after
                        and not hidden & set(m["labelIds"])), key=lambda m: -int(m["internalDate"]))
        offset = int((params.get("pageToken") or ["0"])[0])
        size = int(params["maxResults"][0])
        page = found[offset:offset + size]
        body: dict[str, Any] = {"messages": [{"id": m["id"], "threadId": m["threadId"]} for m in page]}
        if offset + size < len(found):
            body["nextPageToken"] = str(offset + size)
        return body

    @staticmethod
    def _answer(status: int, body: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
        raw = json.dumps(body).encode()
        if status >= 400:
            raise urllib.error.HTTPError("https://gmail.googleapis.com", status, "error", headers or {},  # type: ignore[arg-type]
                                         io.BytesIO(raw))

        class Response:
            def __init__(self) -> None:
                self.status = status

            def read(self, n: int = -1) -> bytes:
                return raw

            def __enter__(self) -> "Response":
                return self

            def __exit__(self, *exc: object) -> None:
                return None
        return Response()

    def paths(self) -> list[str]:
        return [p for p, _ in self.calls]


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def factory(connection: Connection) -> Callable[[], Session]:
    return lambda: Session(bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False)


@pytest.fixture
def account(tmp_path: Any, clock: Clock) -> GmailAccount:
    a = GmailAccount(GmailSettings(client_id="test-client", client_secret="test-secret", encryption_key=KEY,
                                   state_dir=str(tmp_path / "gmail"), callback_port=8001), clock=lambda: 0.0)
    a._save({"access_token": "access-1", "refresh_token": "refresh-1", "expires_at": 10**12, "email": ME,
             "connected_at": 0.0, "checked_at": 0.0, "needs_reauth": False, "last_error": None})
    return a


@pytest.fixture
def box() -> Mailbox:
    return Mailbox()


class Env:
    def __init__(self, factory: Callable[[], Session], account: GmailAccount, box: Mailbox, clock: Clock) -> None:
        self.factory, self.account, self.box, self.clock = factory, account, box, clock
        self.waits: list[float] = []
        self.on_wait: Callable[[], None] | None = None

    def _sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        if self.on_wait:
            self.on_wait()

    def start(self) -> None:
        with self.factory() as s:
            gmail_sync.start(s, self.clock())
            s.commit()

    def run(self, owner: str | None = None) -> str | None:
        client = GmailClient(self.box.opener, self.account.access_token, Budget(10**9), sleep=self._sleep, now=self.clock)
        return gmail_sync.run_next(self.factory, self.account, client=client, clock=self.clock,
                                   **({"owner": owner} if owner else {}))

    def state(self) -> GmailSyncState:
        with self.factory() as s:
            return gmail_sync.read_state(s)

    def stored(self) -> dict[str, GmailMessage]:
        with self.factory() as s:
            return {m.gmail_id: m for m in s.scalars(select(GmailMessage))}

    def skipped(self) -> dict[str, str]:
        with self.factory() as s:
            return {k.gmail_id: k.reason for k in s.scalars(select(GmailSkipped))}

    def content(self, gmail_id: str) -> dict[str, Any]:
        m = self.stored()[gmail_id]
        return json.loads(self.account.data_sealer().open(m.content, f"message:{gmail_id}"))


@pytest.fixture
def env(factory: Callable[[], Session], account: GmailAccount, box: Mailbox, clock: Clock) -> Env:
    return Env(factory, account, box, clock)


def days(n: float) -> timedelta:
    return timedelta(days=n)


def fill(box: Mailbox) -> None:
    """The fictional mailbox of the initial import."""
    box.add("m-ats", "t-ats", START - days(5), sender="Example Corp <no-reply@greenhouse-mail.io>",
            subject="Thank you for applying to Example Corp", body="We received your application for QA Engineer.")
    box.add("m-outreach", "t-recruiter", START - days(4), sender="Jane Recruiter <jane@talentpartners.example>",
            subject="Senior SDET opportunity - remote", body="Hi, I have a contract role you may like.")
    box.add("m-reply", "t-recruiter", START - days(3), sender=ME, to="Jane Recruiter <jane@talentpartners.example>",
            subject="Re: Senior SDET opportunity - remote", labels=("SENT",), body="Thanks Jane, happy to talk.")
    box.add("m-spam", "t-interview", START - days(2), sender="Acme Hiring <recruiting@acme.example>",
            subject="Interview invitation: Software Engineer", labels=("SPAM",), body="Please book a time.")
    box.add("m-digest", "t-digest", START - days(1), sender="LinkedIn <jobalerts-noreply@linkedin.com>",
            subject="Job alert: 30 new jobs for QA Engineer", bulk=True, body="See all jobs")
    box.add("m-personal", "t-personal", START - days(1), sender="Friend <friend@example.org>",
            subject="Dinner on Saturday?", body="Are you free?")
    box.add("m-old", "t-old", START - days(40), sender="Old Co <no-reply@greenhouse-mail.io>",
            subject="Your application to Old Co")
    box.add("m-trash", "t-trash", START - days(2), sender="Recruiter <sam@agency.example>",
            subject="Interview follow-up", labels=("TRASH",))
    box.add("m-inmail", "t-inmail", START - days(1), sender="LinkedIn <inmail-hit-reply@linkedin.com>",
            subject="An opportunity at Example Labs", body="Hello from a recruiter.")
    box.add("m-html", "t-html", START - days(6), sender="Talent <talent@employer.example>",
            subject="Next steps in your application", html="<p>Hello,</p><p>Your <b>interview</b> is set.</p>"
            "<script>ignore()</script>", calendar="BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART:20261210T150000Z\nSUMMARY:Interview\nEND:VEVENT\nEND:VCALENDAR",
            attachment=True)


KEPT = {"m-ats", "m-outreach", "m-reply", "m-spam", "m-inmail", "m-html"}


# --- the initial import ---

def test_nothing_runs_until_the_import_is_started(env: Env) -> None:
    fill(env.box)
    assert env.run() is None and env.box.calls == []
    with env.factory() as s, pytest.raises(gmail_sync.NotReady):
        gmail_sync.request_sync(s, env.clock())


def test_initial_import_keeps_employment_mail_from_the_last_30_days_encrypted(env: Env) -> None:
    fill(env.box)
    env.start()
    assert env.run() == "done"
    stored = env.stored()
    assert set(stored) == KEPT
    assert env.skipped() == {"m-digest": "digest", "m-personal": "unrelated"}  # Trash and older mail never listed
    assert stored["m-reply"].direction == "outgoing" and stored["m-outreach"].direction == "incoming"
    assert stored["m-spam"].in_spam and not stored["m-ats"].in_spam
    assert stored["m-inmail"].relevance == "job_board" and stored["m-ats"].relevance == "recruiting_system"
    for m in stored.values():  # nothing personal in readable form
        assert b"Example Corp" not in m.content and b"talentpartners" not in m.content and b"SDET" not in m.content
    html = env.content("m-html")  # minimized: no body, calendar text or snippet
    assert set(html) == {"from", "to", "cc", "subject", "excerpt", "deadline_text", "interview_text", "refs"}
    assert html["excerpt"] == "Hello, Your interview is set." and html["interview_text"] == "Calendar invitation: Interview"
    assert stored["m-html"].interview_at == datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)
    assert env.content("m-outreach")["from"] == {"name": "Jane Recruiter", "address": "jane@talentpartners.example"}

    query = env.box.calls[1][1]
    assert query["q"] == [f"after:{int((START - days(30)).timestamp())} -in:trash -in:chats -in:drafts"]
    assert query["includeSpamTrash"] == ["true"]
    full = [p for p, q in env.box.calls if q.get("format") == ["full"]]
    assert sorted(p.split("/")[2] for p in full) == sorted(KEPT)  # bodies only of kept messages

    s = env.state()
    assert s.history_id == "1010" and s.last_success_at == START and s.scan is None
    assert s.next_run_at == START + timedelta(minutes=15) and s.lease_owner is None
    assert s.progress["stored"] == 6 and s.progress["skipped_digests"] == 1 and s.progress["outcome"] == "done"


def test_the_next_runs_wait_15_minutes_and_read_only_changes(env: Env) -> None:
    fill(env.box)
    env.start()
    env.run()
    assert env.run() is None  # not due yet
    env.clock.now += timedelta(minutes=15)
    calls = len(env.box.calls)
    assert env.run() == "done"
    assert env.box.paths()[calls:] == ["/profile"]  # nothing changed: no history or message request
    with env.factory() as s:
        gmail_sync.request_sync(s, env.clock())  # Sync now
        s.commit()
    assert env.run() == "done"


# --- downtime recovery ---

def test_three_days_offline_are_recovered_from_the_change_history(env: Env) -> None:
    fill(env.box)
    env.start()
    env.run()
    env.clock.now += days(3)
    env.box.add("m-new", "t-new", START + days(1), sender="Beta <no-reply@lever.co>", subject="Your application to Beta")
    env.box.add("m-new2", "t-new2", START + days(2.5), sender="Friend <friend@example.org>", subject="Photos")
    calls = len(env.box.calls)
    assert env.run() == "done"
    assert "/history" in env.box.paths()[calls:] and "/messages" not in env.box.paths()[calls:]
    assert set(env.stored()) == KEPT | {"m-new"}
    s = env.state()
    assert s.history_id == str(env.box.history_id) and s.last_success_at == env.clock.now and s.warning is None


def test_two_weeks_offline_with_expired_history_rescan_from_the_last_sync_with_overlap(env: Env) -> None:
    fill(env.box)
    env.start()
    env.run()
    env.clock.now += days(14)
    env.box.add("m-week1", "t-week1", START + days(1), sender="Gamma <no-reply@ashbyhq.com>", subject="Application received")
    env.box.add("m-week2", "t-week2", START + days(13), sender="Delta Talent <talent@delta.example>",
                subject="Interview availability for the QA Lead role")
    env.box.expired_before = 10**9  # Gmail no longer has the checkpoint's history
    calls = len(env.box.calls)
    assert env.run() == "done"
    scan = [q for p, q in env.box.calls[calls:] if p == "/messages"][0]
    assert scan["q"][0].startswith(f"after:{int((START - days(1)).timestamp())} ")  # last success minus one day
    stored = env.stored()
    assert set(stored) == KEPT | {"m-week1", "m-week2"}
    with env.factory() as s:  # the overlap re-listed earlier mail without duplicating it
        assert s.scalar(select(func.count()).select_from(GmailMessage)) == len(KEPT) + 2
    st = env.state()
    assert st.last_success_at == env.clock.now and st.warning is None and st.history_id == str(env.box.history_id)


def test_more_than_30_days_offline_imports_30_days_and_warns_about_the_gap(env: Env) -> None:
    fill(env.box)
    env.start()
    env.run()
    env.clock.now += days(45)
    env.box.add("m-gap", "t-gap", START + days(5), sender="Epsilon <no-reply@greenhouse-mail.io>",
                subject="Your application to Epsilon")  # 40 days ago: beyond the limit
    env.box.add("m-recent", "t-recent", START + days(35), sender="Zeta <no-reply@greenhouse-mail.io>",
                subject="Your application to Zeta")
    assert env.run() == "done"
    floor = env.clock.now - days(30)
    stored = env.stored()
    assert "m-recent" in stored and "m-gap" not in stored
    assert KEPT <= set(stored)  # earlier correspondence is never removed by the limit
    assert env.state().warning == {"from": START.isoformat(), "to": floor.isoformat()}
    with env.factory() as s:
        gmail_sync.dismiss_warning(s)
        s.commit()
    assert env.state().warning is None


def test_history_messages_older_than_30_days_are_never_imported(env: Env) -> None:
    fill(env.box)
    env.start()
    env.run()
    env.clock.now += days(1)
    env.box.add("m-imported", "t-imported", START - days(60), sender="Old <no-reply@lever.co>",
                subject="Your application to Old")  # e.g. moved back from an archive tool: an old date
    env.run()
    assert "m-imported" not in env.stored() and env.skipped()["m-imported"] == "too_old"


def test_conversation_backfill_never_imports_messages_older_than_30_days(env: Env) -> None:
    env.box.add("m-first", "t-long", START - days(45), sender=ME, to="hr@acme.example",
                subject="My application for the QA role", labels=("SENT",))
    env.box.add("m-answer", "t-long", START - days(2), sender="Acme HR <hr@acme.example>",
                subject="Re: My application for the QA role")
    env.start()
    assert env.run() == "done"
    assert set(env.stored()) == {"m-answer"}  # the 45-day-old message of the same conversation stays out
    assert not any(p == "/messages/m-first" for p in env.box.paths())  # never even read
    env.clock.now += days(1)
    env.box.add("m-late", "t-long", START - days(50), sender="Acme HR <hr@acme.example>", subject="Re: old")
    env.box.add("m-next", "t-long", START + timedelta(hours=1), sender="Acme HR <hr@acme.example>", subject="Re: next")
    env.run()  # known conversation, via the change history
    assert set(env.stored()) == {"m-answer", "m-next"} and env.skipped()["m-late"] == "too_old"


# --- failures, interruption and duplicates ---

def test_a_failed_run_keeps_the_checkpoint_and_retries_without_duplicates(env: Env) -> None:
    fill(env.box)
    env.start()
    env.run()
    before = env.state()
    env.clock.now += timedelta(minutes=20)
    env.box.add("m-a", "t-a", env.clock.now - timedelta(minutes=5), sender="A <no-reply@lever.co>", subject="Your application to A")
    env.box.add("m-b", "t-b", env.clock.now - timedelta(minutes=4), sender="B <no-reply@lever.co>", subject="Your application to B")
    env.box.fail = lambda path, q: 500 if path == "/messages/m-b" and q.get("format") == ["full"] else None
    assert env.run() == "failed"
    s = env.state()
    assert s.history_id == before.history_id and s.last_success_at == before.last_success_at  # not advanced
    assert s.failures == 1 and s.retry_at == env.clock.now + timedelta(minutes=1) and s.lease_owner is None
    assert s.last_error and "m-a" not in env.stored()  # the chunk was not half-stored
    assert env.run() is None  # backing off
    env.box.fail = None
    env.clock.now += timedelta(minutes=2)
    assert env.run() == "done"
    assert {"m-a", "m-b"} <= set(env.stored()) and env.state().history_id == str(env.box.history_id)
    assert env.state().failures == 0 and env.state().last_error is None


def test_an_interrupted_scan_resumes_from_its_last_complete_page(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gmail_sync, "PAGE", 3)
    monkeypatch.setattr(gmail_sync, "CHUNK", 1)
    fill(env.box)
    env.start()
    env.box.fail = lambda path, q: 503 if path == "/messages" and q.get("pageToken") == ["6"] else None
    assert env.run() == "failed"
    s = env.state()
    assert s.scan["page_token"] == "6" and s.history_id is None and s.last_success_at is None
    first = set(env.stored())
    assert first and first < KEPT
    env.box.fail = None
    env.clock.now += timedelta(minutes=2)
    calls = len(env.box.calls)
    assert env.run() == "done"
    lists = [q for p, q in env.box.calls[calls:] if p == "/messages"]
    assert lists[0]["pageToken"] == ["6"]  # resumed, not restarted
    assert set(env.stored()) == KEPT and env.state().last_success_at == START  # the scan's own start


def test_rate_limits_back_off_and_keep_progress(env: Env) -> None:
    fill(env.box)
    env.start()
    env.box.fail = lambda path, q: 429 if q.get("format") == ["metadata"] else None
    assert env.run() == "failed"
    s = env.state()
    assert "rate limit" in s.last_error and s.retry_at == START + timedelta(minutes=1) and s.scan is not None
    assert env.waits == [2, 4, 8, 16, 32]  # each request backs off before the run gives up
    assert s.progress["throttled"] == 6 and s.progress["error"] == {"status": 429, "reason": "rateLimitExceeded"}
    env.clock.now += timedelta(minutes=1)
    env.box.fail = lambda path, q: 403 if q.get("format") == ["metadata"] else None  # 403 rateLimitExceeded
    assert env.run() == "failed"
    assert env.state().retry_at == env.clock.now + timedelta(minutes=2)  # doubling


def test_a_brief_rate_limit_is_waited_out_within_the_run(env: Env) -> None:
    fill(env.box)
    env.start()
    answers = iter([429, 403, None])
    env.box.fail = lambda path, q: next(answers, None) if q.get("format") == ["full"] else None
    assert env.run() == "done"
    s = env.state()
    assert set(env.stored()) == KEPT and s.failures == 0 and s.last_error is None
    assert env.waits == [2, 4] and s.progress["throttled"] == 2 and "error" not in s.progress


def test_only_one_run_at_a_time(env: Env, factory: Callable[[], Session]) -> None:
    env.start()
    now = env.clock()
    first = gmail_sync.claim(factory, now, f"{gmail_sync.PROCESS}:a")
    assert first is not None
    assert gmail_sync.claim(factory, now, f"{gmail_sync.PROCESS}:b") is None  # a duplicate job is refused
    # A lease left by a process that has gone is taken over at once; its worker can no longer write
    with factory() as s:
        gmail_sync.lock_state(s).lease_owner = "gone-process:x"
        s.commit()
    second = gmail_sync.claim(factory, now, f"{gmail_sync.PROCESS}:b")
    assert second is not None
    stale = gmail_sync._Run(factory, env.account, gmail_sync.Claim("gone-process:x", first.generation),
                            GmailClient(env.box.opener, env.account.access_token), env.clock)
    with pytest.raises(gmail_sync.Superseded), stale.write():
        pass


@pytest.mark.parametrize("action", ["disconnect", "pause", "delete"])
def test_a_stopped_worker_stores_nothing_more(env: Env, action: str) -> None:
    fill(env.box)
    env.start()

    def stop_once(path: str, q: dict[str, list[str]]) -> None:
        if q.get("format") == ["full"] and env.box.fail is not None:
            env.box.fail = None
            with env.factory() as s:
                gmail_sync.pause(s) if action == "pause" else gmail_sync.stop(s, delete_data=action == "delete")
                s.commit()
        return None
    env.box.fail = stop_once
    assert env.run() == "superseded"
    assert env.stored() == {} and env.state().lease_owner is None
    assert env.state().history_id is None


# --- coverage ---

def test_sent_mail_follows_the_conversation_and_known_correspondents(env: Env) -> None:
    fill(env.box)
    env.box.add("m-hello", "t-agency", START - days(8), sender=ME, to="recruiter2@agency.example",
                subject="Hello", labels=("SENT",), body="Nice to meet you yesterday.")
    env.box.add("m-friend", "t-friend", START - days(1), sender=ME, to="friend@example.org", subject="Dinner",
                labels=("SENT",))
    env.start()
    env.run()
    assert "m-hello" not in env.stored() and "m-friend" not in env.stored()
    env.clock.now += days(1)
    env.box.add("m-agency", "t-agency", START + timedelta(hours=2), sender="recruiter2@agency.example",
                subject="Re: Hello - Java Developer contract role")
    env.box.add("m-follow", "t-follow", START + timedelta(hours=3), sender=ME, to="jane@talentpartners.example",
                subject="Following up", labels=("SENT",))
    env.run()
    stored = env.stored()
    assert stored["m-hello"].relevance == "thread" and stored["m-hello"].direction == "outgoing"  # earlier, backfilled
    assert "m-hello" not in env.skipped()
    assert stored["m-follow"].relevance == "known_correspondent"
    assert "m-friend" not in stored


def test_trash_spam_and_deletion_changes_follow_gmail(env: Env) -> None:
    fill(env.box)
    env.start()
    env.run()
    env.clock.now += days(1)
    env.box.relabel("m-outreach", add=("TRASH",))
    env.box.relabel("m-ats", add=("SPAM",))
    env.box.relabel("m-spam", remove=("SPAM",))
    env.box.delete("m-inmail")
    env.run()
    stored = env.stored()
    assert "m-outreach" not in stored and "m-reply" in stored and env.skipped()["m-outreach"] == "trash"
    assert stored["m-ats"].in_spam and not stored["m-spam"].in_spam
    assert "m-inmail" not in stored
    with env.factory() as s:
        assert s.scalar(select(GmailThread.message_count).where(GmailThread.gmail_thread_id == "t-recruiter")) == 1
        assert s.scalar(select(func.count()).where(GmailThread.gmail_thread_id == "t-inmail")) == 0
    env.clock.now += days(1)
    env.box.relabel("m-outreach", remove=("TRASH",))
    env.run()
    assert env.stored()["m-outreach"].relevance == "thread" and "m-outreach" not in env.skipped()


def test_a_different_account_stops_the_sync(env: Env) -> None:
    fill(env.box)
    env.start()
    env.run()
    env.box.address = "someone.else@example.com"
    env.clock.now += timedelta(minutes=15)
    assert env.run() == "failed"
    s = env.state()
    assert not s.enabled and "different Gmail account" in s.last_error and set(env.stored()) == KEPT


# --- rules and content ---

def rule(subject: str, sender: str = "someone@example.net", *, labels: tuple[str, ...] = ("INBOX",), bulk: bool = False,
         snippet: str = "", to: str = ME, known: set[str] | None = None, domains: set[str] | None = None) -> str:
    headers = [{"name": "From", "value": sender}, {"name": "To", "value": to}, {"name": "Subject", "value": subject}]
    if bulk:
        headers.append({"name": "List-Unsubscribe", "value": "<mailto:x@example.com>"})
    message = {"labelIds": list(labels), "snippet": snippet, "payload": {"headers": headers}}
    ctx = gmail_content.Context(account=ME, lookup=lambda a: a, known=known or set(), employer_domains=domains or set())
    d = gmail_content.assess(message, ctx)
    return d.reason if d.keep else f"skip:{d.reason}"


def test_job_board_messages_are_judged_by_content_not_sender() -> None:
    assert rule("Jane Doe sent you a message", "messages-noreply@linkedin.com") == "job_board"
    assert rule("Your application was sent to Example Labs", "jobs-noreply@linkedin.com") == "job_board"
    assert rule("Indeed Application: QA Engineer", "indeedapply@indeed.com", snippet="Your application has been submitted") == "job_board"
    assert rule("Message about your application", "employer-123@indeedemail.com") == "job_board"
    assert rule("Job alert: 30 new jobs for QA Engineer", "jobalerts-noreply@linkedin.com", bulk=True) == "skip:digest"
    assert rule("12 new jobs for you", "alert@indeed.com", bulk=True) == "skip:digest"
    assert rule("Example Labs is hiring", "jobs-noreply@linkedin.com", bulk=True) == "skip:digest"
    assert rule("Grow your network this week", "news@linkedin.com", bulk=True) == "skip:unrelated"
    assert rule("Recruiter message: Senior QA role", "recruiter@dice.com") == "job_board"


def test_rules_for_other_senders() -> None:
    assert rule("Thank you for applying to Acme") == "content"
    assert rule("Senior Java Developer - contract - Remote") == "content"  # recruiter outreach: role + job word
    assert rule("Interview tips for 2027", bulk=True) == "skip:unrelated"  # a newsletter
    assert rule("Your application to Acme", bulk=True) == "content"  # application-specific even in bulk mail
    assert rule("Dinner on Saturday?") == "skip:unrelated"
    assert rule("Quarterly update", "ceo@acme.example", domains={"acme.example"}) == "skip:unrelated"
    assert rule("Engineering role at Acme", "people@acme.example", domains={"acme.example"}) == "employer"
    assert rule("Quick question", "jane@talentpartners.example", known={"jane@talentpartners.example"}) == "known_correspondent"
    assert rule("Coding challenge", "no-reply@hackerrank.com") == "recruiting_system"
    assert rule("Hello", labels=("TRASH",)) == "skip:trash"
    assert rule("Note to self", ME) == "skip:self"
    assert rule("My application for the QA role", ME, labels=("SENT",), to="hr@acme.example") == "content"
    assert rule("Lunch?", ME, labels=("SENT",), to="friend@example.org") == "skip:unrelated"


def test_stored_content_is_bounded_and_never_reads_attachments() -> None:
    long_text = "x" * (gmail_content.BODY_CHARS + 50)
    message = {"snippet": "caf&eacute; &amp; more", "payload": {"mimeType": "multipart/mixed", "headers": [
        {"name": "From", "value": "Ana <ana@example.net>"}, {"name": "Subject", "value": "S"}], "parts": [
        {"mimeType": "text/plain", "headers": [{"name": "Content-Type", "value": "text/plain; charset=iso-8859-1"}],
         "body": {"data": _b64("Café " + long_text, "iso-8859-1")}},
        {"mimeType": "text/plain", "filename": "notes.txt", "body": {"data": _b64("attached text")}},
        {"mimeType": "application/pdf", "body": {"attachmentId": "A1"}}]}}
    content, truncated = gmail_content.stored_content(message)
    assert truncated and len(content["body"]) == gmail_content.BODY_CHARS and content["body"].startswith("Café x")
    assert "attached text" not in content["body"] and content["snippet"] == "café & more"


# --- API, disconnect and delete ---

@pytest.fixture
def api(client: TestClient, account: GmailAccount) -> TestClient:
    app.dependency_overrides[account_for] = lambda: account
    return client


def test_sync_api_start_status_messages_and_pause(api: TestClient, env: Env, db_session: Session) -> None:
    body = api.get("/api/gmail").json()["sync"]
    assert body["enabled"] is False and body["lookback_days"] == 30 and body["interval_minutes"] == 15
    assert api.post("/api/gmail/sync").status_code == 409  # not started
    assert api.post("/api/gmail/sync/start").json()["sync"]["enabled"] is True
    fill(env.box)
    env.run()
    sync = api.get("/api/gmail").json()["sync"]
    assert sync["counts"] == {"threads": 5, "messages": 6, "incoming": 5, "outgoing": 1, "spam": 1}
    assert sync["skipped"] == {"digest": 1, "unrelated": 1} and sync["initial_import_done"]
    items = api.get("/api/gmail/conversations").json()
    spam = next(i for i in items if i["subject"] == "Interview invitation: Software Engineer")
    assert spam["in_spam"] and spam["gmail_url"].endswith("#spam/m-spam") and "authuser=" in spam["gmail_url"]
    assert [i["state"] for i in items] == ["needs_action", "needs_action", "upcoming", "waiting_for_employer",
                                           "informational"]  # most urgent first
    assert api.post("/api/gmail/sync").status_code == 202
    assert api.post("/api/gmail/sync/pause").json()["sync"]["enabled"] is False


def test_start_needs_a_connection(client: TestClient, tmp_path: Any) -> None:
    app.dependency_overrides[account_for] = lambda: GmailAccount(GmailSettings(
        client_id="c", client_secret="s", encryption_key=KEY, state_dir=str(tmp_path / "none")))
    assert client.post("/api/gmail/sync/start").status_code == 409


def test_disconnect_keeps_email_and_delete_removes_only_gmail_data(api: TestClient, env: Env, db_session: Session,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(GmailAccount, "disconnect", lambda self: "confirmed")  # Google's revocation is tested in Phase 1
    applications = db_session.scalar(select(func.count()).select_from(Application))
    api.post("/api/gmail/sync/start")
    fill(env.box)
    env.run()
    generation = env.state().generation
    assert api.post("/api/gmail/disconnect").json() == {"revocation": "confirmed", "deleted": False}
    assert set(env.stored()) == KEPT and env.state().generation == generation + 1
    r = api.post("/api/gmail/disconnect", json={"delete_data": True}).json()
    assert r["deleted"] is True
    assert env.stored() == {} and env.skipped() == {}
    s = env.state()
    assert not s.enabled and s.history_id is None and s.last_success_at is None and s.account_hash is None
    assert db_session.scalar(select(func.count()).select_from(Application)) == applications


def test_a_restored_database_without_gmail_data_starts_over(env: Env, factory: Callable[[], Session]) -> None:
    fill(env.box)
    env.start()
    env.run()
    with factory() as s:  # what scripts/backup.sh's dump restores: the tables, empty
        for table in ("gmail_messages", "gmail_threads", "gmail_skipped", "gmail_sync_state"):
            s.execute(text(f"DELETE FROM {table}"))
        s.commit()
        assert gmail_sync.read_state(s).enabled is False
    assert env.run() is None  # nothing until the import is started again
    env.start()
    assert env.run() == "done" and set(env.stored()) == KEPT


# --- Phase 3: classification, tracking, retention ---

def threads(env: Env) -> dict[str, GmailThread]:
    with env.factory() as s:
        return {t.gmail_thread_id: t for t in s.scalars(select(GmailThread))}


def test_conversations_are_classified_and_tracked(env: Env) -> None:
    fill(env.box)
    env.start()
    env.run()
    t = threads(env)
    assert {k: (v.category, v.action_state) for k, v in t.items()} == {
        "t-ats": ("confirmation", "informational"),
        "t-recruiter": ("outreach", "waiting_for_employer"),  # the applicant replied to the outreach
        "t-interview": ("interview", "needs_action"),
        "t-inmail": ("outreach", "needs_action"),
        "t-html": ("interview", "upcoming"),
    }
    stored = env.stored()
    assert stored["m-reply"].category == "reply" and stored["m-outreach"].action == "reply"
    assert all(m.rule_version == gmail_tracking.RULE_VERSION for m in stored.values())
    assert t["t-html"].interview_at == datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)
    assert t["t-html"].event_message_id == stored["m-html"].id
    env.clock.now = datetime(2026, 12, 11, tzinfo=timezone.utc)  # the interview has passed
    env.run()
    assert threads(env)["t-html"].action_state == "informational"


def test_messages_stored_before_classification_are_reclassified_and_minimized(env: Env) -> None:
    fill(env.box)
    env.start()
    env.run()
    phase2 = {"from": {"name": "Acme", "address": "no-reply@greenhouse-mail.io"}, "to": [], "cc": [],
              "subject": "Next steps", "snippet": "Please complete", "calendar": None,
              "body": "Please complete the HackerRank assessment by December 5.\n\nBest,\nAcme Talent\nUnsubscribe"}
    with env.factory() as s:  # what a Phase 2 row looked like: the bounded body, not classified
        m = s.scalars(select(GmailMessage).where(GmailMessage.gmail_id == "m-ats")).one()
        m.content = env.account.data_sealer().seal(json.dumps(phase2).encode(), "message:m-ats")
        m.rule_version, m.category, m.signals, m.action = None, None, [], None
        s.commit()
    env.clock.now += timedelta(minutes=15)
    calls = len(env.box.calls)
    assert env.run() == "done"
    m = env.stored()["m-ats"]
    assert (m.category, m.action, m.deadline_on, m.rule_version) == \
        ("assessment", "task", date(2026, 12, 5), gmail_tracking.RULE_VERSION)
    content = env.content("m-ats")
    assert "body" not in content and "snippet" not in content
    assert content["deadline_text"] == "Please complete the HackerRank assessment by December 5."
    t = threads(env)["t-ats"]
    assert (t.action_state, t.deadline_on) == ("needs_action", date(2026, 12, 5))
    assert env.state().progress["classified"] == 1
    assert [p for p, _ in env.box.calls[calls:]] == ["/profile"]  # nothing is read from Gmail again


def test_a_rule_change_classifies_what_is_stored_and_never_reads_gmail_again(env: Env) -> None:
    fill(env.box)
    env.box.add("m-req", "t-req", START - days(2), sender="Acme Talent <talent@acme.example>",
                subject="Your application for QA Engineer", body="Thank you for applying. Job ID: R-55501",
                html='<a href="https://boards.greenhouse.io/x/jobs/7000001?utm_source=mail">View the job</a>')
    env.start()
    env.run()
    before = env.stored()
    with env.factory() as s:
        corrected = s.get(GmailMessage, before["m-spam"].id)
        corrected.manual_category, corrected.manual_action = "assessment", "task"
        s.execute(update(GmailMessage).values(rule_version=2))
        s.commit()
    env.clock.now += timedelta(minutes=15)
    calls = len(env.box.calls)
    assert env.run() == "done"
    assert [p for p, _ in env.box.calls[calls:]] == ["/profile"]
    after = env.stored()
    assert all(m.rule_version == gmail_tracking.RULE_VERSION for m in after.values())
    assert {k: (m.category, m.action, m.interview_at) for k, m in after.items()} == \
        {k: (m.category, m.action, m.interview_at) for k, m in before.items()}
    assert (after["m-spam"].manual_category, after["m-spam"].manual_action) == ("assessment", "task")
    assert env.content("m-req")["refs"] == {"urls": ["boards.greenhouse.io/x/jobs/7000001"], "ids": ["R55501"]}


def test_decisions_and_reopening(api: TestClient, env: Env) -> None:
    api.post("/api/gmail/sync/start")
    fill(env.box)
    env.run()
    items = {i["subject"]: i for i in api.get("/api/gmail/conversations").json()}
    inmail = items["An opportunity at Example Labs"]
    assert api.post(f"/api/gmail/conversations/{inmail['id']}/handled").json() == {"state": "handled"}
    assert [i["id"] for i in api.get("/api/gmail/conversations", params={"state": "handled"}).json()] == [inmail["id"]]
    assert api.get("/api/gmail").json()["tracking"]["states"]["handled"] == 1
    env.clock.now = gmail_sync.utcnow() + timedelta(hours=1)  # the API records the decision at the real time
    env.box.add("m-inmail2", "t-inmail", env.clock.now - timedelta(minutes=5), sender="LinkedIn <inmail-hit-reply@linkedin.com>",
                subject="Re: An opportunity at Example Labs", body="Could you share your availability this week?")
    env.run()  # a newer message from them reopens it
    t = threads(env)["t-inmail"]
    assert (t.action_state, t.decision) == ("needs_action", None)
    ats = items["Thank you for applying to Example Corp"]
    assert api.post(f"/api/gmail/conversations/{ats['id']}/dismiss").json() == {"state": "dismissed"}
    assert api.post(f"/api/gmail/conversations/{ats['id']}/reopen").json() == {"state": "informational"}
    assert api.post("/api/gmail/conversations/00000000-0000-0000-0000-000000000000/handled").status_code == 404
    assert api.post(f"/api/gmail/conversations/{ats['id']}/delete").status_code == 422
    assert api.get("/api/gmail/conversations", params={"state": "bogus"}).status_code == 422


def test_conversation_details_for_display(api: TestClient, env: Env) -> None:
    api.post("/api/gmail/sync/start")
    env.box.add("m-test", "t-test", START - days(1), sender="Acme Talent <no-reply@hackerrank.com>",
                subject="Your HackerRank test invitation", body="Please complete the coding test by December 4.")
    env.run()
    item = api.get("/api/gmail/conversations").json()[0]
    assert (item["state"], item["category"], item["deadline_on"], item["deadline_relative"]) == \
        ("needs_action", "assessment", "2026-12-04", False)
    assert item["deadline_text"] == "Please complete the coding test by December 4."
    assert item["counterpart"] == {"name": "Acme Talent", "address": "no-reply@hackerrank.com"}
    assert item["excerpt"].startswith("Please complete") and item["unreadable"] is False


def test_retention_deletes_only_old_informational_and_dismissed_conversations(env: Env) -> None:
    fill(env.box)
    env.box.add("m-portal", "t-portal", START - days(3), sender="Acme <no-reply@greenhouse-mail.io>",
                subject="Welcome to the candidate portal", body="Your account is ready.")
    env.start()
    env.run()
    assert threads(env)["t-portal"].action_state == "uncertain"
    with env.factory() as s:
        gmail_tracking.decide(s, threads(env)["t-recruiter"].id, "dismissed", env.clock())
        s.commit()
    env.clock.now += days(100)
    assert env.run() == "done"
    left = threads(env)
    assert set(left) == {"t-interview", "t-inmail", "t-portal"}  # open and uncertain stay; informational/dismissed go
    assert env.state().progress["expired"] == 3  # t-ats, t-recruiter (dismissed) and t-html (its interview passed)
    assert "m-reply" not in env.stored() and "m-spam" in env.stored()


def test_retention_never_goes_below_31_days(env: Env, factory: Callable[[], Session]) -> None:
    fill(env.box)
    env.start()
    env.run()
    with factory() as s:
        assert gmail_tracking.purge(s, env.clock() + days(20), 1) == 0  # 1 day asked: 31 applied
        # t-ats only: t-html reads upcoming until a run recomputes it (kept longer, never deleted sooner)
        assert gmail_tracking.purge(s, env.clock() + days(40), 1) == 1
        s.rollback()


# --- rate limits ---

def test_google_wait_instructions_are_followed(env: Env) -> None:
    fill(env.box)
    env.start()
    answers = iter([(429, {"Retry-After": "7"}, "Too many requests"),
                    (429, {}, "User-rate limit exceeded.  Retry after 2026-12-01T12:00:20.000Z")])
    env.box.fail = lambda path, q: next(answers, None) if q.get("format") == ["metadata"] else None
    assert env.run() == "done"
    assert env.waits == [7, 20] and env.state().progress["throttled"] == 2


def test_a_long_wait_ends_the_run_until_google_said(env: Env) -> None:
    fill(env.box)
    env.start()
    env.box.fail = lambda path, q: (429, {"Retry-After": "300"}, "slow down") if q.get("format") == ["metadata"] else None
    assert env.run() == "failed"
    s = env.state()
    assert env.waits == [] and s.retry_at == START + timedelta(seconds=300)  # later than the 1-minute backoff
    assert s.progress["error"] == {"status": 429, "reason": "rateLimitExceeded"}


def test_rate_limit_retries_are_capped_per_run(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.agent import gmail_api
    monkeypatch.setattr(gmail_api, "MAX_THROTTLED", 3)
    fill(env.box)
    env.start()
    env.box.fail = lambda path, q: 429 if q.get("format") == ["metadata"] else None
    assert env.run() == "failed"
    assert env.waits == [2, 4] and env.state().progress["throttled"] == 3


@pytest.mark.parametrize("action", ["disconnect", "pause"])
def test_a_waiting_request_stops_once_the_sync_is_stopped(env: Env, action: str) -> None:
    fill(env.box)
    env.start()
    env.box.fail = lambda path, q: 429 if q.get("format") == ["metadata"] else None

    def stop() -> None:
        with env.factory() as s:
            gmail_sync.pause(s) if action == "pause" else gmail_sync.stop(s, delete_data=False)
            s.commit()
    env.on_wait = stop
    assert env.run() == "superseded"
    assert env.waits == [2] and len([p for p, q in env.box.calls if q.get("format") == ["metadata"]]) == 1
    assert env.stored() == {} and env.state().lease_owner is None


def test_every_completed_run_matches_and_linked_conversations_outlive_retention(env: Env) -> None:
    fill(env.box)
    with env.factory() as s:
        job = Job(id=uuid.uuid4(), company="Example Corp", title="QA Engineer")
        s.add(job)
        s.flush()
        s.add(Application(id=uuid.uuid4(), job_id=job.id, status="applied", applied_date=date(2026, 11, 20)))
        s.commit()
    env.start()
    env.run()
    progress = env.state().progress
    # "Example Corp" + "QA Engineer" in t-ats; "Example Labs" (t-inmail) is another employer
    assert (progress["linked_auto"], progress["suggested"]) == (1, 0)
    with env.factory() as s:
        links = list(s.scalars(select(GmailThreadLink)))
        assert [(l.thread_id, l.job_id, l.status, sorted(l.evidence)) for l in links] == \
            [(threads(env)["t-ats"].id, job.id, "linked", ["employer", "title"])]
        assert s.scalar(select(Application.status)) == "applied"  # never changed
    env.clock.now += days(100)
    env.run()
    assert "t-ats" in threads(env) and "t-html" not in threads(env)  # linked: kept; unlinked informational: deleted


# --- Dashboard email: hiding, replies, completed and repeated tasks ---

ACME = "Acme Talent <talent@acme.example>"


def read(env: Env, thread: str) -> dict[str, Any]:
    with env.factory() as s:
        return gmail_tracking.conversations(s, env.account.data_sealer(), ME, None, 1, thread_id=threads(env)[thread].id)[0]


def step(env: Env, minutes: int = 15) -> None:
    env.clock.now += timedelta(minutes=minutes)
    assert env.run() == "done"


def test_a_hidden_conversation_returns_only_with_a_new_incoming_message(api: TestClient, env: Env) -> None:
    api.post("/api/gmail/sync/start")
    fill(env.box)
    env.run()
    item = next(i for i in api.get("/api/gmail/conversations").json() if i["subject"] == "An opportunity at Example Labs")
    url = f"/api/gmail/conversations/{item['id']}"
    calls = len(env.box.calls)
    assert api.post(f"{url}/hide", json={"seen": item["last_message_at"]}).json() == {"hidden": True}
    assert len(env.box.calls) == calls  # nothing happens in Gmail

    def listed(**params: Any) -> bool:
        return item["id"] in {i["id"] for i in api.get("/api/gmail/conversations", params=params).json()}
    assert not listed(hidden=False) and listed(hidden=True) and listed()
    assert api.get("/api/gmail").json()["tracking"]["hidden"] == 1
    assert api.get(url).json()["state"] == item["state"]  # only hidden: not handled, dismissed or unlinked

    step(env)  # nothing new
    with env.factory() as s:
        s.execute(update(GmailMessage).values(rule_version=2))  # classified again
        s.commit()
    env.box.relabel("m-inmail", add=("SPAM",))  # the same message, changed
    step(env)
    env.box.add("m-mine", "t-inmail", env.clock.now, sender=ME, to="LinkedIn <inmail-hit-reply@linkedin.com>",
                subject="Re: An opportunity", labels=("SENT",), body="Thanks.")
    step(env)
    assert not listed(hidden=False)  # the applicant's own message doesn't bring it back
    env.box.add("m-next", "t-inmail", env.clock.now, sender="LinkedIn <inmail-hit-reply@linkedin.com>",
                subject="Re: An opportunity at Example Labs", body="Could you share your availability this week?")
    step(env)
    assert listed(hidden=False) and api.get("/api/gmail").json()["tracking"]["hidden"] == 0

    assert api.post(f"{url}/hide", json={"seen": item["last_message_at"]}).json() == {"hidden": False}  # not seen yet
    assert api.post(f"{url}/hide").json() == {"hidden": True}
    assert api.post(f"{url}/unhide").json() == {"hidden": False} and listed(hidden=False)
    assert api.post("/api/gmail/conversations/00000000-0000-0000-0000-000000000000/hide").status_code == 404
    assert api.post(f"{url}/hide", json={"seen": "yesterday"}).status_code == 422


def test_hiding_never_shortens_retention(env: Env) -> None:
    fill(env.box)
    env.start()
    env.run()
    with env.factory() as s:
        for name in ("t-interview", "t-ats"):
            gmail_tracking.hide(s, threads(env)[name].id, True, None, env.clock())
        job = Job(id=uuid.uuid4(), company="Other Corp", title="Analyst")
        s.add(job)
        s.flush()
        gmail_sync.gmail_matching.link(s, threads(env)["t-ats"].id, job_id=job.id)
        s.commit()
    env.clock.now += days(100)
    env.run()
    assert {"t-interview", "t-ats"} <= set(threads(env))  # open, and linked: kept as if they weren't hidden
    assert threads(env)["t-ats"].hidden_through is not None


def test_replies_in_the_conversation_or_by_reference_are_detected(env: Env) -> None:
    env.box.add("ask", "t-ask", START - days(3), sender="Jane Recruiter <jane@talentpartners.example>",
                subject="Software engineer interview", body="Are you available for a phone interview this week?",
                message_id="<ask@talentpartners.example>")
    env.box.add("other", "t-other", START - days(3), sender="Jane Recruiter <jane@talentpartners.example>",
                subject="QA engineer interview", body="Are you available for a phone interview next week?",
                message_id="<other@talentpartners.example>")
    env.start()
    env.run()
    assert (read(env, "t-ask")["state"], read(env, "t-ask")["asks"], read(env, "t-ask")["replied_at"]) == ("needs_action", "reply", None)
    # Gmail filed the reply elsewhere (its subject changed); In-Reply-To names the message it answers
    env.box.add("reply", "t-split", START, sender=ME, to="Jane Recruiter <jane@talentpartners.example>", labels=("SENT",),
                subject="Phone interview times", body="Tuesday works.", in_reply_to="<ask@talentpartners.example>")
    step(env)
    mine = read(env, "t-ask")
    assert (mine["state"], mine["you_replied"], mine["replied_at"]) == ("waiting_for_employer", True, START.isoformat())
    assert mine["employer_responded_at"] is None
    assert read(env, "t-other")["state"] == "needs_action"  # the same recruiter, another conversation
    assert b"talentpartners" not in (env.stored()["ask"].message_ref or "").encode()  # a keyed hash
    env.box.add("back", "t-ask", env.clock.now, sender="Jane Recruiter <jane@talentpartners.example>",
                subject="Re: Software engineer interview", body="Great, thank you.")
    at = env.clock.now
    step(env)
    mine = read(env, "t-ask")
    assert (mine["state"], mine["employer_responded_at"]) == ("informational", at.isoformat())


def assessments(env: Env, *messages: tuple[str, str, float, str, str]) -> None:
    for mid, thread, ago, subject, body in messages:
        env.box.add(mid, thread, START - days(ago), sender=ACME, subject=subject, body=body)
    env.start()
    env.run()


INVITE, AGAIN = "Complete your online assessment", "Reminder: complete your online assessment"


def test_repeated_reminders_become_one_task_and_a_confirmation_resolves_them(env: Env) -> None:
    assessments(env, ("a1", "t1", 9, INVITE, "Please complete the assessment. Job ID: R-1001"),
                ("a2", "t2", 5, AGAIN, "Please complete the assessment. Job ID: R-1001"),
                ("a3", "t3", 2, AGAIN, "Please complete the assessment. Job ID: R-1001"),
                ("b1", "t4", 5, INVITE, "Please complete the assessment. Job ID: R-2002"))
    assert {k: read(env, k)["repeated"] for k in ("t1", "t2", "t3", "t4")} == \
        {"t1": True, "t2": True, "t3": False, "t4": False}  # the latest one stands for the task; R-2002 is another
    assert len(env.stored()) == 4  # every message is kept
    env.box.add("done", "t5", env.clock.now, sender=ACME, subject="Assessment completed",
                body="We received your completed assessment for Job ID: R-1001.")
    step(env)
    assert [read(env, k)["state"] for k in ("t1", "t2", "t3", "t4")] == ["informational"] * 3 + ["needs_action"]
    assert [read(env, k)["resolved"] for k in ("t1", "t2", "t3", "t4")] == [True, True, True, False]
    assert (read(env, "t5")["completed"], read(env, "t5")["state"]) == (True, "informational")
    assert read(env, "t4")["completion_hint_at"] is None  # it names another posting

    env.clock.now += days(100)  # the confirmation outlives retention while a kept request rests on it
    with env.factory() as s:
        job = Job(id=uuid.uuid4(), company="Kept Corp", title="Analyst")
        s.add(job)
        s.flush()
        gmail_sync.gmail_matching.link(s, threads(env)["t3"].id, job_id=job.id)
        s.commit()
    env.run()
    assert {"t3", "t5"} <= set(threads(env)) and read(env, "t3")["state"] == "informational"


def test_two_positions_in_one_gmail_conversation_stay_two_tasks(env: Env) -> None:
    """Gmail puts equal subjects from one sender together, even for two applications."""
    assessments(env, ("a1", "t1", 9, INVITE, "Please complete the assessment. Job ID: R-1001"),
                ("b1", "t1", 9, INVITE, "Please complete the assessment. Job ID: R-2002"),
                ("a2", "t2", 5, AGAIN, "Please complete the assessment. Job ID: R-1001"))
    assert read(env, "t1")["repeated"] is False  # the newer reminder covers only one of the two
    env.box.add("done", "t3", env.clock.now, sender="Acme via Tests <no-reply@codesignal.com>",
                subject="Acme received your completed assessment", body="Acme has received your completed assessment.")
    step(env)
    for name in ("t1", "t2"):  # it names the employer but no position: a hint, never a conclusion
        item = read(env, name)
        assert (item["state"], item["resolved"], item["completion_hint_at"] is not None) == ("needs_action", False, True)


def test_a_linked_application_ties_a_confirmation_to_its_reminder(api: TestClient, env: Env) -> None:
    api.post("/api/gmail/sync/start")
    assessments(env, ("a1", "t1", 9, INVITE, "Please complete the coding assessment."),
                ("p1", "t2", 8, "Your online assessment: personality test", "Please complete the personality test."),
                ("done", "t3", 1, "Assessment completed", "We received your completed coding assessment."))
    assert read(env, "t1")["state"] == "needs_action"  # the same employer alone proves nothing
    with env.factory() as s:
        job = Job(id=uuid.uuid4(), company="Zeta", title="Analyst")
        s.add(job)
        s.flush()
        s.add(Application(id=uuid.uuid4(), job_id=job.id, status="applied", applied_date=date(2026, 11, 20)))
        s.commit()
    for name in ("t1", "t2", "t3"):
        assert api.put(f"/api/gmail/conversations/{threads(env)[name].id}/link", json={"job_id": str(job.id)}).status_code == 200
    assert (read(env, "t1")["state"], read(env, "t2")["state"]) == ("informational", "needs_action")  # another kind of test
    with env.factory() as s:
        assert s.scalar(select(Application.status)) == "applied"  # never changed
    done = env.stored()["done"].id  # corrected: not a completion after all
    assert api.post(f"/api/gmail/messages/{done}/classification", json={"category": "confirmation"}).status_code == 200
    assert read(env, "t1")["state"] == "needs_action"
