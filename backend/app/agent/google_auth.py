"""Google OAuth 2.0 for the Gmail connection: the web-server flow with PKCE S256 and the client secret, offline access
(a refresh token), refresh, revocation, and Gmail's users.getProfile (the account's address; no message is read).
Protocol only: storage and state live in services/gmail_account.py. No retries; no message contains a token.

References: developers.google.com/identity/protocols/oauth2/web-server,
developers.google.com/workspace/gmail/api/reference/rest/v1/users/getProfile."""
import urllib.parse

from app.agent.chatgpt_auth import Attempt, AuthError, Opener, _request

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"  # the only scope ever requested or accepted
CALLBACK_PATH = "/auth/google/callback"
MANAGE_ACCESS_URL = "https://myaccount.google.com/connections"  # the Google Account's third-party access page
UNREACHABLE = "Couldn't reach Google."
PROFILE_ERRORS = {
    401: "Gmail rejected the access token.",
    403: "Gmail refused access. Check that the Gmail API is enabled in the Google Cloud project and that read access "
         "was granted.",
    429: "Gmail's rate limit was reached. Try again later.",
}


def redirect_uri(port: int) -> str:
    return f"http://localhost:{port}{CALLBACK_PATH}"  # exactly as registered on the OAuth client


def authorize_url(attempt: Attempt, *, client_id: str) -> str:
    """prompt=consent so Google always returns a refresh token; include_granted_scopes is never sent, so the grant holds
    the read-only scope only."""
    params = {"client_id": client_id, "redirect_uri": attempt.redirect_uri, "response_type": "code", "scope": SCOPE,
              "access_type": "offline", "prompt": "consent", "state": attempt.state,
              "code_challenge": attempt.challenge, "code_challenge_method": "S256"}
    return AUTHORIZE_URL + "?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)


def _reason(body: dict) -> str | None:
    """An OAuth error code ({"error": "invalid_grant"}) or a Google API reason ({"error": {"errors": [{"reason"}]}})."""
    err = body.get("error")
    if isinstance(err, dict):
        first = (err.get("errors") or [{}])[0]
        err = (first.get("reason") if isinstance(first, dict) else None) or err.get("status")
    return err[:80] if isinstance(err, str) else None


def exchange_code(opener: Opener, *, client_id: str, client_secret: str, code: str, attempt: Attempt) -> dict:
    status, body = _request(opener, TOKEN_URL, form={
        "grant_type": "authorization_code", "code": code, "client_id": client_id, "client_secret": client_secret,
        "redirect_uri": attempt.redirect_uri, "code_verifier": attempt.verifier}, unreachable=UNREACHABLE)
    if status != 200 or not isinstance(body.get("access_token"), str):
        raise AuthError("Google didn't complete the sign-in.", code=_reason(body), status=status)
    return body


def refresh(opener: Opener, *, client_id: str, client_secret: str, refresh_token: str, timeout: float = 30) -> dict:
    status, body = _request(opener, TOKEN_URL, form={
        "grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": client_id,
        "client_secret": client_secret}, timeout=timeout, unreachable=UNREACHABLE)
    if status != 200 or not isinstance(body.get("access_token"), str):
        raise AuthError("The Gmail session couldn't be renewed.", code=_reason(body), status=status)
    return body


def revoke(opener: Opener, *, token: str) -> None:
    """Revoking the refresh token ends the whole grant. Google answers 400 invalid_token for a token that is already
    invalid: nothing is left to revoke."""
    status, body = _request(opener, REVOKE_URL, form={"token": token}, unreachable=UNREACHABLE)
    if status == 200 or (status == 400 and _reason(body) == "invalid_token"):
        return
    raise AuthError("Google didn't confirm the revocation.", code=_reason(body), status=status)


def profile(opener: Opener, *, access_token: str, timeout: float = 30) -> dict:
    """users.getProfile: the address and mailbox counters (1 quota unit). Reads no message."""
    status, body = _request(opener, PROFILE_URL, bearer=access_token, timeout=timeout, unreachable=UNREACHABLE)
    if status != 200 or not isinstance(body.get("emailAddress"), str):
        raise AuthError(PROFILE_ERRORS.get(status, "Gmail didn't answer as expected."), code=_reason(body),
                        status=status)
    return body
