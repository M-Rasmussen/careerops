"""The connected ChatGPT account (Sign in with ChatGPT plan usage): credentials, connection state and model discovery.

Storage: one directory (CHATGPT_STATE_DIR, a dedicated Docker volume), mode 0700, files 0600, written atomically
(temporary file + fsync + rename). Never the database (so never in database backups), never logs, never the frontend.
- host.json          this installation's stable `ext_agent_host_id` (opaque urn:uuid; not a credential)
- registration.json  the issued client id and the verified account (subject, email, name); kept on sign-out
- credentials.json   access, refresh and ID tokens with expiry and granted scopes
- state.json         non-secret flags: needs_reauth, paused (usage limit), last error code
Removed files are overwritten before unlinking.

Refresh tokens rotate, so refreshes are serialized (a thread lock plus an exclusive file lock) and the access token,
expiry, scopes and replacement refresh token are stored together. A refresh, including the wait for another one, ends
by the caller's deadline (the plan-usage request's remaining time, else REFRESH_TIMEOUT); every request goes through
bounded_http, so each one has a whole-request deadline. A terminal refresh error clears the unusable tokens
and asks for a new sign-in with the saved client id (never automatically); a transient one keeps them. Disconnecting
revokes the refresh token remotely (reported when unconfirmed) and keeps the registration and host id."""
import fcntl
import http.client
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

from app.agent import bounded_http
from app.agent import chatgpt_auth as oauth
from app.agent.bounded_http import Deadline, DeadlineExceeded
from app.config import ChatGPTSettings

APP_NAME = "CareerOps"
ATTEMPT_TTL = 10 * 60  # seconds a started sign-in stays valid
MAX_ATTEMPTS = 3  # pending sign-ins kept at once (newest win)
REFRESH_MARGIN = 120  # refresh this many seconds before the access token expires
MODELS_TTL = 10 * 60
REFRESH_TIMEOUT = 30.0  # seconds a refresh may take in all when the caller gives no deadline
LOCK_POLL = 0.05  # seconds between attempts at the file lock while a deadline runs
MODELS_URL = oauth.RESOURCE + "/models"


class AccountError(Exception):
    """A user-facing refusal or failure (safe message). `reason` is stable: not_connected, needs_reauth,
    plan_not_authorized, paused, unavailable, sign_in."""

    def __init__(self, message: str, reason: str, return_to: str | None = None) -> None:
        super().__init__(message)
        self.reason, self.return_to = reason, return_to


class ChatGPTAccount:
    def __init__(self, settings: ChatGPTSettings, opener: oauth.Opener = bounded_http.urlopen,
                 clock: Any = time.time) -> None:
        self.settings, self.opener, self._clock = settings, opener, clock
        self._lock = threading.RLock()
        self._attempts: dict[str, tuple[oauth.Attempt, bool, str]] = {}  # state -> (attempt, reauthorization, return_to)
        self._models: tuple[float, list[dict[str, Any]]] | None = None
        self.sign_in_error: str | None = None  # the last failed sign-in's safe message (shown in AI settings)

    # --- protected files ---

    def _dir(self) -> str:
        try:
            os.makedirs(self.settings.state_dir, mode=0o700, exist_ok=True)
            os.chmod(self.settings.state_dir, 0o700)
        except OSError:
            raise AccountError("The ChatGPT connection storage isn't available (CHATGPT_STATE_DIR isn't writable).",
                               "unavailable") from None
        return self.settings.state_dir

    def _read(self, name: str) -> dict[str, Any] | None:
        path = os.path.join(self._dir(), name)
        try:
            with open(path) as f:
                data = json.load(f)
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise AccountError("The stored ChatGPT connection can't be read. Disconnect and connect again.",
                               "unavailable") from None
        return data if isinstance(data, dict) else None

    def _write(self, name: str, data: dict[str, Any]) -> None:
        directory = self._dir()
        path = os.path.join(directory, name)
        tmp = f"{path}.{secrets.token_hex(4)}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)

    def _remove(self, name: str) -> None:
        path = os.path.join(self._dir(), name)
        try:
            size = os.path.getsize(path)
            with open(path, "r+b") as f:
                f.write(secrets.token_bytes(size))
                f.flush()
                os.fsync(f.fileno())
            os.remove(path)
        except FileNotFoundError:
            pass

    @contextmanager
    def _exclusive(self, deadline: Deadline | None = None) -> Iterator[None]:
        """Serializes credential changes across threads and processes (rotating refresh tokens must never race).
        With a deadline, waiting for the locks ends by it (DeadlineExceeded)."""
        if not self._lock.acquire(timeout=deadline.remaining() if deadline else -1):
            raise DeadlineExceeded("Waited too long for another ChatGPT session refresh")
        try:
            fd = os.open(os.path.join(self._dir(), ".lock"), os.O_WRONLY | os.O_CREAT, 0o600)
            try:
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | (fcntl.LOCK_NB if deadline else 0))
                        break
                    except BlockingIOError:  # another process is refreshing
                        time.sleep(min(LOCK_POLL, deadline.remaining()))  # type: ignore[union-attr]
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
        finally:
            self._lock.release()

    def host_id(self) -> str:
        with self._exclusive():
            rec = self._read("host.json")
            if rec is None or not isinstance(rec.get("ext_agent_host_id"), str):
                rec = {"ext_agent_host_id": f"urn:uuid:{uuid.uuid4()}"}
                self._write("host.json", rec)
            return rec["ext_agent_host_id"]

    def _state(self) -> dict[str, Any]:
        return self._read("state.json") or {}

    def _set_state(self, **changes: Any) -> None:
        self._write("state.json", {k: v for k, v in {**self._state(), **changes}.items() if v is not None})

    # --- sign-in ---

    def start_sign_in(self, return_to: str) -> str:
        """The authorization URL for the browser. A saved registration reauthorizes with its issued client id.
        `return_to`: where the callback sends the browser afterwards (built by the API from its trusted Host)."""
        host = self.host_id()
        reg = self._read("registration.json")
        creds = self._read("credentials.json") or {}
        attempt = oauth.Attempt.new(oauth.redirect_uri(self.settings.callback_port), self._clock())
        with self._lock:
            now = self._clock()
            self._attempts = {s: a for s, a in self._attempts.items() if now - a[0].created < ATTEMPT_TTL}
            while len(self._attempts) >= MAX_ATTEMPTS:
                self._attempts.pop(min(self._attempts, key=lambda s: self._attempts[s][0].created))
            self._attempts[attempt.state] = (attempt, reg is not None, return_to)
            self.sign_in_error = None
        if reg is None:
            return oauth.authorize_url(attempt, host_id=host, client_id=None, app_name=APP_NAME)
        return oauth.authorize_url(attempt, host_id=host, client_id=reg["client_id"], app_name=APP_NAME,
                                   id_token_hint=creds.get("id_token"), login_hint=reg.get("email"))

    def pending(self) -> bool:
        with self._lock:
            now = self._clock()
            return any(now - a[0].created < ATTEMPT_TTL for a in self._attempts.values())

    def complete_sign_in(self, query: dict[str, str]) -> str:
        """Validates the callback (state: known, unexpired, single use), exchanges the code with the PKCE verifier and
        verifies the ID token before storing anything. Returns the attempt's return_to. Raises AccountError
        (reason "sign_in", with return_to when the attempt was known; its message is kept in sign_in_error)."""
        with self._lock:
            entry = self._attempts.pop(query.get("state") or "", None)
        if entry is None or self._clock() - entry[0].created >= ATTEMPT_TTL:
            raise AccountError("This sign-in link has expired or was already used. Start again from AI settings.",
                               "sign_in")
        try:
            self._complete(entry[0], entry[1], query)
        except AccountError as exc:
            self.sign_in_error = str(exc)
            raise AccountError(str(exc), exc.reason, entry[2]) from None
        self.sign_in_error = None
        return entry[2]

    def _complete(self, attempt: oauth.Attempt, reauth: bool, query: dict[str, str]) -> None:
        if "error" in query:
            raise AccountError("ChatGPT access wasn't granted. Nothing was saved.", "sign_in")
        code = query.get("code") or ""
        with self._exclusive():
            reg = self._read("registration.json")
            if not code:
                raise AccountError("The sign-in returned no authorization code. Nothing was saved.", "sign_in")
            returned = query.get("client_id")
            if reg is None:
                if reauth or not (returned or "").startswith("oaiapp_"):
                    raise AccountError("OpenAI didn't complete the app registration. Start again.", "sign_in")
                reg = {"client_id": returned}
                self._write("registration.json", reg)  # saved before the exchange, as the docs ask
            elif returned and returned != reg["client_id"]:
                raise AccountError("The sign-in belongs to a different app registration. Nothing was saved.", "sign_in")
            try:
                config = oauth.discovery(self.opener)
                tokens = oauth.exchange_code(self.opener, client_id=reg["client_id"], code=code, attempt=attempt)
                if not isinstance(tokens.get("id_token"), str):
                    raise oauth.AuthError("No ID token was returned.", code="invalid_id_token")
                claims = oauth.verify_id_token(self.opener, tokens["id_token"], client_id=reg["client_id"],
                                               nonce=attempt.nonce, config=config, now=self._clock())
            except oauth.AuthError as exc:
                raise AccountError(f"{exc} Nothing was saved.", "sign_in") from None
            if reg.get("subject") and reg["subject"] != claims["sub"]:
                raise AccountError("You signed in with a different ChatGPT account than the one CareerOps knows. Use "
                                   "Forget account in AI settings first. Nothing was saved.", "sign_in")
            # RFC 6749 5.1: a token response without `scope` granted exactly the requested scopes (the callback URL's
            # scope parameter is never trusted)
            scopes = oauth.granted_scopes(tokens.get("scope")) or sorted(oauth.SCOPES)
            self._write("registration.json", {
                "client_id": reg["client_id"], "subject": claims["sub"],
                "email": claims.get("email") if isinstance(claims.get("email"), str) else None,
                "name": claims.get("name") if isinstance(claims.get("name"), str) else None})
            self._write("credentials.json", self._token_record(tokens, scopes))
            self._set_state(needs_reauth=False, last_error=None)
            self._models = None

    def _token_record(self, tokens: dict[str, Any], scopes: list[str], previous: dict | None = None) -> dict[str, Any]:
        now = self._clock()
        expires_in = tokens.get("expires_in")
        expires_in = expires_in if isinstance(expires_in, int) and not isinstance(expires_in, bool) and expires_in > 0 else 3600
        earliest = tokens.get("earliest_refresh_at")
        return {"access_token": tokens["access_token"],
                "refresh_token": tokens.get("refresh_token") or (previous or {}).get("refresh_token"),
                "id_token": tokens.get("id_token") or (previous or {}).get("id_token"),
                "expires_at": now + expires_in, "earliest_refresh_at": earliest if isinstance(earliest, (int, float)) else None,
                "scopes": scopes, "saved_at": now}

    # --- use ---

    def access_token(self, timeout: float | None = None) -> str:
        """A valid access token, refreshed when it is about to expire (serialized). The refresh, waiting for another
        one included, takes at most `timeout` seconds (else REFRESH_TIMEOUT). Raises AccountError."""
        creds = self._usable_credentials()
        if not self._expiring(creds):
            return creds["access_token"]
        deadline = Deadline(REFRESH_TIMEOUT if timeout is None else timeout)
        try:
            return self._refresh(deadline)
        except DeadlineExceeded:
            raise AccountError("The ChatGPT session couldn't be renewed in time. Try again later.", "unavailable") from None

    def _refresh(self, deadline: Deadline) -> str:
        with self._exclusive(deadline):
            creds = self._usable_credentials()  # another thread or process may have refreshed meanwhile
            if not self._expiring(creds):
                return creds["access_token"]
            reg = self._read("registration.json") or {}
            if not creds.get("refresh_token") or not reg.get("client_id"):
                self._terminal("missing_refresh_token", creds)
            try:
                tokens = oauth.refresh(self.opener, client_id=reg["client_id"], refresh_token=creds["refresh_token"],
                                       timeout=deadline.remaining())
            except oauth.AuthError as exc:
                if exc.terminal:
                    self._terminal(exc.code or "refresh_failed", creds)
                self._set_state(last_error=exc.code or ("unreachable" if exc.status is None else f"http_{exc.status}"))
                if exc.code == "invalid_client":
                    raise AccountError("OpenAI rejected this app's registration (invalid_client). Disconnect and "
                                       "forget the account, then connect again.", "unavailable") from None
                raise AccountError("The ChatGPT session couldn't be renewed right now. Try again later.",
                                   "unavailable") from None
            scopes = oauth.granted_scopes(tokens.get("scope")) or creds.get("scopes", [])
            record = self._token_record(tokens, scopes, creds)
            self._write("credentials.json", record)  # access, expiry, scopes and the rotated refresh token together
            self._set_state(last_error=None)
            return record["access_token"]

    def _usable_credentials(self) -> dict[str, Any]:
        if self._state().get("needs_reauth"):
            raise AccountError("The ChatGPT connection needs you to sign in again (Continue with ChatGPT).", "needs_reauth")
        creds = self._read("credentials.json")
        if creds is None or not creds.get("access_token"):
            raise AccountError("No ChatGPT account is connected.", "not_connected")
        return creds

    def _expiring(self, creds: dict[str, Any]) -> bool:
        now = self._clock()
        if creds.get("earliest_refresh_at") and now < creds["earliest_refresh_at"] and now < creds["expires_at"] - 5:
            return False
        return now >= creds["expires_at"] - REFRESH_MARGIN

    def _terminal(self, code: str, creds: dict[str, Any]) -> None:
        """The refresh token can never work again: drop the unusable tokens (the ID token stays as the reauthorization
        hint) and require a new sign-in. Never retried or reauthorized automatically."""
        self._write("credentials.json", {"id_token": creds.get("id_token"), "scopes": creds.get("scopes", [])})
        self._set_state(needs_reauth=True, last_error=code)
        raise AccountError("The ChatGPT session ended. Sign in again with Continue with ChatGPT.", "needs_reauth")

    def require_reauth(self, code: str) -> None:
        """The API rejected the session (invalid_user): drop the tokens and ask for a new sign-in (never automatic)."""
        with self._exclusive():
            try:
                self._terminal(code, self._read("credentials.json") or {})
            except AccountError:
                pass

    def check_usable(self) -> None:
        """Before any plan-usage request: connected, plan usage granted, not paused. Raises AccountError."""
        creds = self._usable_credentials()
        if oauth.PLAN_SCOPE not in creds.get("scopes", []):
            raise AccountError("This ChatGPT connection isn't allowed to use your ChatGPT plan. Continue with ChatGPT "
                               "again and grant plan usage.", "plan_not_authorized")
        if self._state().get("paused"):
            raise AccountError("ChatGPT plan usage is paused because a usage limit was reached. Check Manage usage, "
                               "then resume it in AI settings.", "paused")

    def pause(self, reason: str) -> None:
        with self._exclusive():
            self._set_state(paused=True, paused_reason=reason[:60], paused_at=self._clock())

    def resume(self) -> None:
        with self._exclusive():
            state = {k: v for k, v in self._state().items() if k not in ("paused", "paused_reason", "paused_at")}
            self._write("state.json", state)

    def models(self, *, force: bool = False) -> list[dict[str, Any]]:
        """The signed-in account's own catalog (visibility "list", the server's order): slug, display name and the
        reasoning levels it advertises. Cached for 10 minutes."""
        with self._lock:
            if not force and self._models and self._clock() - self._models[0] < MODELS_TTL:
                return self._models[1]
        token = self.access_token()
        req = urllib.request.Request(MODELS_URL, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
        try:
            with self.opener(req, timeout=30) as res:
                body = json.loads(res.read(4_000_000))
        except urllib.error.HTTPError as exc:
            raise AccountError(f"ChatGPT models couldn't be listed (HTTP {exc.code}).", "unavailable") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, http.client.HTTPException):
            raise AccountError("ChatGPT models couldn't be listed.", "unavailable") from None
        items = body.get("models") if isinstance(body, dict) else None
        listed = [{"slug": m["slug"], "display_name": m.get("display_name") or m["slug"],
                   "reasoning_levels": _levels(m.get("supported_reasoning_levels"))}
                  for m in items or [] if isinstance(m, dict) and m.get("visibility") == "list" and isinstance(m.get("slug"), str)]
        with self._lock:
            self._models = (self._clock(), listed)
        return listed

    def model(self, slug: str) -> dict[str, Any] | None:
        return next((m for m in self.models() if m["slug"] == slug), None)

    # --- disconnect ---

    def disconnect(self, *, forget: bool = False) -> str:
        """Stops plan usage: revokes the refresh token (one retry on a network/5xx failure), then removes the tokens.
        Keeps the registration (unless `forget`) and the host id. Returns confirmed / not_confirmed / not_needed."""
        with self._exclusive():
            creds = self._read("credentials.json") or {}
            reg = self._read("registration.json") or {}
            outcome = "not_needed"
            if creds.get("refresh_token") and reg.get("client_id"):
                outcome = "not_confirmed"
                for _ in range(2):
                    try:
                        endpoint = oauth.discovery(self.opener).get("revocation_endpoint")
                        if not isinstance(endpoint, str):
                            break
                        oauth.revoke(self.opener, endpoint=endpoint, client_id=reg["client_id"],
                                     refresh_token=creds["refresh_token"])
                        outcome = "confirmed"
                        break
                    except oauth.AuthError as exc:
                        if not exc.transient:
                            break
            self._remove("credentials.json")
            if forget:
                self._remove("registration.json")
            self._set_state(needs_reauth=False, last_error=None if outcome != "not_confirmed" else "revocation_unconfirmed")
            self._models = None
            return outcome

    # --- status (no secrets) ---

    def status(self) -> dict[str, Any]:
        state, reg = self._state(), self._read("registration.json") or {}
        creds = self._read("credentials.json") or {}
        connected = bool(creds.get("access_token")) and not state.get("needs_reauth")
        return {
            "state": "connected" if connected else "needs_reauth" if state.get("needs_reauth") else "not_connected",
            "account": {"email": reg.get("email"), "name": reg.get("name")} if reg.get("subject") else None,
            "registered": bool(reg.get("client_id")),
            "plan_usage_authorized": connected and oauth.PLAN_SCOPE in creds.get("scopes", []),
            "paused": bool(state.get("paused")), "paused_reason": state.get("paused_reason"),
            "last_error": state.get("last_error"), "pending_sign_in": self.pending(),
            "sign_in_error": self.sign_in_error,
        }


def _levels(value: object) -> list[str]:
    """Reasoning levels as advertised: strings, or objects naming one (`effort` / `level` / `id`)."""
    out: list[str] = []
    for item in value if isinstance(value, list) else []:
        name = item if isinstance(item, str) else next(
            (item[k] for k in ("effort", "level", "id") if isinstance(item, dict) and isinstance(item.get(k), str)), None)
        if name and name not in out:
            out.append(name[:20])
    return out


_accounts: dict[str, ChatGPTAccount] = {}
_accounts_lock = threading.Lock()


def get_account(settings: ChatGPTSettings) -> ChatGPTAccount:
    """One account object per state directory (its in-memory sign-in attempts and locks are shared by every caller)."""
    with _accounts_lock:
        account = _accounts.get(settings.state_dir)
        if account is None or account.settings != settings:
            account = _accounts[settings.state_dir] = ChatGPTAccount(settings)
        return account
