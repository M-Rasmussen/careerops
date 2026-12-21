"""The Gmail connection (read-only): sign-in, encrypted credentials, refresh, connection check and disconnect.

Storage: GMAIL_STATE_DIR (the careerops_gmail volume; never the database, its backups, logs or the browser) through
services/protected_files (directory 0700, file 0600, atomic writes, overwritten on removal). One file, connection.bin,
sealed with AES-256-GCM (services/encryption, purpose PURPOSE, context = the file name). It holds the refresh and
access tokens with their expiry, the account's address, the connected/checked times, needs_reauth and the last error
code. Without the right GMAIL_ENCRYPTION_KEY it can't be opened: the state is "unreadable", and Disconnect removes it.

Only the read-only scope is accepted: a sign-in whose token lacks it, grants anything more or has no refresh token is
refused, and its grant is revoked. Refreshes are serialized (a thread lock plus a file lock). A terminal refresh error
(invalid_grant: revoked, expired or the password changed) clears the tokens and asks for a new connection, never
automatically. This phase calls users.getProfile only; no message is read."""
import json
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from app.agent import bounded_http
from app.agent import google_auth as google
from app.agent.chatgpt_auth import Attempt, AuthError, Opener
from app.config import GmailSettings
from app.services import encryption, protected_files

FILE = "connection.bin"
PURPOSE = "careerops gmail credentials v1"
DATA_PURPOSE = "careerops gmail data v1"  # stored email content (services/gmail_sync)
LOOKUP_PURPOSE = "careerops gmail lookup v1"  # keyed hashes of addresses
ATTEMPT_TTL = 10 * 60  # seconds a started sign-in stays valid
MAX_ATTEMPTS = 3  # pending sign-ins kept at once (newest win)
REFRESH_MARGIN = 120  # refresh this many seconds before the access token expires
TIMEOUT = 30.0  # each request to Google, in all (bounded_http)


class GmailError(Exception):
    """A user-facing refusal or failure (safe message). `reason`: not_configured, not_connected, needs_reauth,
    unreadable, unavailable, sign_in."""

    def __init__(self, message: str, reason: str, return_to: str | None = None) -> None:
        super().__init__(message)
        self.reason, self.return_to = reason, return_to


def _iso(epoch: object) -> str | None:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat() if isinstance(epoch, (int, float)) else None


class GmailAccount:
    def __init__(self, settings: GmailSettings, opener: Opener = bounded_http.urlopen, clock: Any = time.time) -> None:
        self.settings, self.opener, self._clock = settings, opener, clock
        self._lock = threading.RLock()
        self._attempts: dict[str, tuple[Attempt, str]] = {}  # state -> (attempt, return_to)
        self.sign_in_error: str | None = None  # the last failed sign-in's safe message (shown on the Gmail page)

    # --- configuration and the sealed file ---

    def problem(self) -> str | None:
        """Why Gmail can't be used on this server (names settings, never values), else None."""
        s = self.settings
        missing = [name for name, value in (("GMAIL_CLIENT_ID", s.client_id), ("GMAIL_CLIENT_SECRET", s.client_secret),
                                             ("GMAIL_ENCRYPTION_KEY", s.encryption_key)) if not value]
        if missing:
            return f"Gmail isn't set up on this server: {', '.join(missing)} missing in .env."
        try:
            encryption.parse_key(s.encryption_key)
        except ValueError as exc:
            return str(exc)
        return None

    def _sealer(self) -> encryption.Sealer:
        problem = self.problem()
        if problem:
            raise GmailError(problem, "not_configured")
        return encryption.Sealer(encryption.parse_key(self.settings.encryption_key), PURPOSE)

    def data_sealer(self) -> encryption.Sealer:
        """Seals stored email content (a key of its own, derived from GMAIL_ENCRYPTION_KEY)."""
        self._sealer()
        return encryption.Sealer(encryption.parse_key(self.settings.encryption_key), DATA_PURPOSE)

    def lookup(self, address: str) -> str:
        """A keyed hash of an email address (case-insensitive), for equality lookups."""
        self._sealer()
        return encryption.keyed_hash(encryption.parse_key(self.settings.encryption_key), LOOKUP_PURPOSE,
                                     address.strip().lower())

    def _dir(self) -> str:
        try:
            return protected_files.prepare(self.settings.state_dir)
        except OSError:
            raise GmailError("The Gmail connection storage isn't available (GMAIL_STATE_DIR isn't writable).",
                             "unavailable") from None

    def _load(self) -> dict[str, Any] | None:
        try:
            raw = protected_files.read(self._dir(), FILE)
        except OSError:
            raise GmailError("The stored Gmail connection can't be read.", "unavailable") from None
        if raw is None:
            return None
        try:
            data = json.loads(self._sealer().open(raw, FILE))
        except (encryption.Unreadable, ValueError):
            raise GmailError("The stored Gmail connection can't be decrypted (GMAIL_ENCRYPTION_KEY changed or the file "
                             "is damaged). Disconnect, then connect again.", "unreadable") from None
        return data if isinstance(data, dict) else None

    def _save(self, record: dict[str, Any]) -> None:
        protected_files.write(self._dir(), FILE, self._sealer().seal(json.dumps(record).encode(), FILE))

    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        with self._lock, protected_files.locked(self._dir()):
            yield

    # --- sign-in ---

    def start_sign_in(self, return_to: str) -> str:
        """The Google authorization URL for the browser. `return_to`: where the callback sends the browser afterwards
        (built by the API from its trusted Host)."""
        self._sealer()  # refuse before Google is opened when the server isn't set up
        self._dir()
        attempt = Attempt.new(google.redirect_uri(self.settings.callback_port), self._clock())
        with self._lock:
            now = self._clock()
            self._attempts = {s: a for s, a in self._attempts.items() if now - a[0].created < ATTEMPT_TTL}
            while len(self._attempts) >= MAX_ATTEMPTS:
                self._attempts.pop(min(self._attempts, key=lambda s: self._attempts[s][0].created))
            self._attempts[attempt.state] = (attempt, return_to)
            self.sign_in_error = None
        return google.authorize_url(attempt, client_id=self.settings.client_id)

    def pending(self) -> bool:
        with self._lock:
            now = self._clock()
            return any(now - a[0].created < ATTEMPT_TTL for a in self._attempts.values())

    def complete_sign_in(self, query: dict[str, str]) -> str:
        """Validates the callback (state: known, unexpired, single use), exchanges the code with the PKCE verifier,
        checks the grant and reads the address before storing anything. Returns the attempt's return_to. Raises
        GmailError (reason "sign_in", with return_to when the attempt was known; its message is kept in
        sign_in_error)."""
        with self._lock:
            entry = self._attempts.pop(query.get("state") or "", None)
        if entry is None or self._clock() - entry[0].created >= ATTEMPT_TTL:
            raise GmailError("This sign-in link has expired or was already used. Start again from Gmail settings.",
                             "sign_in")
        try:
            self._complete(entry[0], query)
        except GmailError as exc:
            self.sign_in_error = str(exc)
            raise GmailError(str(exc), exc.reason, entry[1]) from None
        self.sign_in_error = None
        return entry[1]

    def _complete(self, attempt: Attempt, query: dict[str, str]) -> None:
        if "error" in query:
            raise GmailError("Gmail access wasn't granted. Nothing was saved.", "sign_in")
        code = query.get("code") or ""
        if not code:
            raise GmailError("Google returned no authorization code. Nothing was saved.", "sign_in")
        s = self.settings
        try:
            tokens = google.exchange_code(self.opener, client_id=s.client_id, client_secret=s.client_secret, code=code,
                                          attempt=attempt)
        except AuthError as exc:
            hint = " Check GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET." if exc.code in ("invalid_client", "unauthorized_client") else ""
            raise GmailError(f"{exc}{hint} Nothing was saved.", "sign_in") from None
        # RFC 6749 5.1: a token response without `scope` granted exactly the requested scope (the callback URL's scope
        # parameter is never trusted)
        scopes = set(str(tokens.get("scope") or google.SCOPE).split())
        problem = None
        if google.SCOPE not in scopes:
            problem = "Google didn't grant read access to Gmail (tick the permission on Google's consent screen)."
        elif scopes != {google.SCOPE}:
            problem = "Google granted more than read-only Gmail access, which CareerOps doesn't accept."
        elif not isinstance(tokens.get("refresh_token"), str):
            problem = "Google returned no refresh token, so the connection couldn't stay signed in."
        address = None
        if problem is None:
            try:
                address = google.profile(self.opener, access_token=tokens["access_token"], timeout=TIMEOUT)["emailAddress"]
            except AuthError as exc:
                problem = str(exc)
        if problem:
            try:
                google.revoke(self.opener, token=tokens.get("refresh_token") or tokens["access_token"])
            except AuthError:
                pass  # best effort: nothing was stored, and the grant can also be removed in the Google Account
            raise GmailError(f"{problem} Nothing was saved.", "sign_in")
        now = self._clock()
        with self._exclusive():
            self._save({**self._tokens(tokens), "email": address, "connected_at": now, "checked_at": now,
                        "needs_reauth": False, "last_error": None})

    def _tokens(self, tokens: dict[str, Any], previous: dict[str, Any] | None = None) -> dict[str, Any]:
        expires_in = tokens.get("expires_in")
        if not isinstance(expires_in, int) or isinstance(expires_in, bool) or expires_in <= 0:
            expires_in = 3600
        return {"access_token": tokens["access_token"],
                "refresh_token": tokens.get("refresh_token") or (previous or {}).get("refresh_token"),
                "expires_at": self._clock() + expires_in}

    # --- use ---

    def _usable(self) -> dict[str, Any]:
        record = self._load()
        if record is None:
            raise GmailError("No Gmail account is connected.", "not_connected")
        if record.get("needs_reauth") or not record.get("refresh_token"):
            raise GmailError("The Gmail connection ended. Connect Gmail again.", "needs_reauth")
        return record

    def connected(self) -> bool:
        """Configured, readable and holding a usable grant (no network)."""
        try:
            record = self._load() if self.problem() is None else None
        except GmailError:
            return False
        return bool(record and record.get("refresh_token") and not record.get("needs_reauth"))

    def _fresh(self, record: dict[str, Any], rejected: str | None) -> bool:
        return record.get("access_token") not in (None, rejected) and self._clock() < record["expires_at"] - REFRESH_MARGIN

    def access_token(self, rejected: str | None = None) -> str:
        """A valid access token, refreshed (serialized) when it is about to expire or Gmail `rejected` it."""
        record = self._usable()
        if self._fresh(record, rejected):
            return record["access_token"]
        with self._exclusive():
            record = self._usable()  # another thread may have refreshed meanwhile
            if self._fresh(record, rejected):
                return record["access_token"]
            s = self.settings
            try:
                tokens = google.refresh(self.opener, client_id=s.client_id, client_secret=s.client_secret,
                                        refresh_token=record["refresh_token"], timeout=TIMEOUT)
            except AuthError as exc:
                if exc.terminal:
                    self._save({**record, "access_token": None, "refresh_token": None, "needs_reauth": True,
                                "last_error": exc.code})
                    raise GmailError("Google ended the Gmail authorization. Connect Gmail again.", "needs_reauth") from None
                self._save({**record, "last_error": exc.code or ("unreachable" if exc.status is None else f"http_{exc.status}")})
                if exc.code in ("invalid_client", "unauthorized_client"):
                    raise GmailError("Google rejected CareerOps' OAuth client. Check GMAIL_CLIENT_ID and "
                                     "GMAIL_CLIENT_SECRET.", "unavailable") from None
                raise GmailError("The Gmail session couldn't be renewed right now. Try again later.", "unavailable") from None
            record = {**record, **self._tokens(tokens, record), "last_error": None}
            self._save(record)
            return record["access_token"]

    def check(self) -> None:
        """Verifies the connection with users.getProfile, renewing the access token when needed (once more if Gmail
        rejects it). Reads no message."""
        token = self.access_token()
        try:
            address = google.profile(self.opener, access_token=token, timeout=TIMEOUT)["emailAddress"]
        except AuthError as exc:
            if exc.status != 401:
                self._note(exc)
                raise GmailError(str(exc), "unavailable") from None
            try:
                address = google.profile(self.opener, access_token=self.access_token(rejected=token),
                                         timeout=TIMEOUT)["emailAddress"]
            except AuthError as again:
                self._note(again)
                raise GmailError(str(again), "unavailable") from None
        with self._exclusive():
            self._save({**self._usable(), "email": address, "checked_at": self._clock(), "last_error": None})

    def _note(self, exc: AuthError) -> None:
        with self._exclusive():
            record = self._load()
            if record is not None:
                self._save({**record, "last_error": exc.code or ("unreachable" if exc.status is None else f"http_{exc.status}")})

    # --- disconnect ---

    def disconnect(self) -> str:
        """Revokes the grant at Google (one retry on a network or 5xx failure), then removes the stored connection.
        Returns confirmed / not_confirmed / not_needed. A file that can't be opened is removed without revocation
        (not_confirmed: remove CareerOps in the Google Account instead)."""
        with self._exclusive():
            try:
                record = self._load()
            except GmailError as exc:
                if exc.reason not in ("unreadable", "not_configured"):
                    raise
                protected_files.remove(self._dir(), FILE)
                return "not_confirmed"
            outcome = "not_needed"
            token = (record or {}).get("refresh_token") or (record or {}).get("access_token")
            if token:
                outcome = "not_confirmed"
                for _ in range(2):
                    try:
                        google.revoke(self.opener, token=token)
                        outcome = "confirmed"
                        break
                    except AuthError as exc:
                        if not exc.transient:
                            break
            protected_files.remove(self._dir(), FILE)
            self.sign_in_error = None
            return outcome

    # --- status (no secrets) ---

    def status(self) -> dict[str, Any]:
        problem = self.problem()
        out: dict[str, Any] = {
            "configured": problem is None, "problem": problem, "account": None, "connected_at": None,
            "checked_at": None, "last_error": None, "error": None, "pending_sign_in": self.pending(),
            "sign_in_error": self.sign_in_error}
        try:
            record = self._load()
        except GmailError as exc:
            if exc.reason == "unavailable":
                raise
            return {**out, "state": "not_configured" if exc.reason == "not_configured" else "unreadable", "error": str(exc)}
        if problem:
            state = "not_configured"
        elif record is None:
            state = "not_connected"
        else:
            state = "needs_reauth" if record.get("needs_reauth") else "connected"
        record = record or {}
        return {**out, "state": state, "account": {"email": record["email"]} if record.get("email") else None,
                "connected_at": _iso(record.get("connected_at")), "checked_at": _iso(record.get("checked_at")),
                "last_error": record.get("last_error")}


_accounts: dict[str, GmailAccount] = {}
_accounts_lock = threading.Lock()


def get_account(settings: GmailSettings) -> GmailAccount:
    """One account object per state directory (its sign-in attempts and locks are shared by every caller)."""
    with _accounts_lock:
        account = _accounts.get(settings.state_dir)
        if account is None or account.settings != settings:
            account = _accounts[settings.state_dir] = GmailAccount(settings)
        return account
