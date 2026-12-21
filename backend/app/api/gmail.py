"""Gmail settings: the read-only Gmail connection. Status never returns tokens, the client id or secret. Connect / check
/ disconnect are state-changing POSTs (CSRF middleware: X-CareerOps-Request + same origin; Host is already trusted).
The OAuth callback is the one GET that changes state: it is accepted only with the single-use, unexpired `state` of a
sign-in this API started, and its query string is redacted from the access log (app.main). Nothing here reads email."""
import html
import urllib.parse
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.agent import google_auth
from app.config import GmailSettings, get_gmail_settings
from app.services import gmail_account

router = APIRouter(tags=["gmail"])
SETTINGS_PATH = "/settings/gmail"
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
PRIVACY_NOTE = (
    "CareerOps asks Google for read-only access (gmail.readonly) and accepts nothing broader. It can never send, delete, "
    "archive, label or mark email as read. For now it reads only your Gmail address, to show which account is "
    "connected: no email is read, stored or synced yet. The sign-in tokens are encrypted on this computer's CareerOps "
    "server, outside the database and its backups, and never reach the browser. Email content is never sent to AI "
    "providers.")


def account_for(settings: GmailSettings = Depends(get_gmail_settings)) -> gmail_account.GmailAccount:
    return gmail_account.get_account(settings)


def _refusal(exc: gmail_account.GmailError) -> HTTPException:
    return HTTPException(409 if exc.reason in ("not_configured", "not_connected", "needs_reauth", "unreadable") else 502,
                         str(exc))


def _status(account: gmail_account.GmailAccount) -> dict[str, Any]:
    try:
        status = account.status()
    except gmail_account.GmailError as exc:
        raise HTTPException(503, str(exc)) from None
    return {**status, "access": "read_only", "redirect_uri": google_auth.redirect_uri(account.settings.callback_port),
            "manage_access_url": google_auth.MANAGE_ACCESS_URL, "sync_enabled": False, "privacy": PRIVACY_NOTE}


@router.get("/api/gmail")
def gmail_status(account: gmail_account.GmailAccount = Depends(account_for)) -> dict[str, Any]:
    return _status(account)


@router.post("/api/gmail/connect")
def connect(request: Request, account: gmail_account.GmailAccount = Depends(account_for)) -> dict[str, str]:
    """Starts a sign-in: the browser goes to the returned URL. The return address is this request's own (trusted) Host."""
    return_to = f"http://{request.headers['host'].lower()}{SETTINGS_PATH}"
    try:
        return {"authorization_url": account.start_sign_in(return_to)}
    except gmail_account.GmailError as exc:
        raise HTTPException(409 if exc.reason == "not_configured" else 503, str(exc)) from None


@router.post("/api/gmail/check")
def check(account: gmail_account.GmailAccount = Depends(account_for)) -> dict[str, Any]:
    """Verifies the connection with Gmail's profile endpoint (the address only), renewing the session if needed."""
    try:
        account.check()
    except gmail_account.GmailError as exc:
        raise _refusal(exc) from None
    return _status(account)


@router.post("/api/gmail/disconnect")
def disconnect(account: gmail_account.GmailAccount = Depends(account_for)) -> dict[str, str]:
    try:
        return {"revocation": account.disconnect()}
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
