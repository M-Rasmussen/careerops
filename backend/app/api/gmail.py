"""Gmail settings: the read-only Gmail connection and its sync. Status never returns tokens, the client id or secret.
Every change is a POST (CSRF middleware: X-CareerOps-Request + same origin; Host is already trusted). The OAuth
callback is the one GET that changes state: it is accepted only with the single-use, unexpired `state` of a sign-in
this API started, and its query string is redacted from the access log (app.main). Email is read only by the sync
(services/gmail_sync), which starts when the applicant starts the import."""
import html
import urllib.parse
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.agent import google_auth
from app.config import GmailSettings, get_gmail_settings
from app.db import get_db
from app.services import gmail_account, gmail_sync
from app.services.worker import GMAIL_WAKE

router = APIRouter(tags=["gmail"])
SETTINGS_PATH = "/settings/gmail"
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
PRIVACY_NOTE = (
    "CareerOps asks Google for read-only access (gmail.readonly) and accepts nothing broader. It never sends, deletes, "
    "archives, labels or marks email as read, and never opens links or downloads attachments. Once you start the import "
    "it reads your mail (all labels and archived mail, Spam included, Trash excluded) and keeps only employment-related "
    "messages, encrypted in the CareerOps database; everything else is passed over without being kept. Stored email "
    "and the sign-in tokens are left out of database backups, and email content is never sent to AI providers.")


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
            "sync": gmail_sync.status(session, gmail_sync.utcnow())}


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


@router.get("/api/gmail/messages")
def recent_messages(limit: int = Query(20, ge=1, le=100), session: Session = Depends(get_db),
                    account: gmail_account.GmailAccount = Depends(account_for)) -> list[dict[str, Any]]:
    """The latest stored employment messages (decrypted for display; untrusted text, never interpreted)."""
    return gmail_sync.recent_messages(session, account, limit)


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
