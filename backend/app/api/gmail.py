"""Gmail settings: the read-only Gmail connection and its sync. Status never returns tokens, the client id or secret.
Every change is a POST (CSRF middleware: X-CareerOps-Request + same origin; Host is already trusted). The OAuth
callback is the one GET that changes state: it is accepted only with the single-use, unexpired `state` of a sign-in
this API started, and its query string is redacted from the access log (app.main). Email is read only by the sync
(services/gmail_sync), which starts when the applicant starts the import."""
import html
import urllib.parse
import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, model_validator
from sqlalchemy.orm import Session

from app.agent import google_auth
from app.config import GmailSettings, get_gmail_settings
from app.db import get_db
from app.schemas import JobCreate
from app.services import gmail_account, gmail_matching, gmail_sync, gmail_tasks, gmail_tracking
from app.services.worker import GMAIL_WAKE

router = APIRouter(tags=["gmail"])
SETTINGS_PATH = "/settings/gmail"
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
PRIVACY_NOTE = (
    "CareerOps asks Google for read-only access (gmail.readonly) and accepts nothing broader. It never sends, deletes, "
    "archives, labels or marks email as read, and never opens links or downloads attachments. Once you start the import "
    "it reads your mail (all labels and archived mail, Spam included, Trash excluded) and keeps only employment-related "
    "messages, encrypted in the CareerOps database; everything else is passed over without being kept. Of those it "
    "keeps only who wrote, the subject, a short excerpt and any stated deadline or interview time, sorted by fixed "
    "rules on this server, and links conversations to your applications and saved jobs only on clear evidence. "
    "Informational and dismissed conversations are deleted 90 days after their latest message unless linked. "
    "Stored email and the sign-in tokens are left out of database backups, and email content is never sent to AI "
    "providers.")


def account_for(settings: GmailSettings = Depends(get_gmail_settings)) -> gmail_account.GmailAccount:
    return gmail_account.get_account(settings)


def _refusal(exc: gmail_account.GmailError) -> HTTPException:
    return HTTPException(409 if exc.reason in ("not_configured", "not_connected", "needs_reauth", "unreadable") else 502,
                         str(exc))


class DisconnectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    delete_data: bool = False  # also delete every stored Gmail message and the sync state


def _status(account: gmail_account.GmailAccount, session: Session) -> dict[str, Any]:
    try:
        status = account.status()
    except gmail_account.GmailError as exc:
        raise HTTPException(503, str(exc)) from None
    return {**status, "access": "read_only", "redirect_uri": google_auth.redirect_uri(account.settings.callback_port),
            "manage_access_url": google_auth.MANAGE_ACCESS_URL, "privacy": PRIVACY_NOTE,
            "sync": gmail_sync.status(session, gmail_sync.utcnow()),
            "tracking": {**gmail_tracking.counts(session), "links": gmail_matching.counts(session)}}


class TargetBody(BaseModel):
    """A saved job (and its application, if any) or a discovered posting."""
    model_config = ConfigDict(extra="forbid")
    job_id: uuid.UUID | None = None
    discovered_job_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _one(self) -> "TargetBody":
        if (self.job_id is None) == (self.discovered_job_id is None):
            raise ValueError("Give a job_id or a discovered_job_id.")
        return self


class StateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: Literal["needs_action", "reply_sent", "waiting_for_employer", "informational", "handled", "dismissed"]


class HideBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seen: AwareDatetime | None = None  # the conversation's last_message_at as shown when it was hidden


class ClassificationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: Literal["offer", "interview", "assessment", "request", "rejection", "confirmation", "outreach",
                      "follow_up", "uncertain"] | None  # None = automatic again
    action: Literal["reply", "task"] | None = None


def _sealer(account: gmail_account.GmailAccount) -> tuple[Any, str | None]:
    try:
        sealer = account.data_sealer()
    except gmail_account.GmailError:
        sealer = None
    return sealer, (account.status().get("account") or {}).get("email")


def _settle(session: Session, account: gmail_account.GmailAccount) -> None:
    """After a link or a correction: which requests are completed or repeated can depend on it. It locks every
    conversation, so callers take the sync state's lock before anything else, as the sync does (no deadlock)."""
    gmail_tasks.settle(session, _sealer(account)[0], gmail_sync.utcnow())


def _with_links(session: Session, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    links = gmail_matching.summaries(session, [uuid.UUID(i["id"]) for i in items])
    return [{**i, **links[uuid.UUID(i["id"])]} for i in items]


@router.get("/api/gmail")
def gmail_status(session: Session = Depends(get_db),
                 account: gmail_account.GmailAccount = Depends(account_for)) -> dict[str, Any]:
    return _status(account, session)


@router.post("/api/gmail/sync/start")
def start_sync(session: Session = Depends(get_db),
               account: gmail_account.GmailAccount = Depends(account_for)) -> dict[str, Any]:
    """The applicant's go-ahead: imports the last 30 days now, then syncs every 15 minutes."""
    if not account.connected():
        raise HTTPException(409, "Connect Gmail first.")
    gmail_sync.start(session, gmail_sync.utcnow())
    session.commit()
    GMAIL_WAKE.set()
    return _status(account, session)


@router.post("/api/gmail/sync", status_code=202)
def sync_now(session: Session = Depends(get_db),
             account: gmail_account.GmailAccount = Depends(account_for)) -> dict[str, Any]:
    if not account.connected():
        raise HTTPException(409, "Connect Gmail first.")
    try:
        gmail_sync.request_sync(session, gmail_sync.utcnow())
    except gmail_sync.NotReady as exc:
        raise HTTPException(409, str(exc)) from None
    session.commit()
    GMAIL_WAKE.set()
    return _status(account, session)


@router.post("/api/gmail/sync/pause")
def pause_sync(session: Session = Depends(get_db),
               account: gmail_account.GmailAccount = Depends(account_for)) -> dict[str, Any]:
    """Stops syncing (a run in progress stops at its next step); stored email is kept."""
    gmail_sync.pause(session)
    session.commit()
    return _status(account, session)


@router.post("/api/gmail/sync/warning/dismiss")
def dismiss_warning(session: Session = Depends(get_db),
                    account: gmail_account.GmailAccount = Depends(account_for)) -> dict[str, Any]:
    gmail_sync.dismiss_warning(session)
    session.commit()
    return _status(account, session)


@router.get("/api/gmail/conversations")
def conversations(state: str = Query("", max_length=200), limit: int = Query(50, ge=1, le=200),
                  job_id: uuid.UUID | None = None, q: str = Query("", max_length=200), hidden: bool | None = None,
                  session: Session = Depends(get_db),
                  account: gmail_account.GmailAccount = Depends(account_for)) -> list[dict[str, Any]]:
    """Employment conversations, most urgent first (decrypted for display; untrusted text, never interpreted).
    `state`: a comma-separated list of action states (empty = all). `job_id`: only those linked to, or suggested for,
    that saved job / application. `hidden`: only those hidden from the Dashboard (true) or not (false). `q`: only those whose subject, excerpt or counterpart contains it (case ignored)."""
    states = [s for s in state.split(",") if s]
    if any(s not in gmail_tracking.STATES for s in states):
        raise HTTPException(422, "Unknown conversation state.")
    sealer, email = _sealer(account)
    threads = gmail_matching.threads_for_job(session, job_id) if job_id else None
    needle = q.strip().casefold()
    # shortcut: text search decrypts every conversation in memory (fine for hundreds); a search index if it grows
    found = gmail_tracking.conversations(session, sealer, email, states, 100_000 if needle else limit, thread_ids=threads,
                                         hidden=hidden)
    if needle:
        found = [c for c in found if needle in " ".join(filter(None, (
            c["subject"], c["excerpt"], *(c["counterpart"] or {}).values()))).casefold()][:limit]
    return _with_links(session, found)


@router.get("/api/gmail/link-targets")
def link_targets(q: str = Query("", max_length=200), limit: int = Query(20, ge=1, le=50),
                 session: Session = Depends(get_db)) -> list[dict[str, Any]]:
    """Jobs a conversation can be linked to: applications and saved jobs, and open discovered postings matching `q`."""
    return gmail_matching.search(session, q.strip(), limit)


@router.get("/api/gmail/conversations/{thread_id}")
def conversation(thread_id: uuid.UUID, session: Session = Depends(get_db),
                 account: gmail_account.GmailAccount = Depends(account_for)) -> dict[str, Any]:
    """One conversation with every message (each as classified and corrected) and its link, suggestions and rejected
    targets."""
    sealer, email = _sealer(account)
    found = gmail_tracking.conversations(session, sealer, email, None, 1, thread_id=thread_id)
    if not found:
        raise HTTPException(404, "No such conversation.")
    return {**_with_links(session, found)[0],
            "messages": gmail_tracking.messages(session, sealer, email, thread_id)}


@router.put("/api/gmail/conversations/{thread_id}/link")
def link(thread_id: uuid.UUID, body: TargetBody, session: Session = Depends(get_db),
         account: gmail_account.GmailAccount = Depends(account_for)) -> dict[str, Any]:
    """Links the conversation to a job or application (replacing any link). Never changes the application."""
    try:
        gmail_sync.lock_state(session)
        gmail_matching.link(session, thread_id, job_id=body.job_id, discovered_job_id=body.discovered_job_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    _settle(session, account)
    session.commit()
    return gmail_matching.summaries(session, [thread_id])[thread_id]


@router.delete("/api/gmail/conversations/{thread_id}/link")
def unlink(thread_id: uuid.UUID, session: Session = Depends(get_db),
           account: gmail_account.GmailAccount = Depends(account_for)) -> dict[str, Any]:
    """Removes the link; that job is never linked or suggested automatically again for this conversation."""
    try:
        gmail_sync.lock_state(session)
        gmail_matching.unlink(session, thread_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    _settle(session, account)
    session.commit()
    return gmail_matching.summaries(session, [thread_id])[thread_id]


@router.post("/api/gmail/conversations/{thread_id}/reject")
def reject(thread_id: uuid.UUID, body: TargetBody, session: Session = Depends(get_db)) -> dict[str, Any]:
    """"Not this one": a suggested job is never suggested or linked automatically again for this conversation."""
    try:
        gmail_matching.reject(session, thread_id, job_id=body.job_id, discovered_job_id=body.discovered_job_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    session.commit()
    return gmail_matching.summaries(session, [thread_id])[thread_id]


@router.post("/api/gmail/conversations/{thread_id}/lead", status_code=201)
def save_lead(thread_id: uuid.UUID, body: JobCreate, session: Session = Depends(get_db),
              account: gmail_account.GmailAccount = Depends(account_for)) -> dict[str, Any]:
    """Saves a job lead (Saved jobs) from the conversation and links it. No application is created."""
    try:
        gmail_sync.lock_state(session)
        job_id = gmail_matching.save_lead(session, thread_id, body)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    _settle(session, account)
    session.commit()
    return {"job_id": str(job_id), **gmail_matching.summaries(session, [thread_id])[thread_id]}


@router.post("/api/gmail/conversations/{thread_id}/state")
def set_state(thread_id: uuid.UUID, body: StateBody, session: Session = Depends(get_db)) -> dict[str, str]:
    """Corrects the conversation's state; it holds until a newer incoming message. Applications are never changed."""
    try:
        state = gmail_tracking.decide(session, thread_id, body.state, gmail_sync.utcnow())
    except LookupError:
        raise HTTPException(404, "No such conversation.") from None
    session.commit()
    return {"state": state}


@router.post("/api/gmail/messages/{message_id}/classification")
def correct_message(message_id: uuid.UUID, body: ClassificationBody,
                    session: Session = Depends(get_db),
                    account: gmail_account.GmailAccount = Depends(account_for)) -> dict[str, Any]:
    """Corrects a received message's category and what it asks (null category = automatic again)."""
    try:
        gmail_sync.lock_state(session)
        gmail_tracking.correct_message(session, message_id, body.category, body.action, gmail_sync.utcnow())
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    _settle(session, account)
    session.commit()
    return {"ok": True}


@router.post("/api/gmail/conversations/{thread_id}/hide")
def hide(thread_id: uuid.UUID, body: HideBody | None = None, session: Session = Depends(get_db)) -> dict[str, bool]:
    """Hides the conversation from the Dashboard until a newer incoming message. Its state, link and history stay, and
    nothing changes in Gmail."""
    return _hide(session, thread_id, True, body.seen if body else None)


@router.post("/api/gmail/conversations/{thread_id}/unhide")
def unhide(thread_id: uuid.UUID, session: Session = Depends(get_db)) -> dict[str, bool]:
    return _hide(session, thread_id, False, None)


def _hide(session: Session, thread_id: uuid.UUID, hidden: bool, seen: datetime | None) -> dict[str, bool]:
    try:
        now_hidden = gmail_tracking.hide(session, thread_id, hidden, seen, gmail_sync.utcnow())
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    session.commit()
    return {"hidden": now_hidden}


@router.post("/api/gmail/conversations/{thread_id}/{action}")
def decide(thread_id: uuid.UUID, action: Literal["handled", "dismiss", "reopen"],
           session: Session = Depends(get_db)) -> dict[str, str]:
    """The applicant marks a conversation handled (the request is done) or dismissed (not relevant), or reopens it.
    A newer incoming message reopens it by itself. Applications are never changed."""
    try:
        state = gmail_tracking.decide(session, thread_id, "dismissed" if action == "dismiss" else action,
                                      gmail_sync.utcnow())
    except LookupError:
        raise HTTPException(404, "No such conversation.") from None
    session.commit()
    return {"state": state}


@router.post("/api/gmail/connect")
def connect(request: Request, account: gmail_account.GmailAccount = Depends(account_for)) -> dict[str, str]:
    """Starts a sign-in: the browser goes to the returned URL. The return address is this request's own (trusted) Host."""
    return_to = f"http://{request.headers['host'].lower()}{SETTINGS_PATH}"
    try:
        return {"authorization_url": account.start_sign_in(return_to)}
    except gmail_account.GmailError as exc:
        raise HTTPException(409 if exc.reason == "not_configured" else 503, str(exc)) from None


@router.post("/api/gmail/check")
def check(session: Session = Depends(get_db),
          account: gmail_account.GmailAccount = Depends(account_for)) -> dict[str, Any]:
    """Verifies the connection with Gmail's profile endpoint (the address only), renewing the session if needed."""
    try:
        account.check()
    except gmail_account.GmailError as exc:
        raise _refusal(exc) from None
    return _status(account, session)


@router.post("/api/gmail/disconnect")
def disconnect(body: DisconnectBody | None = None, session: Session = Depends(get_db),
               account: gmail_account.GmailAccount = Depends(account_for)) -> dict[str, Any]:
    """Stops any sync first (a running worker can't write any more), optionally deletes all Gmail data, then revokes
    the grant at Google and removes the credentials. Applications, jobs and documents are never touched."""
    delete_data = bool(body and body.delete_data)
    gmail_sync.stop(session, delete_data=delete_data)
    session.commit()
    try:
        return {"revocation": account.disconnect(), "deleted": delete_data}
    except gmail_account.GmailError as exc:
        raise _refusal(exc) from None


@router.get(google_auth.CALLBACK_PATH, include_in_schema=False)
def callback(request: Request, account: gmail_account.GmailAccount = Depends(account_for)) -> Response:
    query = {k: v for k, v in request.query_params.items()}
    outcome: Literal["connected", "failed"] = "connected"
    try:
        return_to: str | None = account.complete_sign_in(query)
    except gmail_account.GmailError as exc:
        outcome, return_to = "failed", exc.return_to
        if return_to is None:
            page = (f"<!doctype html><meta charset=utf-8><title>CareerOps</title><p>{html.escape(str(exc))}</p>"
                    "<p>Return to CareerOps and open Gmail settings.</p>")
            return HTMLResponse(page, status_code=400, headers=NO_STORE)
    return RedirectResponse(f"{return_to}?{urllib.parse.urlencode({'gmail': outcome})}", status_code=303,
                            headers=NO_STORE)
