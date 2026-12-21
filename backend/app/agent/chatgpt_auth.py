"""Sign in with ChatGPT: the documented OAuth contract for open-source / locally hosted apps (authorization code with
PKCE S256, dynamic client registration via `dynamic_agent_client`, ID token verification, refresh, revocation).
Protocol only: storage and state live in services/chatgpt_account.py. No retries; nothing here logs or returns a token.

Reference: developers.openai.com/siwc/token-sharing-open-source (sign-in, accounts and sessions, token reference,
errors and recovery)."""
import base64
import hashlib
import hmac
import http.client
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = "https://auth.openai.com/api/accounts/authorize"
TOKEN_URL = "https://auth.openai.com/api/accounts/oauth/token"
DISCOVERY_URL = ISSUER + "/.well-known/openid-configuration"
RESOURCE = "https://api.openai.com/v1"
DYNAMIC_CLIENT = "dynamic_agent_client"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = ("openid", "profile", "email", "offline_access", "resource.invoke", PLAN_SCOPE)
CALLBACK_PATH = "/auth/callback"  # fixed by the docs; only the loopback port may vary
MANAGE_USAGE_URL = "https://chatgpt.com/settings/usage"
MAX_BODY = 1_000_000
# A refresh token that can never work again: sign in again with the saved issued client id (errors and recovery).
TERMINAL_REFRESH_ERRORS = frozenset({"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                                     "refresh_token_invalidated", "refresh_token_reused"})
MIN_RSA_BITS = 2048
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")

Opener = Callable[..., Any]


class AuthError(Exception):
    """A sign-in, refresh or revocation step failed. `code` is the OAuth/OpenAI error code (safe to store), `status` the
    HTTP status (None = network failure). The message never contains tokens or response bodies."""

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None) -> None:
        super().__init__(message)
        self.code, self.status = code, status

    @property
    def terminal(self) -> bool:
        return self.code in TERMINAL_REFRESH_ERRORS

    @property
    def transient(self) -> bool:
        return self.status is None or self.status >= 500


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def redirect_uri(port: int) -> str:
    return f"http://127.0.0.1:{port}{CALLBACK_PATH}"  # never "localhost" (the docs require 127.0.0.1)


@dataclass(frozen=True)
class Attempt:
    """One authorization attempt's secrets: kept server-side until its callback, then discarded."""

    state: str
    nonce: str
    verifier: str
    redirect_uri: str
    created: float

    @staticmethod
    def new(redirect: str, now: float | None = None) -> "Attempt":
        return Attempt(secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(64), redirect,
                       time.time() if now is None else now)

    @property
    def challenge(self) -> str:
        return b64url(hashlib.sha256(self.verifier.encode()).digest())


def authorize_url(attempt: Attempt, *, host_id: str, client_id: str | None, app_name: str,
                  id_token_hint: str | None = None, login_hint: str | None = None) -> str:
    """First registration: client_id=dynamic_agent_client with agent_name_hint. Reauthorization: the issued client id,
    no agent_name_hint, and the retained ID token / email as hints. Contains no access or refresh token; with an
    id_token_hint it must still never be logged."""
    params = {"client_id": client_id or DYNAMIC_CLIENT, "ext_agent_host_id": host_id, "response_type": "code",
              "redirect_uri": attempt.redirect_uri, "scope": " ".join(SCOPES), "resource": RESOURCE,
              "state": attempt.state, "nonce": attempt.nonce, "code_challenge_method": "S256",
              "code_challenge": attempt.challenge}
    if client_id is None:
        params["agent_name_hint"] = app_name
    else:
        if id_token_hint:
            params["id_token_hint"] = id_token_hint
        if login_hint:
            params["login_hint"] = login_hint
    return AUTHORIZE_URL + "?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)


def _request(opener: Opener, url: str, *, form: dict[str, str] | None = None, timeout: float = 30,
             bearer: str | None = None, unreachable: str = "Couldn't reach OpenAI's sign-in service.") -> tuple[int, dict]:
    """(status, JSON object body). Also used for Google (services/gmail_account.py): `bearer` = an access token."""
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    headers = {"Accept": "application/json"}
    if form is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if bearer is not None:
        headers["Authorization"] = f"Bearer {bearer}"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if form is not None else "GET")
    try:
        with opener(req, timeout=timeout) as res:
            status, raw = res.status, res.read(MAX_BODY)
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            raw = exc.read(MAX_BODY) if exc.fp is not None else b""
        except OSError:
            raw = b""
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
        raise AuthError(unreachable) from None
    try:
        body = json.loads(raw) if raw.strip() else {}
    except ValueError:
        body = {}
    return status, body if isinstance(body, dict) else {}


def _code(body: dict) -> str | None:
    """The error code of an OAuth error body ({"error": "invalid_grant"}) or an OpenAI one ({"error": {"code": ...}})."""
    err = body.get("error")
    if isinstance(err, dict):
        err = err.get("code") or err.get("type")
    return err[:80] if isinstance(err, str) else None


def discovery(opener: Opener) -> dict:
    status, body = _request(opener, DISCOVERY_URL)
    if status != 200 or body.get("issuer") != ISSUER or not isinstance(body.get("jwks_uri"), str):
        raise AuthError("OpenAI's sign-in configuration is unavailable.", status=status)
    return body


def exchange_code(opener: Opener, *, client_id: str, code: str, attempt: Attempt) -> dict:
    status, body = _request(opener, TOKEN_URL, form={
        "grant_type": "authorization_code", "client_id": client_id, "code": code, "code_verifier": attempt.verifier,
        "redirect_uri": attempt.redirect_uri, "resource": RESOURCE})
    if status != 200 or not isinstance(body.get("access_token"), str):
        raise AuthError("The sign-in couldn't be completed.", code=_code(body), status=status)
    return body


def refresh(opener: Opener, *, client_id: str, refresh_token: str, timeout: float = 30) -> dict:
    """`scope` omitted: the grant is retained. The response carries a replacement (rotating) refresh token. `timeout`:
    the whole request (the opener enforces it)."""
    status, body = _request(opener, TOKEN_URL, form={
        "grant_type": "refresh_token", "client_id": client_id, "refresh_token": refresh_token, "resource": RESOURCE},
        timeout=timeout)
    if status != 200 or not isinstance(body.get("access_token"), str):
        raise AuthError("The ChatGPT session couldn't be renewed.", code=_code(body), status=status)
    return body


def revoke(opener: Opener, *, endpoint: str, client_id: str, refresh_token: str) -> None:
    """An empty 200 is success, also for a token that is already invalid."""
    status, body = _request(opener, endpoint, form={"token": refresh_token, "token_type_hint": "refresh_token",
                                                    "client_id": client_id})
    if status != 200:
        raise AuthError("Remote revocation wasn't confirmed.", code=_code(body), status=status)


def verify_id_token(opener: Opener, id_token: str, *, client_id: str, nonce: str, config: dict,
                    now: float | None = None) -> dict:
    """RS256 signature against OpenAI's published JWKS (key by `kid`, at least 2048 bits), then issuer, audience (the
    issued client id), expiry and nonce. Returns the claims."""
    try:
        head_b64, claims_b64, sig_b64 = id_token.split(".")
        header = json.loads(_b64url_decode(head_b64))
        claims = json.loads(_b64url_decode(claims_b64))
        signature = _b64url_decode(sig_b64)
    except (ValueError, TypeError):
        raise AuthError("The ID token is malformed.", code="invalid_id_token") from None
    if not isinstance(header, dict) or not isinstance(claims, dict) or header.get("alg") != "RS256":
        raise AuthError("The ID token uses an unexpected algorithm.", code="invalid_id_token")
    status, jwks = _request(opener, config["jwks_uri"])
    keys = [k for k in jwks.get("keys", []) if isinstance(k, dict) and k.get("kty") == "RSA"
            and k.get("kid") == header.get("kid")]
    if status != 200 or len(keys) != 1:
        raise AuthError("The ID token's signing key isn't published by OpenAI.", code="invalid_id_token")
    try:
        n = int.from_bytes(_b64url_decode(keys[0]["n"]), "big")
        e = int.from_bytes(_b64url_decode(keys[0]["e"]), "big")
    except (KeyError, ValueError, TypeError):
        raise AuthError("OpenAI's signing key is malformed.", code="invalid_id_token") from None
    k = (n.bit_length() + 7) // 8
    if n.bit_length() < MIN_RSA_BITS or e < 3 or len(signature) != k:
        raise AuthError("The ID token signature is invalid.", code="invalid_id_token")
    em = pow(int.from_bytes(signature, "big"), e, n).to_bytes(k, "big")
    digest_info = _SHA256_DIGEST_INFO + hashlib.sha256(f"{head_b64}.{claims_b64}".encode()).digest()
    expected = b"\x00\x01" + b"\xff" * (k - len(digest_info) - 3) + b"\x00" + digest_info  # EMSA-PKCS1-v1_5
    if not hmac.compare_digest(em, expected):
        raise AuthError("The ID token signature is invalid.", code="invalid_id_token")
    now = time.time() if now is None else now
    aud = claims.get("aud")
    if claims.get("iss") != ISSUER or config.get("issuer") != ISSUER:
        raise AuthError("The ID token wasn't issued by OpenAI.", code="invalid_id_token")
    if not (aud == client_id or (isinstance(aud, list) and client_id in aud)):
        raise AuthError("The ID token was issued to another client.", code="invalid_id_token")
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or isinstance(exp, bool) or exp < now - 60:
        raise AuthError("The ID token has expired.", code="invalid_id_token")
    if not isinstance(claims.get("nonce"), str) or not hmac.compare_digest(claims["nonce"], nonce):
        raise AuthError("The ID token doesn't belong to this sign-in.", code="invalid_id_token")
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        raise AuthError("The ID token has no subject.", code="invalid_id_token")
    return claims


def granted_scopes(value: object) -> list[str]:
    return sorted(set(value.replace("+", " ").split())) if isinstance(value, str) else []
