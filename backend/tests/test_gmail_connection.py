"""Gmail connection (Phase 1): read-only OAuth with PKCE, encrypted credentials, refresh, check, disconnect and the
settings API. Google is mocked: no test reaches the network (conftest also refuses any non-local connection)."""
import base64
import hashlib
import io
import json
import logging
import os
import stat
import urllib.error
import urllib.parse
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.agent import google_auth as google
from app.api.gmail import account_for
from app.config import GmailSettings
from app.main import RedactCallbackQuery, app
from app.services import encryption, gmail_account
from app.services.gmail_account import GmailAccount, GmailError

KEY = base64.urlsafe_b64encode(bytes(range(32))).decode()
OTHER_KEY = base64.urlsafe_b64encode(bytes(range(1, 33))).decode()
SECRET = "test-client-secret-value"
ADDRESS = "applicant@example.com"
RETURN_TO = "http://localhost:5173/settings/gmail"


class FakeResponse:
    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status, self._raw = status, json.dumps(body).encode()

    def read(self, n: int = -1) -> bytes:
        return self._raw

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class FakeGoogle:
    """Answers the token, revoke and profile endpoints; anything else fails the test. Records every request."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str], dict[str, str]]] = []
        self.token: tuple[int, dict[str, Any]] = (200, {
            "access_token": "access-1", "refresh_token": "refresh-1", "expires_in": 3599, "scope": google.SCOPE,
            "token_type": "Bearer"})
        self.refreshes: list[tuple[int, dict[str, Any]]] = []
        self.revocations: list[tuple[int, dict[str, Any]]] = []
        self.rejected_tokens: set[str] = set()
        self.profile_status = 200
        self.issued = 1

    def opener(self, req: Any, timeout: float | None = None) -> FakeResponse:
        url = req.full_url
        form = dict(urllib.parse.parse_qsl(req.data.decode())) if req.data else {}
        headers = {k.lower(): v for k, v in req.header_items()}
        self.calls.append((url, form, headers))
        if url == google.TOKEN_URL and form.get("grant_type") == "authorization_code":
            status, body = self.token
        elif url == google.TOKEN_URL and form.get("grant_type") == "refresh_token":
            if self.refreshes:
                status, body = self.refreshes.pop(0)
            else:
                self.issued += 1
                status, body = 200, {"access_token": f"access-{self.issued}", "expires_in": 3599, "scope": google.SCOPE}
        elif url == google.REVOKE_URL:
            status, body = self.revocations.pop(0) if self.revocations else (200, {})
        elif url == google.PROFILE_URL:
            token = headers.get("authorization", "").removeprefix("Bearer ")
            status = 401 if token in self.rejected_tokens else self.profile_status
            body = {"emailAddress": ADDRESS, "messagesTotal": 10, "threadsTotal": 5, "historyId": "123"} \
                if status == 200 else {"error": {"code": status, "status": "PERMISSION_DENIED",
                                                 "errors": [{"reason": "rateLimitExceeded" if status == 429 else "accessNotConfigured"}]}}
        else:
            raise AssertionError(f"unexpected request to {url}")
        if status >= 400:
            raise urllib.error.HTTPError(url, status, "error", {}, io.BytesIO(json.dumps(body).encode()))  # type: ignore[arg-type]
        return FakeResponse(status, body)

    def urls(self) -> list[str]:
        return [c[0] for c in self.calls]


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def fake() -> FakeGoogle:
    return FakeGoogle()


@pytest.fixture
def clock() -> Clock:
    return Clock()


def settings(tmp_path: Any, **changes: Any) -> GmailSettings:
    values = {"client_id": "test-client.apps.googleusercontent.com", "client_secret": SECRET, "encryption_key": KEY,
              "state_dir": str(tmp_path / "gmail"), "callback_port": 8001, **changes}
    return GmailSettings(**values)


@pytest.fixture
def account(tmp_path: Any, fake: FakeGoogle, clock: Clock) -> GmailAccount:
    return GmailAccount(settings(tmp_path), opener=fake.opener, clock=clock)


def start(account: GmailAccount) -> tuple[str, dict[str, str]]:
    url = account.start_sign_in(RETURN_TO)
    return url, dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))


def connect(account: GmailAccount, **query: str) -> str:
    _, params = start(account)
    return account.complete_sign_in({"state": params["state"], "code": "auth-code", "scope": google.SCOPE, **query})


def stored(account: GmailAccount) -> bytes | None:
    path = os.path.join(account.settings.state_dir, gmail_account.FILE)
    return open(path, "rb").read() if os.path.exists(path) else None


# --- sign-in ---

def test_authorization_url_asks_only_for_read_only_access_with_pkce(account: GmailAccount, fake: FakeGoogle) -> None:
    url, params = start(account)
    assert url.startswith(google.AUTHORIZE_URL + "?")
    assert set(params) == {"client_id", "redirect_uri", "response_type", "scope", "access_type", "prompt", "state",
                           "code_challenge", "code_challenge_method"}
    assert params["scope"] == "https://www.googleapis.com/auth/gmail.readonly"
    assert params["redirect_uri"] == "http://localhost:8001/auth/google/callback"
    assert (params["response_type"], params["access_type"], params["prompt"], params["code_challenge_method"]) == \
        ("code", "offline", "consent", "S256")
    assert SECRET not in url
    account.complete_sign_in({"state": params["state"], "code": "auth-code"})
    exchange = fake.calls[0][1]
    assert exchange["redirect_uri"] == params["redirect_uri"] and exchange["client_secret"] == SECRET
    challenge = base64.urlsafe_b64encode(hashlib.sha256(exchange["code_verifier"].encode()).digest()).rstrip(b"=")
    assert challenge.decode() == params["code_challenge"]


def test_connecting_stores_encrypted_tokens_and_reads_only_the_profile(account: GmailAccount, fake: FakeGoogle) -> None:
    assert connect(account) == RETURN_TO
    assert fake.urls() == [google.TOKEN_URL, google.PROFILE_URL]  # no message, label or history request
    raw = stored(account)
    assert raw is not None and raw.startswith(encryption.PREFIX)
    for plain in (b"access-1", b"refresh-1", ADDRESS.encode(), SECRET.encode(), b"expires_at"):
        assert plain not in raw
    assert stat.S_IMODE(os.stat(account.settings.state_dir).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(os.path.join(account.settings.state_dir, gmail_account.FILE)).st_mode) == 0o600
    status = account.status()
    assert status["state"] == "connected" and status["account"] == {"email": ADDRESS}
    assert status["connected_at"].endswith("+00:00") and status["sign_in_error"] is None
    assert "access-1" not in json.dumps(status) and "refresh-1" not in json.dumps(status)


def test_callback_state_is_single_use_and_expires(account: GmailAccount, clock: Clock) -> None:
    _, params = start(account)
    account.complete_sign_in({"state": params["state"], "code": "auth-code"})
    with pytest.raises(GmailError) as reused:
        account.complete_sign_in({"state": params["state"], "code": "auth-code"})
    assert reused.value.reason == "sign_in" and reused.value.return_to is None
    with pytest.raises(GmailError):
        account.complete_sign_in({"state": "made-up", "code": "auth-code"})
    _, late = start(account)
    clock.now += gmail_account.ATTEMPT_TTL + 1
    with pytest.raises(GmailError) as expired:
        account.complete_sign_in({"state": late["state"], "code": "auth-code"})
    assert "expired" in str(expired.value)


@pytest.mark.parametrize("token, message", [
    ({"scope": "openid"}, "didn't grant read access"),
    ({"scope": f"{google.SCOPE} https://www.googleapis.com/auth/gmail.modify"}, "more than read-only"),
    ({"refresh_token": None}, "no refresh token"),
])
def test_a_grant_other_than_read_only_is_refused_revoked_and_not_stored(
        account: GmailAccount, fake: FakeGoogle, token: dict[str, Any], message: str) -> None:
    status, body = fake.token
    fake.token = (status, {k: v for k, v in {**body, **token}.items() if v is not None})
    with pytest.raises(GmailError) as refused:
        connect(account)
    assert message in str(refused.value) and "Nothing was saved" in str(refused.value)
    assert refused.value.return_to == RETURN_TO and account.sign_in_error == str(refused.value)
    assert stored(account) is None
    assert fake.urls()[-1] == google.REVOKE_URL and google.PROFILE_URL not in fake.urls()
    assert account.status()["state"] == "not_connected"


def test_denied_or_failed_sign_ins_save_nothing(account: GmailAccount, fake: FakeGoogle) -> None:
    _, params = start(account)
    with pytest.raises(GmailError, match="wasn't granted"):
        account.complete_sign_in({"state": params["state"], "error": "access_denied"})
    assert fake.calls == []
    fake.token = (401, {"error": "invalid_client", "error_description": "Unauthorized"})
    with pytest.raises(GmailError) as bad_client:
        connect(account)
    assert "GMAIL_CLIENT_SECRET" in str(bad_client.value) and SECRET not in str(bad_client.value)
    fake.token = (400, {"error": "invalid_grant"})
    with pytest.raises(GmailError, match="didn't complete the sign-in"):
        connect(account)
    assert stored(account) is None


def test_a_profile_failure_at_sign_in_is_refused_and_revoked(account: GmailAccount, fake: FakeGoogle) -> None:
    fake.profile_status = 403
    with pytest.raises(GmailError, match="Gmail API is enabled"):
        connect(account)
    assert fake.urls() == [google.TOKEN_URL, google.PROFILE_URL, google.REVOKE_URL]
    assert fake.calls[-1][1] == {"token": "refresh-1"} and stored(account) is None


# --- use ---

def test_access_token_is_refreshed_only_near_expiry_and_keeps_the_refresh_token(
        account: GmailAccount, fake: FakeGoogle, clock: Clock) -> None:
    connect(account)
    assert account.access_token() == "access-1" and len(fake.calls) == 2
    clock.now += 3599 - gmail_account.REFRESH_MARGIN
    assert account.access_token() == "access-2"
    refresh = fake.calls[-1][1]
    assert refresh == {"grant_type": "refresh_token", "refresh_token": "refresh-1",
                       "client_id": "test-client.apps.googleusercontent.com", "client_secret": SECRET}
    assert account.access_token() == "access-2" and len(fake.calls) == 3
    account.disconnect()
    assert fake.calls[-1][1] == {"token": "refresh-1"}  # Google didn't rotate it: the original is kept


def test_an_ended_authorization_needs_a_new_connection(account: GmailAccount, fake: FakeGoogle, clock: Clock) -> None:
    connect(account)
    clock.now += 7200
    fake.refreshes = [(400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."})]
    with pytest.raises(GmailError) as ended:
        account.access_token()
    assert ended.value.reason == "needs_reauth"
    status = account.status()
    assert status["state"] == "needs_reauth" and status["last_error"] == "invalid_grant"
    calls = len(fake.calls)
    with pytest.raises(GmailError, match="Connect Gmail again"):
        account.access_token()
    assert len(fake.calls) == calls  # no further request with a dead token
    assert account.disconnect() == "not_needed" and account.status()["state"] == "not_connected"


def test_a_temporary_refresh_failure_keeps_the_connection(account: GmailAccount, fake: FakeGoogle, clock: Clock) -> None:
    connect(account)
    clock.now += 7200
    fake.refreshes = [(503, {"error": "backend_error"})]
    with pytest.raises(GmailError) as failed:
        account.access_token()
    assert failed.value.reason == "unavailable"
    assert account.status()["state"] == "connected" and account.status()["last_error"] == "backend_error"
    assert account.access_token() == "access-2" and account.status()["last_error"] is None


def test_check_reads_the_profile_and_renews_a_rejected_token_once(
        account: GmailAccount, fake: FakeGoogle, clock: Clock) -> None:
    connect(account)
    clock.now += 60
    fake.rejected_tokens = {"access-1"}  # e.g. the token was invalidated before its expiry
    account.check()
    assert fake.urls()[2:] == [google.PROFILE_URL, google.TOKEN_URL, google.PROFILE_URL]
    status = account.status()
    assert status["state"] == "connected" and status["checked_at"] > status["connected_at"]
    fake.profile_status = 429
    with pytest.raises(GmailError, match="rate limit"):
        account.check()
    assert account.status()["last_error"] == "rateLimitExceeded" and account.status()["state"] == "connected"


# --- disconnect ---

def test_disconnect_revokes_at_google_and_removes_the_credentials(account: GmailAccount, fake: FakeGoogle) -> None:
    connect(account)
    assert account.disconnect() == "confirmed"
    assert fake.calls[-1][0] == google.REVOKE_URL and fake.calls[-1][1] == {"token": "refresh-1"}
    assert stored(account) is None and account.status()["state"] == "not_connected"
    assert account.disconnect() == "not_needed"


def test_unconfirmed_revocation_is_retried_once_and_still_disconnects(account: GmailAccount, fake: FakeGoogle) -> None:
    connect(account)
    fake.revocations = [(503, {}), (503, {})]
    assert account.disconnect() == "not_confirmed"
    assert fake.urls().count(google.REVOKE_URL) == 2 and stored(account) is None
    connect(account)
    fake.revocations = [(400, {"error": "invalid_token"})]  # already revoked in the Google Account
    assert account.disconnect() == "confirmed"


def test_credentials_open_only_with_their_key_and_place(tmp_path: Any, fake: FakeGoogle, clock: Clock) -> None:
    connect(GmailAccount(settings(tmp_path), opener=fake.opener, clock=clock))
    other = GmailAccount(settings(tmp_path, encryption_key=OTHER_KEY), opener=fake.opener, clock=clock)
    status = other.status()
    assert status["state"] == "unreadable" and "GMAIL_ENCRYPTION_KEY" in status["error"]
    with pytest.raises(GmailError) as unreadable:
        other.access_token()
    assert unreadable.value.reason == "unreadable"
    calls = len(fake.calls)
    assert other.disconnect() == "not_confirmed"  # can't revoke what it can't read; the file is removed
    assert len(fake.calls) == calls and stored(other) is None

    key = encryption.parse_key(KEY)
    sealed = encryption.Sealer(key, "careerops gmail credentials v1").seal(b"{}", "connection.bin")
    with pytest.raises(encryption.Unreadable):
        encryption.Sealer(key, "careerops gmail credentials v1").open(sealed, "elsewhere.bin")
    with pytest.raises(encryption.Unreadable):
        encryption.Sealer(key, "careerops gmail data v1").open(sealed, "connection.bin")
    tampered = sealed[:-1] + bytes([sealed[-1] ^ 1])
    with pytest.raises(encryption.Unreadable):
        encryption.Sealer(key, "careerops gmail credentials v1").open(tampered, "connection.bin")


def test_encryption_key_formats() -> None:
    raw = bytes(range(32))
    for text in (base64.urlsafe_b64encode(raw).decode(), base64.b64encode(raw).decode(),
                 base64.urlsafe_b64encode(raw).decode().rstrip("="), f"  {base64.b64encode(raw).decode()}\n"):
        assert encryption.parse_key(text) == raw
    for bad in ("", "short", base64.b64encode(bytes(31)).decode(), base64.b64encode(bytes(33)).decode(), "!" * 44):
        with pytest.raises(ValueError, match="32 random bytes"):
            encryption.parse_key(bad)


def test_an_unconfigured_server_names_settings_never_values(tmp_path: Any, fake: FakeGoogle) -> None:
    missing = GmailAccount(settings(tmp_path, client_secret="", encryption_key=""), opener=fake.opener)
    status = missing.status()
    assert status["state"] == "not_configured" and not status["configured"]
    assert "GMAIL_CLIENT_SECRET" in status["problem"] and "GMAIL_ENCRYPTION_KEY" in status["problem"]
    with pytest.raises(GmailError) as refused:
        missing.start_sign_in(RETURN_TO)
    assert refused.value.reason == "not_configured"
    bad_key = GmailAccount(settings(tmp_path, encryption_key="not-a-key"), opener=fake.opener)
    assert "32 random bytes" in bad_key.status()["problem"] and "not-a-key" not in json.dumps(bad_key.status())
    assert fake.calls == []


# --- API ---

@pytest.fixture
def api(client: TestClient, account: GmailAccount) -> TestClient:
    app.dependency_overrides[account_for] = lambda: account
    return client


def test_status_api_never_returns_secrets(api: TestClient, account: GmailAccount) -> None:
    body = api.get("/api/gmail").json()
    assert body["state"] == "not_connected" and body["access"] == "read_only" and body["sync"]["enabled"] is False
    assert body["redirect_uri"] == "http://localhost:8001/auth/google/callback"
    connect(account)
    text = api.get("/api/gmail").text
    for secret in (SECRET, KEY, "test-client.apps.googleusercontent.com", "access-1", "refresh-1"):
        assert secret not in text
    assert api.get("/api/gmail").json()["account"] == {"email": ADDRESS}


def test_connect_check_and_disconnect_through_the_api(api: TestClient, fake: FakeGoogle) -> None:
    assert api.post("/api/gmail/connect", headers={"X-CareerOps-Request": ""}).status_code == 403  # CSRF header needed
    url = api.post("/api/gmail/connect").json()["authorization_url"]
    state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))["state"]
    assert api.post("/api/gmail/check").status_code == 409  # nothing connected yet
    r = api.get(google.CALLBACK_PATH, params={"state": state, "code": "auth-code", "scope": google.SCOPE},
                follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "http://localhost/settings/gmail?gmail=connected"
    assert r.headers["cache-control"] == "no-store"
    assert api.post("/api/gmail/check").json()["state"] == "connected"
    assert api.post("/api/gmail/disconnect").json() == {"revocation": "confirmed", "deleted": False}
    assert api.get("/api/gmail").json()["state"] == "not_connected"


def test_failed_callbacks(api: TestClient, fake: FakeGoogle) -> None:
    r = api.get(google.CALLBACK_PATH, params={"state": "unknown", "code": "x"}, follow_redirects=False)
    assert r.status_code == 400 and "expired" in r.text and r.headers["cache-control"] == "no-store"
    url = api.post("/api/gmail/connect").json()["authorization_url"]
    state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))["state"]
    r = api.get(google.CALLBACK_PATH, params={"state": state, "error": "access_denied"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("/settings/gmail?gmail=failed")
    assert "wasn't granted" in api.get("/api/gmail").json()["sign_in_error"]


def test_connect_refuses_an_unconfigured_server(client: TestClient, tmp_path: Any) -> None:
    app.dependency_overrides[account_for] = lambda: GmailAccount(settings(tmp_path, client_id=""))
    r = client.post("/api/gmail/connect")
    assert r.status_code == 409 and "GMAIL_CLIENT_ID" in r.json()["detail"]


def test_the_google_callback_query_never_reaches_the_access_log() -> None:
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("127.0.0.1:5000", "GET", "/auth/google/callback?state=s&code=4/secret-code", "1.1", 303),
                               None)
    RedactCallbackQuery().filter(record)
    assert "secret-code" not in record.getMessage() and "/auth/google/callback?[redacted]" in record.getMessage()
