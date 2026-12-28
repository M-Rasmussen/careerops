"""Sign in with ChatGPT (plan usage): OAuth, credential storage, the streaming provider and the metering safeguards.
Everything is mocked: a fake OpenAI (discovery, JWKS, token, revocation, models, Responses SSE) and RSA keys made in pure
Python. No real network, no real model calls."""
import hashlib
import io
import json
import logging
import math
import os
import secrets
import stat
import threading
import time
import urllib.error
import urllib.parse
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session

from app.agent import chatgpt_auth as oauth
from app.agent.chatgpt_provider import RESPONSES_URL, ChatGPTSubscriptionProvider
from app.agent.provider import ProviderError
from app.config import ChatGPTSettings, GenerationModel, GenerationSettings, get_generation_settings, parse_generation_models
from app.main import RedactCallbackQuery, app
from app.models import AgentRun
from app.services import ai_usage, chatgpt_account
from app.services.chatgpt_account import MODELS_URL, AccountError, ChatGPTAccount
from tests.conftest import _session

JWKS_URL = "https://auth.openai.com/.well-known/jwks.json"
REVOKE_URL = "https://auth.openai.com/oauth/revoke"
CLIENT_ID = "oaiapp_test123"
SOL = GenerationModel("chatgpt", "gpt-6.2-sol")
ROUTER = GenerationModel("openrouter", "example/cheap-model")
MESSAGES = [{"role": "system", "content": "Answer with JSON that matches the schema."},
            {"role": "user", "content": "Describe the fictional town of Exampleton."}]
SCHEMA = {"type": "json_schema", "json_schema": {"name": "town", "strict": True, "schema": {
    "type": "object", "additionalProperties": False, "required": ["name"], "properties": {"name": {"type": "string"}}}}}
DAY = datetime(2032, 3, 9, 12, tzinfo=timezone.utc)  # a day no other test uses


# --- RSA keys and ID tokens (pure Python: no crypto library in the image) ---

def _probable_prime(n: int) -> bool:
    for p in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
        if n % p == 0:
            return n == p
    d, r = n - 1, 0
    while d % 2 == 0:
        d, r = d // 2, r + 1
    for _ in range(24):
        x = pow(secrets.randbelow(n - 3) + 2, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(r - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def _prime(bits: int) -> int:
    while True:
        candidate = secrets.randbits(bits) | (3 << (bits - 2)) | 1
        if _probable_prime(candidate):
            return candidate


@dataclass(frozen=True)
class Key:
    n: int
    e: int
    d: int
    kid: str

    def jwk(self) -> dict[str, str]:
        size = (self.n.bit_length() + 7) // 8
        return {"kty": "RSA", "kid": self.kid, "alg": "RS256", "use": "sig",
                "n": oauth.b64url(self.n.to_bytes(size, "big")), "e": oauth.b64url(self.e.to_bytes(3, "big"))}


def make_key(kid: str, bits: int = 2048) -> Key:
    while True:
        p, q = _prime(bits // 2), _prime(bits // 2)
        phi = (p - 1) * (q - 1)
        if p != q and math.gcd(65537, phi) == 1:
            return Key(p * q, 65537, pow(65537, -1, phi), kid)


_KEYS: dict[str, Key] = {}


def key(name: str) -> Key:
    if name not in _KEYS:
        _KEYS[name] = make_key(name)
    return _KEYS[name]


def sign(k: Key, claims: dict[str, Any], header: dict[str, Any] | None = None) -> str:
    head = oauth.b64url(json.dumps(header or {"alg": "RS256", "kid": k.kid, "typ": "JWT"}).encode())
    body = oauth.b64url(json.dumps(claims).encode())
    size = (k.n.bit_length() + 7) // 8
    info = oauth._SHA256_DIGEST_INFO + hashlib.sha256(f"{head}.{body}".encode()).digest()
    em = b"\x00\x01" + b"\xff" * (size - len(info) - 3) + b"\x00" + info
    return f"{head}.{body}.{oauth.b64url(pow(int.from_bytes(em, 'big'), k.d, k.n).to_bytes(size, 'big'))}"


# --- a fake OpenAI ---

class FakeResponse:
    def __init__(self, status: int, chunks: list[bytes], fail: BaseException | None = None) -> None:
        self.status, self._chunks, self._fail, self.headers = status, list(chunks), fail, {}

    def read(self, n: int = -1) -> bytes:
        out, self._chunks = b"".join(self._chunks), []
        return out

    def read1(self, n: int = -1) -> bytes:
        if self._chunks:
            return self._chunks.pop(0)
        if self._fail:
            raise self._fail
        return b""

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def http_error(url: str, status: int, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, status, "error", headers or {}, io.BytesIO(json.dumps(body or {}).encode()))  # type: ignore[arg-type]


def sse(*events: dict[str, Any], chunk: int | None = None) -> list[bytes]:
    raw = b"".join(b"event: x\ndata: " + json.dumps(e).encode() + b"\n\n" for e in events)
    return [raw[i:i + chunk] for i in range(0, len(raw), chunk)] if chunk else [raw]


def completed(text_: str, status: str = "completed") -> dict[str, Any]:
    return {"type": "response.completed", "response": {
        "id": "resp_123", "status": status, "output": [
            {"type": "reasoning", "summary": []},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text_}]}],
        "usage": {"input_tokens": 120, "output_tokens": 40, "output_tokens_details": {"reasoning_tokens": 10}}}}


def deltas(text_: str) -> list[dict[str, Any]]:
    third = max(1, len(text_) // 3)
    return [{"type": "response.output_text.delta", "delta": text_[i:i + third]} for i in range(0, len(text_), third)]


ANSWER = json.dumps({"name": "Exampleton"})


class FakeOpenAI:
    def __init__(self, clock: Callable[[], float]) -> None:
        self.clock = clock
        self.signing_key, self.published = key("k1"), [key("k1")]
        self.client_id, self.sub, self.email = CLIENT_ID, "user-abc", "jordan.sample@example.com"
        self.scope = " ".join(oauth.SCOPES)
        self.claims: dict[str, Any] = {}  # overrides of the ID token's claims
        self.header: dict[str, Any] | None = None
        self.codes: dict[str, dict[str, str]] = {}
        self.issued = 0
        self.current_refresh: str | None = None
        self.refresh_calls = 0
        self.refresh_error: tuple[int, str] | None = None
        self.refresh_delay = 0.0
        self.revoke_statuses: list[int] = [200]
        self.revoked: list[dict[str, str]] = []
        self.models = [{"slug": "gpt-6.2-sol", "display_name": "GPT-6.2 Sol", "visibility": "list",
                        "supported_reasoning_levels": [{"effort": "low"}, {"effort": "medium"}]},
                       {"slug": "gpt-6-luna", "display_name": "GPT-6 Luna", "visibility": "list",
                        "supported_reasoning_levels": []},
                       {"slug": "internal-x", "visibility": "hidden"}]
        self.stream: list[bytes] = sse(*deltas(ANSWER), completed(ANSWER))
        self.stream_fail: BaseException | None = None
        self.responses_error: urllib.error.HTTPError | None = None
        self.script: list[Any] = []  # per request: a stream (list of bytes), (stream, exception) or an exception
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()

    def tokens(self, nonce: str | None) -> dict[str, Any]:
        self.issued += 1
        self.current_refresh = f"rt-secret-{self.issued}-{secrets.token_hex(4)}"
        out = {"access_token": f"at-secret-{self.issued}-{secrets.token_hex(4)}", "refresh_token": self.current_refresh,
               "expires_in": 3600, "token_type": "Bearer", "scope": self.scope}
        if nonce is not None:
            claims = {"iss": oauth.ISSUER, "aud": self.client_id, "sub": self.sub, "email": self.email,
                      "name": "Jordan Sample", "exp": int(self.clock()) + 3600, "iat": int(self.clock()),
                      "nonce": nonce} | self.claims
            out["id_token"] = sign(self.signing_key, {k: v for k, v in claims.items() if v is not None}, self.header)
        return out

    def opener(self, req: Any, timeout: float | None = None) -> FakeResponse:
        url = req.full_url
        form = dict(urllib.parse.parse_qsl(req.data.decode())) if req.data and url.startswith(oauth.ISSUER) else {}
        if url == oauth.DISCOVERY_URL:
            return self._json({"issuer": oauth.ISSUER, "jwks_uri": JWKS_URL, "revocation_endpoint": REVOKE_URL})
        if url == JWKS_URL:
            return self._json({"keys": [k.jwk() for k in self.published]})
        if url == oauth.TOKEN_URL and form.get("grant_type") == "authorization_code":
            sent = self.codes.pop(form.get("code", ""), None)
            if sent is None or form["client_id"] != self.client_id or form["redirect_uri"] != sent["redirect_uri"] \
                    or oauth.b64url(hashlib.sha256(form["code_verifier"].encode()).digest()) != sent["code_challenge"]:
                raise http_error(url, 400, {"error": "invalid_grant"})
            return self._json(self.tokens(sent["nonce"]))
        if url == oauth.TOKEN_URL and form.get("grant_type") == "refresh_token":
            with self.lock:
                self.refresh_calls += 1
            time.sleep(self.refresh_delay)
            if self.refresh_error:
                status, code = self.refresh_error
                if status == 0:
                    raise urllib.error.URLError("unreachable")
                raise http_error(url, status, {"error": code})
            with self.lock:
                if form.get("refresh_token") != self.current_refresh:
                    raise http_error(url, 400, {"error": "refresh_token_reused"})
                return self._json(self.tokens(None))
        if url == REVOKE_URL:
            self.revoked.append(form)
            status = self.revoke_statuses.pop(0) if len(self.revoke_statuses) > 1 else self.revoke_statuses[0]
            if status != 200:
                raise http_error(url, status, {})
            return FakeResponse(200, [b""])
        if url == MODELS_URL:
            return self._json({"models": self.models})
        if url == RESPONSES_URL:
            self.requests.append({"body": json.loads(req.data), "headers": dict(req.header_items())})
            if self.script:
                step = self.script.pop(0)
                if isinstance(step, BaseException):
                    raise step
                chunks, fail = step if isinstance(step, tuple) else (step, None)  # (chunks, then this exception)
                return FakeResponse(200, list(chunks), fail)
            if self.responses_error:
                raise self.responses_error
            return FakeResponse(200, list(self.stream), self.stream_fail)
        raise AssertionError(f"unexpected request to {url}")

    @staticmethod
    def _json(body: dict[str, Any]) -> FakeResponse:
        return FakeResponse(200, [json.dumps(body).encode()])

    def authorize(self, url: str) -> dict[str, str]:
        """The browser's round trip: OpenAI records the request and redirects back with a code."""
        params = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        code = f"code-{secrets.token_hex(8)}"
        self.codes[code] = params
        query = {"code": code, "state": params["state"], "scope": self.scope}
        if params["client_id"] == oauth.DYNAMIC_CLIENT:
            query["client_id"] = self.client_id
        return query


class Clock:
    def __init__(self, start: float = 2_000_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def fake(clock: Clock) -> FakeOpenAI:
    return FakeOpenAI(clock)


@pytest.fixture
def chatgpt_settings(tmp_path: Any) -> ChatGPTSettings:
    return ChatGPTSettings(state_dir=str(tmp_path / "chatgpt"), callback_port=8000, applicant_data_enabled=True,
                           deadline_seconds=240, max_output_chars=10_000, max_requests_per_day=5)


@pytest.fixture
def account(chatgpt_settings: ChatGPTSettings, fake: FakeOpenAI, clock: Clock) -> Iterator[ChatGPTAccount]:
    acct = ChatGPTAccount(chatgpt_settings, opener=fake.opener, clock=clock)
    chatgpt_account._accounts[chatgpt_settings.state_dir] = acct  # what get_account returns for these settings
    yield acct
    chatgpt_account._accounts.pop(chatgpt_settings.state_dir, None)


def sign_in(account: ChatGPTAccount, fake: FakeOpenAI) -> None:
    account.complete_sign_in(fake.authorize(account.start_sign_in("http://localhost/settings/ai")))


@pytest.fixture
def connected(account: ChatGPTAccount, fake: FakeOpenAI) -> ChatGPTAccount:
    sign_in(account, fake)
    return account


def stored(account: ChatGPTAccount, name: str) -> dict[str, Any] | None:
    path = os.path.join(account.settings.state_dir, name)
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


def secrets_of(account: ChatGPTAccount) -> list[str]:
    creds = stored(account, "credentials.json") or {}
    return [v for k, v in creds.items() if k in ("access_token", "refresh_token", "id_token") and v]


# --- sign-in ---


def test_sign_in_registers_verifies_and_stores_protected_credentials(account: ChatGPTAccount, fake: FakeOpenAI) -> None:
    url = account.start_sign_in("http://localhost/settings/ai")
    params = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    assert url.startswith(oauth.AUTHORIZE_URL + "?")
    assert params["client_id"] == "dynamic_agent_client" and params["agent_name_hint"] == "CareerOps"
    assert params["redirect_uri"] == "http://127.0.0.1:8000/auth/callback"
    assert params["code_challenge_method"] == "S256" and len(params["code_challenge"]) == 43
    assert params["scope"].split() == list(oauth.SCOPES) and params["resource"] == "https://api.openai.com/v1"
    assert params["ext_agent_host_id"].startswith("urn:uuid:") and params["response_type"] == "code"
    assert len(params["state"]) >= 32 and len(params["nonce"]) >= 32 and params["state"] != params["nonce"]

    account.complete_sign_in(fake.authorize(url))

    status = account.status()
    assert status["state"] == "connected" and status["plan_usage_authorized"] is True
    assert status["account"] == {"email": "jordan.sample@example.com", "name": "Jordan Sample"}
    assert stored(account, "registration.json")["client_id"] == CLIENT_ID
    assert stored(account, "host.json")["ext_agent_host_id"] == params["ext_agent_host_id"]
    directory = account.settings.state_dir
    assert stat.S_IMODE(os.stat(directory).st_mode) == 0o700
    for name in ("credentials.json", "registration.json", "host.json", "state.json"):
        assert stat.S_IMODE(os.stat(os.path.join(directory, name)).st_mode) == 0o600, name
    assert not [n for n in os.listdir(directory) if n.endswith(".tmp")]
    assert all(s not in json.dumps(status) for s in secrets_of(account)) and CLIENT_ID not in json.dumps(status)


def test_state_is_single_use_unexpired_and_known(account: ChatGPTAccount, fake: FakeOpenAI, clock: Clock) -> None:
    query = fake.authorize(account.start_sign_in("http://localhost/settings/ai"))
    with pytest.raises(AccountError) as unknown:
        account.complete_sign_in({**query, "state": "forged-state"})
    assert unknown.value.return_to is None
    account.complete_sign_in(query)
    with pytest.raises(AccountError, match="expired or was already used"):
        account.complete_sign_in(query)  # replay

    account.disconnect(forget=True)
    late = fake.authorize(account.start_sign_in("http://localhost/settings/ai"))
    clock.now += chatgpt_account.ATTEMPT_TTL + 1
    with pytest.raises(AccountError, match="expired"):
        account.complete_sign_in(late)
    assert stored(account, "credentials.json") is None


def test_denied_access_and_missing_code_save_nothing(account: ChatGPTAccount, fake: FakeOpenAI) -> None:
    query = fake.authorize(account.start_sign_in("http://localhost/settings/ai"))
    with pytest.raises(AccountError, match="wasn't granted") as denied:
        account.complete_sign_in({"state": query["state"], "error": "access_denied"})
    assert denied.value.return_to == "http://localhost/settings/ai"
    assert account.status()["sign_in_error"].startswith("ChatGPT access wasn't granted")
    query = fake.authorize(account.start_sign_in("http://localhost/settings/ai"))
    with pytest.raises(AccountError, match="no authorization code"):
        account.complete_sign_in({**query, "code": ""})
    assert stored(account, "credentials.json") is None


@pytest.mark.parametrize("change, message", [
    ({"claims": {"nonce": "another-nonce"}}, "doesn't belong to this sign-in"),
    ({"claims": {"aud": "oaiapp_someone_else"}}, "another client"),
    ({"claims": {"iss": "https://evil.example"}}, "wasn't issued by OpenAI"),
    ({"claims": {"exp": 1_000}}, "expired"),
    ({"claims": {"sub": None}}, "no subject"),
    ({"signing_key": "k-attacker"}, "signature is invalid"),  # same kid, another key
    ({"header": {"alg": "none", "kid": "k1"}}, "unexpected algorithm"),
    ({"header": {"alg": "RS256", "kid": "unknown-kid"}}, "signing key isn't published"),
])
def test_id_token_must_verify_before_anything_is_saved(account: ChatGPTAccount, fake: FakeOpenAI, change: dict,
                                                       message: str) -> None:
    fake.claims = change.get("claims", {})
    fake.header = change.get("header")
    if "signing_key" in change:
        attacker = key(change["signing_key"])
        fake.signing_key = Key(attacker.n, attacker.e, attacker.d, "k1")
    with pytest.raises(AccountError, match=message):
        sign_in(account, fake)
    assert stored(account, "credentials.json") is None
    assert account.status()["state"] == "not_connected"


def test_a_code_exchanged_without_the_right_verifier_is_refused(account: ChatGPTAccount, fake: FakeOpenAI) -> None:
    query = fake.authorize(account.start_sign_in("http://localhost/settings/ai"))
    fake.codes[query["code"]]["code_challenge"] = "a" * 43  # the code was issued for another verifier
    with pytest.raises(AccountError, match="couldn't be completed"):
        account.complete_sign_in(query)
    assert stored(account, "credentials.json") is None


def test_missing_plan_scope_connects_without_plan_usage(account: ChatGPTAccount, fake: FakeOpenAI) -> None:
    fake.scope = "openid profile email offline_access resource.invoke"
    query = fake.authorize(account.start_sign_in("http://localhost/settings/ai"))
    account.complete_sign_in({**query, "scope": " ".join(oauth.SCOPES)})  # the callback URL's scope is never trusted
    status = account.status()
    assert status["state"] == "connected" and status["plan_usage_authorized"] is False
    with pytest.raises(AccountError) as refused:
        account.check_usable()
    assert refused.value.reason == "plan_not_authorized"


def test_reauthorization_uses_the_issued_client_and_refuses_another_account(connected: ChatGPTAccount,
                                                                            fake: FakeOpenAI) -> None:
    host = stored(connected, "host.json")["ext_agent_host_id"]
    url = connected.start_sign_in("http://localhost/settings/ai")
    params = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    assert params["client_id"] == CLIENT_ID and "agent_name_hint" not in params
    assert params["login_hint"] == "jordan.sample@example.com" and params["id_token_hint"]
    assert params["ext_agent_host_id"] == host  # stable installation identity
    fake.sub = "someone-else"
    with pytest.raises(AccountError, match="different ChatGPT account"):
        connected.complete_sign_in(fake.authorize(url))
    fake.sub = "user-abc"
    connected.complete_sign_in(fake.authorize(connected.start_sign_in("http://localhost/settings/ai")))
    assert connected.status()["state"] == "connected"


# --- tokens: persistence, refresh, failures ---


def test_credentials_persist_across_restarts(connected: ChatGPTAccount, chatgpt_settings: ChatGPTSettings,
                                             fake: FakeOpenAI, clock: Clock) -> None:
    token = connected.access_token()
    restarted = ChatGPTAccount(chatgpt_settings, opener=fake.opener, clock=clock)
    assert restarted.access_token() == token and restarted.status()["state"] == "connected"
    assert restarted.host_id() == connected.host_id()
    assert fake.refresh_calls == 0


def test_concurrent_refresh_is_serialized_and_rotates_once(connected: ChatGPTAccount, chatgpt_settings: ChatGPTSettings,
                                                           fake: FakeOpenAI, clock: Clock) -> None:
    """Twelve callers in two 'processes' (separate account objects sharing the directory) with an expired token: one
    refresh, every caller gets the new token, and the rotated refresh token is the one stored."""
    other = ChatGPTAccount(chatgpt_settings, opener=fake.opener, clock=clock)
    clock.now += 3600
    fake.refresh_delay = 0.05
    barrier, results, errors = threading.Barrier(12), [], []

    def call(acct: ChatGPTAccount) -> None:
        barrier.wait()
        try:
            results.append(acct.access_token())
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=call, args=(connected if i % 2 else other,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert not errors and len(results) == 12 and len(set(results)) == 1
    assert fake.refresh_calls == 1
    creds = stored(connected, "credentials.json")
    assert creds["access_token"] == results[0] and creds["refresh_token"] == fake.current_refresh
    assert creds["id_token"]  # kept from the sign-in (refresh responses don't carry one)


@pytest.mark.parametrize("code", ["invalid_grant", "refresh_token_reused", "refresh_token_expired"])
def test_terminal_refresh_failure_requires_a_new_sign_in(connected: ChatGPTAccount, fake: FakeOpenAI, clock: Clock,
                                                         code: str) -> None:
    clock.now += 3600
    fake.refresh_error = (400, code)
    with pytest.raises(AccountError) as ended:
        connected.access_token()
    assert ended.value.reason == "needs_reauth"
    creds = stored(connected, "credentials.json")
    assert "access_token" not in creds and "refresh_token" not in creds and creds["id_token"]
    status = connected.status()
    assert status["state"] == "needs_reauth" and status["last_error"] == code
    with pytest.raises(AccountError):
        connected.access_token()
    assert fake.refresh_calls == 1  # never retried or reauthorized automatically
    fake.refresh_error = None
    sign_in(connected, fake)  # the applicant signs in again
    assert connected.status()["state"] == "connected"


@pytest.mark.parametrize("failure", [(500, "server_error"), (0, "")])
def test_transient_refresh_failure_keeps_the_credentials(connected: ChatGPTAccount, fake: FakeOpenAI, clock: Clock,
                                                         failure: tuple[int, str]) -> None:
    before = stored(connected, "credentials.json")
    clock.now += 3600
    fake.refresh_error = failure
    with pytest.raises(AccountError) as unavailable:
        connected.access_token()
    assert unavailable.value.reason == "unavailable"
    assert stored(connected, "credentials.json") == before and connected.status()["state"] == "connected"


def test_credential_replacement_is_atomic(connected: ChatGPTAccount, fake: FakeOpenAI, clock: Clock,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    before = stored(connected, "credentials.json")
    clock.now += 3600

    def crash(*args: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(chatgpt_account.os, "replace", crash)
    with pytest.raises(OSError):
        connected.access_token()
    monkeypatch.undo()
    assert stored(connected, "credentials.json") == before
    assert not [n for n in os.listdir(connected.settings.state_dir) if n.endswith(".tmp")]


# --- disconnect ---


def test_disconnect_revokes_remotely_and_keeps_the_registration(connected: ChatGPTAccount, fake: FakeOpenAI) -> None:
    refresh = stored(connected, "credentials.json")["refresh_token"]
    assert connected.disconnect() == "confirmed"
    assert fake.revoked == [{"token": refresh, "token_type_hint": "refresh_token", "client_id": CLIENT_ID}]
    assert stored(connected, "credentials.json") is None
    assert stored(connected, "registration.json")["client_id"] == CLIENT_ID
    assert connected.status()["state"] == "not_connected"
    with pytest.raises(AccountError) as refused:
        connected.check_usable()
    assert refused.value.reason == "not_connected"
    assert connected.disconnect() == "not_needed"


def test_unconfirmed_revocation_still_removes_local_credentials(connected: ChatGPTAccount, fake: FakeOpenAI) -> None:
    fake.revoke_statuses = [503, 503]
    assert connected.disconnect(forget=True) == "not_confirmed"
    assert len(fake.revoked) == 2  # one retry after a transient failure, no more
    assert stored(connected, "credentials.json") is None and stored(connected, "registration.json") is None
    assert connected.status()["last_error"] == "revocation_unconfirmed"


# --- the provider: streaming Responses API ---


def provider(fake: FakeOpenAI, clock: Callable[[], float] = time.monotonic, **kw: Any) -> ChatGPTSubscriptionProvider:
    kw.setdefault("deadline_seconds", 240)
    kw.setdefault("max_output_chars", 10_000)
    return ChatGPTSubscriptionProvider("gpt-6.2-sol", lambda timeout: "at-test", opener=fake.opener, clock=clock, **kw)


def test_structured_streaming_request_and_completed_reply(fake: FakeOpenAI) -> None:
    fake.stream = sse(*deltas(ANSWER), {"type": "response.metadata"}, completed(ANSWER), chunk=7)  # split anywhere
    reply = provider(fake, reasoning_levels=["low", "medium"]).complete(
        MESSAGES + [{"role": "assistant", "content": "Earlier answer."}, {"role": "user", "content": "Again."}],
        response_format=SCHEMA, extra={"reasoning": {"effort": "low"}})
    assert reply.content == ANSWER and reply.finish_reason == "stop"
    assert (reply.input_tokens, reply.output_tokens, reply.reasoning_tokens) == (120, 40, 10)
    assert reply.response_id == "resp_123" and reply.cost_usd is None
    sent = fake.requests[0]
    body = sent["body"]
    assert body["stream"] is True and body["store"] is False and body["model"] == "gpt-6.2-sol"
    assert body["instructions"] == MESSAGES[0]["content"]
    assert [i["role"] for i in body["input"]] == ["user", "assistant", "user"]
    assert body["input"][0]["content"] == [{"type": "input_text", "text": MESSAGES[1]["content"]}]
    assert body["input"][1]["content"] == [{"type": "output_text", "text": "Earlier answer."}]
    assert body["text"] == {"format": {"type": "json_schema", "name": "town", "strict": True,
                                       "schema": SCHEMA["json_schema"]["schema"]}}
    assert body["reasoning"] == {"effort": "low"}
    assert not {"max_output_tokens", "temperature", "metadata", "truncation", "user", "previous_response_id",
                "messages", "response_format"} & set(body)
    assert sent["headers"]["Authorization"] == "Bearer at-test" and sent["headers"]["Accept"] == "text/event-stream"


def test_reasoning_effort_is_sent_only_when_the_model_advertises_it(fake: FakeOpenAI) -> None:
    provider(fake, reasoning_levels=[]).complete(MESSAGES, extra={"reasoning": {"effort": "high"}})
    provider(fake, reasoning_levels=["low"]).complete(MESSAGES, extra={"reasoning": {"effort": "high"}})
    assert all("reasoning" not in r["body"] for r in fake.requests)


@pytest.mark.parametrize("bad", [
    {"tools": [{"type": "function", "function": {"name": "x"}}]},
    {"messages": MESSAGES + [{"role": "tool", "content": "result", "tool_call_id": "1"}]},
    {"extra": {"provider": {"data_collection": "deny"}}},
    {"response_format": {"type": "json_object"}},
])
def test_unsupported_requests_are_refused_before_any_call(fake: FakeOpenAI, bad: dict) -> None:
    with pytest.raises(ProviderError) as refused:
        provider(fake).complete(bad.get("messages", MESSAGES), bad.get("tools", ()),
                                response_format=bad.get("response_format"), extra=bad.get("extra"))
    assert refused.value.reason == "unsupported_capability" and fake.requests == []


@pytest.mark.parametrize("events, fail, reason", [
    (deltas(ANSWER), None, "interrupted"),  # the stream ends without a terminal event
    (deltas(ANSWER), ConnectionResetError(), "interrupted"),
    (deltas(ANSWER), TimeoutError(), "stalled"),  # no data within the idle limit: closed locally
    (deltas(ANSWER) + [{"type": "response.incomplete", "response": {
        "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}}], None, "truncated"),
    (deltas(ANSWER) + [{"type": "response.incomplete", "response": {
        "status": "incomplete", "incomplete_details": {"reason": "content_filter"}}}], None, "refused"),
    (deltas(ANSWER) + [{"type": "response.failed", "response": {"status": "failed", "error": {"code": "server_error"}}}],
     None, "chatgpt_error"),
    ([{"type": "error", "code": "server_error", "message": "boom"}], None, "chatgpt_error"),
    ([{"type": "response.refusal.delta", "delta": "I can't"}, completed("")], None, "refused"),
    (deltas(ANSWER) + [completed(ANSWER, status="in_progress")], None, "incomplete"),
])
def test_partial_output_is_never_a_success(fake: FakeOpenAI, events: list, fail: BaseException | None,
                                           reason: str) -> None:
    fake.stream, fake.stream_fail = sse(*events), fail
    with pytest.raises(ProviderError) as failed:
        provider(fake).complete(MESSAGES, response_format=SCHEMA)
    assert failed.value.reason == reason
    assert failed.value.reply is None or failed.value.reply.content is None


def test_total_deadline_and_output_cap(fake: FakeOpenAI) -> None:
    ticks = iter(range(0, 10_000, 100))
    fake.stream = sse(*deltas(ANSWER), completed(ANSWER), chunk=5)
    with pytest.raises(ProviderError) as late:
        provider(fake, clock=lambda: next(ticks), deadline_seconds=240).complete(MESSAGES)
    assert late.value.reason == "deadline"

    fake.stream = sse({"type": "response.output_text.delta", "delta": "x" * 600},
                      {"type": "response.output_text.delta", "delta": "x" * 600}, completed("x" * 1200))
    with pytest.raises(ProviderError) as long:
        provider(fake, max_output_chars=1000).complete(MESSAGES)
    assert long.value.reason == "output_limit"


@pytest.mark.parametrize("status, body, reason", [
    (429, {"error": {"code": "subscription_sharing_usage_limit_exceeded", "message": "limit"}}, "usage_limit"),
    (429, {"error": {"code": "rate_limit_exceeded"}}, "chatgpt_rate_limited"),
    (403, {"error": {"code": "user_not_eligible"}}, "not_eligible"),
    (400, {"error": {"code": "unsupported_capability", "param": "temperature"}}, "unsupported_capability"),
    (503, {"error": {"code": "usage_unavailable"}}, "usage_unavailable"),
    (401, {"error": {"code": "invalid_user"}}, "chatgpt_auth"),
    (500, {}, "chatgpt_error"),
])
def test_documented_errors_are_classified(fake: FakeOpenAI, status: int, body: dict, reason: str) -> None:
    fake.responses_error = http_error(RESPONSES_URL, status, body)
    with pytest.raises(ProviderError) as failed:
        provider(fake).complete(MESSAGES)
    assert failed.value.reason == reason and failed.value.status == status
    assert set(failed.value.diagnostics) <= {"error_code", "param", "retry_after_seconds"}  # codes only, never text
    if reason == "unsupported_capability":
        assert failed.value.diagnostics["param"] == "temperature"


# --- metering: gate, ceiling, pause, no fallback ---


@pytest.fixture
def factory(connection: Connection) -> Callable[[], Session]:
    return lambda: _session(connection)


@pytest.fixture
def gen(chatgpt_settings: ChatGPTSettings, monkeypatch: pytest.MonkeyPatch) -> GenerationSettings:
    def no_paid_provider(*args: Any, **kw: Any) -> None:
        raise AssertionError("a ChatGPT plan call must never reach OpenRouter or another provider")

    monkeypatch.setattr(ai_usage, "build_generation_provider", no_paid_provider)
    return GenerationSettings(models=(SOL, ROUTER), default_model=None, openrouter_api_key="sk-or-test-key",
                              chatgpt=chatgpt_settings)


def metered(factory: Callable[[], Session], gen: GenerationSettings, **kw: Any) -> ai_usage.MeteredReply:
    return ai_usage.metered_completion(factory, gen, SOL.id, MESSAGES, kind="chatgpt_test", response_format=SCHEMA,
                                       now=kw.pop("now", DAY), **kw)


def runs(factory: Callable[[], Session]) -> list[AgentRun]:
    with factory() as s:
        return list(s.scalars(select(AgentRun).where(AgentRun.kind == "chatgpt_test").order_by(AgentRun.started_at)))


def test_applicant_data_stays_off_until_enabled(factory: Callable[[], Session], gen: GenerationSettings,
                                                connected: ChatGPTAccount, fake: FakeOpenAI) -> None:
    off = replace(gen, chatgpt=replace(gen.chatgpt, applicant_data_enabled=False))
    with pytest.raises(ai_usage.SubscriptionDisabledError, match="not enabled for applicant data"):
        metered(factory, off)
    with pytest.raises(ai_usage.SubscriptionDisabledError):  # an injected provider doesn't bypass the gate
        metered(factory, off, provider=provider(fake))
    assert fake.requests == [] and runs(factory) == []


def test_a_metered_plan_call_succeeds_and_is_recorded_without_cost(factory: Callable[[], Session],
                                                                   gen: GenerationSettings, connected: ChatGPTAccount,
                                                                   fake: FakeOpenAI) -> None:
    result = metered(factory, gen)
    assert result.data == {"name": "Exampleton"}
    (run,) = runs(factory)
    assert (run.provider, run.model, run.status, run.cost_status) == ("chatgpt", "gpt-6.2-sol", "succeeded", "none")
    assert run.estimated_cost_usd is None and run.reported_cost_usd is None
    assert (run.input_tokens, run.output_tokens, run.provider_request_id) == (120, 40, "resp_123")
    assert fake.requests[0]["headers"]["Authorization"] == f"Bearer {stored(connected, 'credentials.json')['access_token']}"
    assert ai_usage.usage_summary(factory(), gen, DAY)["reported_spent_usd"] == 0  # the USD budget is untouched


@pytest.mark.parametrize("state, reason", [("not_connected", "No ChatGPT account"), ("paused", "paused"),
                                           ("unlisted", "isn't available to the connected")])
def test_refused_before_any_request_when_the_account_cant_be_used(factory: Callable[[], Session],
                                                                  gen: GenerationSettings, account: ChatGPTAccount,
                                                                  fake: FakeOpenAI, state: str, reason: str) -> None:
    if state != "not_connected":
        sign_in(account, fake)
    if state == "paused":
        account.pause("usage_limit")
    if state == "unlisted":
        fake.models = [m for m in fake.models if m["slug"] != "gpt-6.2-sol"]
    with pytest.raises(ai_usage.SubscriptionUnavailableError, match=reason):
        metered(factory, gen)
    assert fake.requests == [] and runs(factory) == []


def test_usage_limit_pauses_plan_usage_and_is_never_retried(factory: Callable[[], Session], gen: GenerationSettings,
                                                            connected: ChatGPTAccount, fake: FakeOpenAI) -> None:
    fake.responses_error = http_error(RESPONSES_URL, 429, {"error": {"code": "subscription_sharing_usage_limit_exceeded"}})
    with pytest.raises(ProviderError) as exhausted:
        metered(factory, gen)
    assert exhausted.value.reason == "usage_limit" and "Manage usage" in ai_usage.describe(exhausted.value)
    assert len(fake.requests) == 1  # no retry, no fallback (build_generation_provider would fail the test)
    assert connected.status()["paused"] is True and connected.status()["paused_reason"] == "usage_limit"
    (run,) = runs(factory)
    assert (run.status, run.error_type, run.cost_status) == ("failed", "usage_limit", "none")

    fake.responses_error = None
    with pytest.raises(ai_usage.SubscriptionUnavailableError, match="paused"):
        metered(factory, gen)
    assert len(fake.requests) == 1
    connected.resume()  # the applicant's decision
    assert metered(factory, gen).data == {"name": "Exampleton"}


def test_a_rejected_session_asks_for_a_new_sign_in(factory: Callable[[], Session], gen: GenerationSettings,
                                                   connected: ChatGPTAccount, fake: FakeOpenAI) -> None:
    fake.responses_error = http_error(RESPONSES_URL, 401, {"error": {"code": "invalid_user"}})
    with pytest.raises(ProviderError):
        metered(factory, gen)
    assert connected.status()["state"] == "needs_reauth"
    with pytest.raises(ai_usage.SubscriptionUnavailableError, match="sign in again"):
        metered(factory, gen)
    assert len(fake.requests) == 1


def test_incomplete_responses_fail_the_run(factory: Callable[[], Session], gen: GenerationSettings,
                                           connected: ChatGPTAccount, fake: FakeOpenAI) -> None:
    fake.stream = sse(*deltas(ANSWER))  # cut off before response.completed
    with pytest.raises(ProviderError) as failed:
        metered(factory, gen)
    assert failed.value.reason == "interrupted"
    (run,) = runs(factory)
    assert run.status == "failed" and run.error_type == "interrupted"


def test_the_local_daily_ceiling_counts_every_attempt(factory: Callable[[], Session], gen: GenerationSettings,
                                                      connected: ChatGPTAccount, fake: FakeOpenAI) -> None:
    gen = replace(gen, chatgpt=replace(gen.chatgpt, max_requests_per_day=2))
    connected.settings = gen.chatgpt  # what get_account sees for these settings
    chatgpt_account._accounts[gen.chatgpt.state_dir] = connected
    metered(factory, gen)
    fake.stream = sse(*deltas(ANSWER))
    with pytest.raises(ProviderError):
        metered(factory, gen)  # a failed attempt still counts
    with pytest.raises(ai_usage.SubscriptionLimitError, match="daily limit of 2"):
        metered(factory, gen)
    assert len(fake.requests) == 2
    fake.stream = sse(*deltas(ANSWER), completed(ANSWER))
    assert metered(factory, gen, now=DAY.replace(day=10)).data == {"name": "Exampleton"}  # a new UTC day


def test_concurrent_plan_requests_cannot_pass_the_ceiling(engine: Engine, gen: GenerationSettings) -> None:
    gen = replace(gen, chatgpt=replace(gen.chatgpt, max_requests_per_day=2))
    when = datetime(2032, 7, 1, tzinfo=timezone.utc)
    barrier, results = threading.Barrier(6), []

    def attempt() -> None:
        barrier.wait()
        try:
            results.append(ai_usage.reserve(lambda: Session(engine), gen, SOL, kind="chatgpt_race", estimate=None, now=when))
        except ai_usage.SubscriptionLimitError as exc:
            results.append(exc)

    threads = [threading.Thread(target=attempt) for _ in range(6)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)
        assert sum(isinstance(r, uuid.UUID) for r in results) == 2, results
    finally:
        with Session(engine) as s:
            s.execute(delete(AgentRun).where(AgentRun.kind == "chatgpt_race"))
            s.commit()


def test_openrouter_and_local_calls_are_unchanged(factory: Callable[[], Session], gen: GenerationSettings) -> None:
    """Adding the chatgpt provider changes nothing for the other providers: OpenRouter still needs a priced model
    (refused here before any call by the fake catalog) and never consults the ChatGPT account."""
    from app.agent.pricing import PricingUnavailableError

    class NoPrice:
        def price(self, model: str) -> Any:
            raise PricingUnavailableError("no price")

    with pytest.raises(PricingUnavailableError):
        ai_usage.metered_completion(factory, gen, ROUTER.id, MESSAGES, kind="chatgpt_test", catalog=NoPrice())  # type: ignore[arg-type]


def test_credentials_never_reach_the_database_or_logs(factory: Callable[[], Session], gen: GenerationSettings,
                                                      account: ChatGPTAccount, fake: FakeOpenAI, clock: Clock,
                                                      caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    sign_in(account, fake)
    clock.now += 3600
    account.access_token()  # a refresh
    metered(factory, gen)
    fake.responses_error = http_error(RESPONSES_URL, 500, {"error": {"message": "echo at-secret"}})
    with pytest.raises(ProviderError):
        metered(factory, gen)
    every = secrets_of(account) + [CLIENT_ID]
    with factory() as s:
        dumped = json.dumps([[str(v) for v in row] for row in s.execute(text(
            "SELECT error, error_type, diagnostics::text, provider_request_id FROM agent_runs WHERE kind = 'chatgpt_test'"))])
    assert all(secret not in dumped for secret in every)
    assert all(secret not in caplog.text for secret in every)


# --- configuration and API ---


def test_chatgpt_models_are_allowlisted_and_never_the_implicit_default(monkeypatch: pytest.MonkeyPatch) -> None:
    assert parse_generation_models("chatgpt:gpt-6.2-sol") == (SOL,)
    assert SOL.subscription and not SOL.local
    monkeypatch.setenv("GENERATION_MODELS", "chatgpt:gpt-6.2-sol,openrouter:example/cheap-model")
    monkeypatch.delenv("GENERATION_DEFAULT_MODEL", raising=False)
    settings = get_generation_settings()
    assert settings.default_model is None and settings.chatgpt.applicant_data_enabled is False
    assert settings.chatgpt.max_requests_per_day == 40 and settings.chatgpt.state_dir == os.environ["CHATGPT_STATE_DIR"]


@pytest.fixture
def api(client: TestClient, gen: GenerationSettings, account: ChatGPTAccount) -> Iterator[TestClient]:
    app.dependency_overrides[get_generation_settings] = lambda: gen
    yield client


def test_status_endpoint_shows_the_connection_without_secrets(api: TestClient, account: ChatGPTAccount,
                                                              fake: FakeOpenAI) -> None:
    before = api.get("/api/ai/chatgpt").json()
    assert before["state"] == "not_connected" and before["models"] == [] and before["account"] is None
    sign_in(account, fake)
    r = api.get("/api/ai/chatgpt")
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "connected" and body["plan_usage_authorized"] is True
    assert body["account"]["email"] == "jordan.sample@example.com"
    assert [m["slug"] for m in body["models"]] == ["gpt-6.2-sol", "gpt-6-luna"]  # listed only, server order
    assert body["models"][0]["reasoning_levels"] == ["low", "medium"]
    assert body["configured_models"] == [{"id": "chatgpt:gpt-6.2-sol", "model": "gpt-6.2-sol", "in_account": True}]
    assert body["manage_usage_url"] == "https://chatgpt.com/settings/usage"
    assert body["applicant_data_enabled"] is True and body["max_requests_per_day"] == 5
    assert "isn't documented" in body["privacy"] or "doesn't say" in body["privacy"]
    assert all(s not in r.text for s in secrets_of(account) + [CLIENT_ID])
    status = api.get("/api/ai/generation").json()
    assert {m["id"]: m["available"] for m in status["models"]}["chatgpt:gpt-6.2-sol"] is True


def test_generation_status_hides_plan_models_until_enabled(api: TestClient, gen: GenerationSettings,
                                                           account: ChatGPTAccount, fake: FakeOpenAI) -> None:
    sign_in(account, fake)
    app.dependency_overrides[get_generation_settings] = lambda: replace(
        gen, chatgpt=replace(gen.chatgpt, applicant_data_enabled=False))
    models = {m["id"]: m for m in api.get("/api/ai/generation").json()["models"]}
    assert models["chatgpt:gpt-6.2-sol"]["available"] is False and models["chatgpt:gpt-6.2-sol"]["provider"] == "chatgpt"


def test_connect_requires_the_csrf_header_and_a_trusted_same_origin(api: TestClient) -> None:
    assert api.post("/api/ai/chatgpt/connect", headers={"X-CareerOps-Request": "0"}).status_code == 403
    assert api.post("/api/ai/chatgpt/connect", headers={"Origin": "http://evil.example"}).status_code == 403
    assert api.post("/api/ai/chatgpt/connect", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert api.post("/api/ai/chatgpt/connect", headers={"Host": "evil.example"}).status_code == 400
    assert api.post("/api/ai/chatgpt/disconnect", json={}, headers={"X-CareerOps-Request": "0"}).status_code == 403
    assert api.post("/api/ai/chatgpt/resume", headers={"Origin": "null"}).status_code == 403
    r = api.post("/api/ai/chatgpt/connect")
    assert r.status_code == 200 and r.json()["authorization_url"].startswith(oauth.AUTHORIZE_URL)


def test_every_state_changing_account_route_needs_csrf_protection(api: TestClient, account: ChatGPTAccount,
                                                                   fake: FakeOpenAI) -> None:
    """Connect, disconnect, Forget account (disconnect with forget) and resume, plus any route added later under these
    paths: refused without the header, with a foreign or null Origin, cross-site fetch metadata or a foreign Host."""
    sign_in(account, fake)
    routes = [r for top in app.routes for r in (top.original_router.routes if hasattr(top, "original_router") else [top])]
    assert any(getattr(r, "path", None) == "/auth/callback" for r in routes)  # the walk sees every router
    changing = sorted({(route.path, method) for route in routes
                       if getattr(route, "path", "").startswith(("/api/ai/chatgpt", "/auth"))
                       for method in getattr(route, "methods", set()) - {"GET", "HEAD", "OPTIONS"}})
    assert changing == [("/api/ai/chatgpt/connect", "POST"), ("/api/ai/chatgpt/disconnect", "POST"),
                        ("/api/ai/chatgpt/resume", "POST")]
    attacks = [({"X-CareerOps-Request": "0"}, 403), ({"Origin": "http://evil.example"}, 403), ({"Origin": "null"}, 403),
               ({"Sec-Fetch-Site": "same-site"}, 403), ({"Host": "evil.example"}, 400)]
    for path, method in changing:
        for body in ({"forget": True}, {"forget": False}) if path.endswith("disconnect") else (None,):
            for headers, status in attacks:
                r = api.request(method, path, json=body, headers=headers)
                assert r.status_code == status, (path, body, headers, r.status_code)
    assert account.status()["state"] == "connected" and stored(account, "registration.json")["subject"]
    assert fake.revoked == []  # nothing reached OpenAI
    assert api.post("/api/ai/chatgpt/disconnect", json={"forget": True}).json() == {"revocation": "confirmed"}
    assert stored(account, "registration.json") is None  # Forget account, through the legitimate request


def test_callback_is_refused_for_a_foreign_host_without_using_the_sign_in(api: TestClient, account: ChatGPTAccount,
                                                                         fake: FakeOpenAI) -> None:
    query = fake.authorize(api.post("/api/ai/chatgpt/connect").json()["authorization_url"])
    for host in ("evil.example", "127.0.0.1.evil.example", "192.168.1.20:8000"):
        assert api.get("/auth/callback", params=query, headers={"Host": host}, follow_redirects=False).status_code == 400
    assert account.status()["state"] == "not_connected"
    r = api.get("/auth/callback", params=query, headers={"Host": "127.0.0.1:8000"}, follow_redirects=False)
    assert r.status_code == 303 and account.status()["state"] == "connected"


def test_callback_completes_the_sign_in_and_returns_to_settings(api: TestClient, account: ChatGPTAccount,
                                                                fake: FakeOpenAI) -> None:
    query = fake.authorize(api.post("/api/ai/chatgpt/connect").json()["authorization_url"])
    r = api.get("/auth/callback", params=query, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "http://localhost/settings/ai?chatgpt=connected"
    assert r.headers["cache-control"] == "no-store" and r.headers["referrer-policy"] == "no-referrer"
    assert account.status()["state"] == "connected"

    replay = api.get("/auth/callback", params=query, follow_redirects=False)
    assert replay.status_code == 400 and "already used" in replay.text and query["code"] not in replay.text
    forged = api.get("/auth/callback", params={"state": "<script>x</script>", "code": "c"}, follow_redirects=False)
    assert forged.status_code == 400 and "<script>" not in forged.text

    failing = fake.authorize(api.post("/api/ai/chatgpt/connect").json()["authorization_url"])
    fake.claims = {"aud": "oaiapp_other"}
    r = api.get("/auth/callback", params=failing, follow_redirects=False)
    assert r.headers["location"] == "http://localhost/settings/ai?chatgpt=failed"
    assert "another client" in api.get("/api/ai/chatgpt").json()["sign_in_error"]


def test_disconnect_and_resume_endpoints(api: TestClient, account: ChatGPTAccount, fake: FakeOpenAI) -> None:
    sign_in(account, fake)
    account.pause("usage_limit")
    assert api.post("/api/ai/chatgpt/resume").json() == {"paused": False}
    assert account.status()["paused"] is False
    r = api.post("/api/ai/chatgpt/disconnect", json={"forget": False})
    assert r.status_code == 200 and r.json() == {"revocation": "confirmed"}
    assert api.get("/api/ai/chatgpt").json()["state"] == "not_connected"
    assert api.post("/api/ai/chatgpt/disconnect", json={"forget": "yes please"}).status_code == 422


def test_unwritable_storage_is_a_clear_503(api: TestClient, gen: GenerationSettings, tmp_path: Any) -> None:
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("")
    unwritable = replace(gen, chatgpt=replace(gen.chatgpt, state_dir=str(blocked / "chatgpt")))
    app.dependency_overrides[get_generation_settings] = lambda: unwritable
    r = api.get("/api/ai/chatgpt")
    assert r.status_code == 503 and "storage isn't available" in r.json()["detail"]
    assert api.post("/api/ai/chatgpt/connect").status_code == 503


def test_the_callback_query_never_reaches_the_access_log() -> None:
    assert any(isinstance(f, RedactCallbackQuery) for f in logging.getLogger("uvicorn.access").filters)
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("127.0.0.1:5000", "GET", "/auth/callback?code=secret-code&state=s1", "1.1", 303), None)
    RedactCallbackQuery().filter(record)
    assert "secret-code" not in record.getMessage() and "/auth/callback?[redacted]" in record.getMessage()
    other = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                              ("127.0.0.1:5000", "GET", "/api/jobs?q=x", "1.1", 200), None)
    RedactCallbackQuery().filter(other)
    assert "/api/jobs?q=x" in other.getMessage()
