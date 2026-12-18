"""AI settings: the ChatGPT account connection (Sign in with ChatGPT). Status never returns tokens or the client id.
Connect / disconnect / resume are state-changing POSTs (CSRF middleware: X-CareerOps-Request + same origin; Host is
already trusted). The OAuth callback is the one GET that changes state: it is accepted only with the single-use,
unexpired `state` of a sign-in this API started, and its query string is redacted from the access log (app.main)."""
import html
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.agent import chatgpt_auth
from app.config import GenerationSettings, get_generation_settings
from app.db import get_db
from app.services import ai_usage, chatgpt_account

router = APIRouter(tags=["ai"])
SETTINGS_PATH = "/settings/ai"
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
PRIVACY_NOTE = (
    "OpenAI's Sign in with ChatGPT documentation doesn't say how prompts and answers sent with ChatGPT plan usage are "
    "retained, whether they are used for training, or whether your ChatGPT data controls apply. CareerOps sends "
    "store: false, which is not documented as zero retention. Plan usage for résumés, the Career assistant and other "
    "applicant data stays off until CHATGPT_APPLICANT_DATA_ENABLED is set.")


def account_for(settings: GenerationSettings = Depends(get_generation_settings)) -> chatgpt_account.ChatGPTAccount:
    return chatgpt_account.get_account(settings.chatgpt)


class Disconnect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    forget: bool = False  # also forget the app registration and account (connect as a new installation next time)


def _refusal(exc: chatgpt_account.AccountError) -> HTTPException:
    return HTTPException(409 if exc.reason in ("not_connected", "needs_reauth", "plan_not_authorized", "paused") else 502,
                         str(exc))


@router.get("/api/ai/chatgpt")
def chatgpt_status(session: Session = Depends(get_db), settings: GenerationSettings = Depends(get_generation_settings),
                   account: chatgpt_account.ChatGPTAccount = Depends(account_for)) -> dict[str, Any]:
    try:
        status = account.status()
    except chatgpt_account.AccountError as exc:
        raise HTTPException(503, str(exc)) from None
    models: list[dict[str, Any]] = []
    models_error = None
    if status["plan_usage_authorized"]:
        try:
            models = account.models()
        except chatgpt_account.AccountError as exc:
            models_error = str(exc)
            status = account.status()  # a terminal refresh failure has just changed the state
    listed = {m["slug"] for m in models}
    return {
        **status,
        "models": models, "models_error": models_error,
        "configured_models": [{"id": m.id, "model": m.model, "in_account": m.model in listed}
                              for m in settings.models if m.subscription],
        "applicant_data_enabled": settings.chatgpt.applicant_data_enabled,
        "requests_today": ai_usage.subscription_requests(session, datetime.now(timezone.utc)),
        "max_requests_per_day": settings.chatgpt.max_requests_per_day,
        "deadline_seconds": settings.chatgpt.deadline_seconds,
        "max_output_chars": settings.chatgpt.max_output_chars,
        "manage_usage_url": chatgpt_auth.MANAGE_USAGE_URL,
        "redirect_uri": chatgpt_auth.redirect_uri(settings.chatgpt.callback_port),
        "privacy": PRIVACY_NOTE,
    }


@router.post("/api/ai/chatgpt/connect")
def connect(request: Request, account: chatgpt_account.ChatGPTAccount = Depends(account_for)) -> dict[str, str]:
    """Starts a sign-in: the browser goes to the returned URL. The return address is this request's own (trusted) Host."""
    return_to = f"http://{request.headers['host'].lower()}{SETTINGS_PATH}"
    try:
        return {"authorization_url": account.start_sign_in(return_to)}
    except (chatgpt_account.AccountError, OSError):
        raise HTTPException(503, "The ChatGPT connection storage isn't available.") from None


@router.post("/api/ai/chatgpt/disconnect")
def disconnect(body: Disconnect, account: chatgpt_account.ChatGPTAccount = Depends(account_for)) -> dict[str, str]:
    try:
        return {"revocation": account.disconnect(forget=body.forget)}
    except chatgpt_account.AccountError as exc:
        raise _refusal(exc) from None


@router.post("/api/ai/chatgpt/resume")
def resume(account: chatgpt_account.ChatGPTAccount = Depends(account_for)) -> dict[str, bool]:
    """Resumes plan usage after a usage-limit pause (the applicant's decision; never automatic)."""
    account.resume()
    return {"paused": False}


@router.get(chatgpt_auth.CALLBACK_PATH, include_in_schema=False)
def callback(request: Request, account: chatgpt_account.ChatGPTAccount = Depends(account_for)) -> Response:
    query = {k: v for k, v in request.query_params.items()}
    outcome: Literal["connected", "failed"] = "connected"
    try:
        return_to: str | None = account.complete_sign_in(query)
    except chatgpt_account.AccountError as exc:
        outcome, return_to = "failed", exc.return_to
        if return_to is None:
            page = (f"<!doctype html><meta charset=utf-8><title>CareerOps</title><p>{html.escape(str(exc))}</p>"
                    "<p>Return to CareerOps and open AI settings.</p>")
            return HTMLResponse(page, status_code=400, headers=NO_STORE)
    target = f"{return_to}?{urllib.parse.urlencode({'chatgpt': outcome})}"
    return RedirectResponse(target, status_code=303, headers=NO_STORE)
