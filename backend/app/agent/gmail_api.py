"""The Gmail API, read-only: users.getProfile, users.messages.list / get, users.threads.get, users.history.list. Only GET
requests are ever made (no send, modify, trash, delete, label or attachments.get call exists here), through
bounded_http (https, verified, no redirects or proxies, a whole-request deadline). Every request spends quota units
from a per-minute budget kept below Google's per-user limit (6,000 units/min).

Errors raise GmailApiError(status, reason): `rate_limited` (429, or 403 with a rate-limit reason), `not_found` (404:
a message deleted meanwhile, or an expired history id), `transient` (network or 5xx). A 401 renews the access token
once (the account's own refresh) and repeats the request."""
import http.client
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from app.agent.chatgpt_auth import Opener

BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
MAX_BODY = 10_000_000  # one response (a full message carries its text parts inline; attachments are never fetched)
TIMEOUT = 30.0
# Quota units per call (Gmail API usage limits); used to pace requests, not reported anywhere
COST = {"profile": 1, "list": 5, "metadata": 20, "full": 60, "thread": 40, "history": 2}
UNITS_PER_MINUTE = 4_500
RATE_RETRIES = 5  # a rate-limited request waits 2, 4, 8, 16, 32 s (Google's advice: exponential backoff), then fails
RATE_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded", "dailyLimitExceeded"})
METADATA_HEADERS = ("From", "To", "Cc", "Subject", "List-Unsubscribe", "List-Id", "Precedence", "Auto-Submitted")
HISTORY_TYPES = ("messageAdded", "labelAdded", "labelRemoved", "messageDeleted")


class GmailApiError(Exception):
    def __init__(self, message: str, *, status: int | None = None, reason: str | None = None) -> None:
        super().__init__(message)
        self.status, self.reason = status, reason

    @property
    def rate_limited(self) -> bool:
        return self.status == 429 or (self.status == 403 and self.reason in RATE_REASONS)

    @property
    def not_found(self) -> bool:
        return self.status == 404

    @property
    def transient(self) -> bool:
        return self.status is None or self.status >= 500


class Budget:
    """A token bucket of quota units per minute; `spend` waits (with `sleep`) until enough units are available."""

    def __init__(self, per_minute: int = UNITS_PER_MINUTE, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Any] = time.sleep) -> None:
        self.per_minute, self._clock, self._sleep = per_minute, clock, sleep
        self._units, self._at = float(per_minute), clock()
        self._lock = threading.Lock()

    def spend(self, units: int) -> None:
        with self._lock:
            now = self._clock()
            self._units = min(self.per_minute, self._units + (now - self._at) * self.per_minute / 60)
            self._at = now
            if self._units < units:
                self._sleep((units - self._units) * 60 / self.per_minute)
                self._units, self._at = float(units), self._clock()
            self._units -= units


def _reason(body: dict) -> str | None:
    err = body.get("error")
    if isinstance(err, dict):
        first = (err.get("errors") or [{}])[0]
        err = (first.get("reason") if isinstance(first, dict) else None) or err.get("status")
    return err[:80] if isinstance(err, str) else None


MESSAGES = {401: "Gmail rejected the access token.", 403: "Gmail refused the request.", 404: "Not found in Gmail.",
            429: "Gmail's rate limit was reached."}


class GmailClient:
    """`token(rejected)` returns a valid access token (GmailAccount.access_token): renewed when Gmail rejected one."""

    def __init__(self, opener: Opener, token: Callable[[str | None], str], budget: Budget | None = None, *,
                 sleep: Callable[[float], Any] = time.sleep) -> None:
        self.opener, self._token_source, self.budget, self._sleep = opener, token, budget or Budget(), sleep
        self._token: str | None = None
        self.throttled = 0  # rate-limit responses received

    def _fetch(self, url: str, token: str) -> tuple[int, dict]:
        req = urllib.request.Request(url, headers={"Accept": "application/json", "Authorization": f"Bearer {token}"})
        try:
            with self.opener(req, timeout=TIMEOUT) as res:
                status, raw = res.status, res.read(MAX_BODY + 1)
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                raw = exc.read(MAX_BODY) if exc.fp is not None else b""
            except OSError:
                raw = b""
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
            raise GmailApiError("Couldn't reach Gmail.") from None
        if len(raw) > MAX_BODY:
            raise GmailApiError("Gmail's answer was too large.", status=status, reason="too_large")
        try:
            body = json.loads(raw) if raw.strip() else {}
        except ValueError:
            body = {}
        return status, body if isinstance(body, dict) else {}

    def _get(self, path: str, params: dict[str, Any], kind: str) -> dict:
        url = f"{BASE}{path}?{urllib.parse.urlencode(params, doseq=True)}" if params else f"{BASE}{path}"
        for attempt in range(RATE_RETRIES + 1):
            self.budget.spend(COST[kind])
            self._token = self._token or self._token_source(None)
            status, body = self._fetch(url, self._token)
            if status == 401:
                self._token = self._token_source(self._token)
                status, body = self._fetch(url, self._token)
            if status == 200:
                return body
            error = GmailApiError(MESSAGES.get(status, f"Gmail answered HTTP {status}."), status=status,
                                  reason=_reason(body))
            if not error.rate_limited:
                raise error
            self.throttled += 1
            if attempt == RATE_RETRIES:
                raise error
            self._sleep(2 ** (attempt + 1))
        raise AssertionError("unreachable")

    def profile(self) -> dict:
        return self._get("/profile", {}, "profile")

    def list_messages(self, query: str, page_token: str | None, page_size: int) -> tuple[list[str], str | None]:
        """Ids of messages matching `query` in every label, Spam and Trash included (the query excludes Trash)."""
        params: dict[str, Any] = {"q": query, "includeSpamTrash": "true", "maxResults": page_size}
        if page_token:
            params["pageToken"] = page_token
        body = self._get("/messages", params, "list")
        return [m["id"] for m in body.get("messages") or [] if isinstance(m, dict) and isinstance(m.get("id"), str)], \
            body.get("nextPageToken") if isinstance(body.get("nextPageToken"), str) else None

    def message(self, message_id: str, full: bool) -> dict:
        """metadata: labels, dates, snippet and METADATA_HEADERS. full: the payload with inline text parts (parts held
        as attachments carry only an attachmentId, which is never fetched)."""
        params: dict[str, Any] = {"format": "full"} if full else {"format": "metadata", "metadataHeaders": METADATA_HEADERS}
        return self._get(f"/messages/{urllib.parse.quote(message_id, safe='')}", params,
                         "full" if full else "metadata")

    def thread(self, thread_id: str) -> list[dict]:
        """The thread's messages: ids, labels and dates only (format=minimal)."""
        body = self._get(f"/threads/{urllib.parse.quote(thread_id, safe='')}", {"format": "minimal"}, "thread")
        return [m for m in body.get("messages") or [] if isinstance(m, dict) and isinstance(m.get("id"), str)]

    def history(self, start_history_id: str, page_token: str | None) -> dict:
        params: dict[str, Any] = {"startHistoryId": start_history_id, "historyTypes": HISTORY_TYPES, "maxResults": 500}
        if page_token:
            params["pageToken"] = page_token
        return self._get("/history", params, "history")
