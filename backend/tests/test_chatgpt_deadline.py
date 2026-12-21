"""One wall-clock deadline for a ChatGPT plan request, against real sockets: a local TLS server (self-signed certificate
made with the openssl CLI) that stalls or trickles bytes at each phase (connecting, the TLS handshake, the response
headers, the stream) and a token refresh that does the same. Every request must end by its deadline, whatever the server
does; a silent connection fails sooner (IDLE_SECONDS). No threads are left running by the transport. No network beyond
127.0.0.1, no real OpenAI requests."""
import fcntl
import json
import os
import socket
import ssl
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from app.agent import bounded_http
from app.agent.chatgpt_provider import ChatGPTSubscriptionProvider
from app.agent.provider import ProviderError
from app.config import ChatGPTSettings
from app.services import chatgpt_account

DEADLINE = 1.0
SLACK = 0.6  # scheduling and teardown on a loaded machine
MESSAGES = [{"role": "system", "content": "Answer briefly."}, {"role": "user", "content": "Name a town."}]


@pytest.fixture(scope="module")
def tls(tmp_path_factory: pytest.TempPathFactory) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    """(server context, client context trusting only the test certificate)."""
    d = tmp_path_factory.mktemp("tls")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", str(d / "key.pem"), "-out", str(d / "cert.pem")],
                   check=True, capture_output=True)
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(d / "cert.pem", d / "key.pem")
    return server, ssl.create_default_context(cafile=str(d / "cert.pem"))


class Server:
    """Accepts connections on 127.0.0.1 and runs `behaviour(conn, stop)` for each (optionally after TLS + reading the
    request). Stopped and joined at teardown."""

    def __init__(self, behaviour: Callable[[Any, threading.Event], None], context: ssl.SSLContext | None,
                 backlog: int = 8) -> None:
        self.listener = socket.create_server(("127.0.0.1", 0), backlog=backlog)
        self.port = self.listener.getsockname()[1]
        self.behaviour, self.context, self.stop = behaviour, context, threading.Event()
        self.requests: list[bytes] = []
        self.threads = [threading.Thread(target=self._accept, daemon=True)]
        self.threads[0].start()

    def _accept(self) -> None:
        self.listener.settimeout(0.1)
        while not self.stop.is_set():
            try:
                conn, _ = self.listener.accept()
            except (TimeoutError, OSError):
                continue
            t = threading.Thread(target=self._serve, args=(conn,), daemon=True)
            self.threads.append(t)
            t.start()

    def _serve(self, conn: socket.socket) -> None:
        try:
            if self.context is not None:
                conn.settimeout(5)
                conn = self.context.wrap_socket(conn, server_side=True)
                data = b""
                while b"\r\n\r\n" not in data:
                    data += conn.recv(65536)
                head, _, body = data.partition(b"\r\n\r\n")
                length = next((int(line.split(b":")[1]) for line in head.split(b"\r\n")
                               if line.lower().startswith(b"content-length:")), 0)
                while len(body) < length:
                    body += conn.recv(65536)
                self.requests.append(head + b"\r\n\r\n" + body)
            self.behaviour(conn, self.stop)
        except (OSError, ssl.SSLError):
            pass  # the client closed the connection: expected when it gives up
        finally:
            conn.close()

    def url(self, path: str = "/v1/responses") -> str:
        return f"https://127.0.0.1:{self.port}{path}"

    def close(self) -> None:
        self.stop.set()
        self.listener.close()
        for t in self.threads:
            t.join(timeout=5)
        assert not any(t.is_alive() for t in self.threads)


@pytest.fixture
def serve(tls: tuple[ssl.SSLContext, ssl.SSLContext]) -> Iterator[Callable[..., Server]]:
    servers: list[Server] = []

    def start(behaviour: Callable[[Any, threading.Event], None], *, raw: bool = False, backlog: int = 8) -> Server:
        servers.append(Server(behaviour, None if raw else tls[0], backlog))
        return servers[-1]
    yield start
    for s in servers:
        s.close()


GIVE_UP = 8.0  # the test servers stop after this, so a transport regression fails the timing assertion, never hangs


def drip(conn: Any, stop: threading.Event, first: bytes, piece: bytes, every: float = 0.05) -> None:
    conn.sendall(first)
    end = time.monotonic() + GIVE_UP
    while not stop.wait(every) and time.monotonic() < end:
        conn.sendall(piece)


def idle(conn: Any, stop: threading.Event) -> None:
    stop.wait(GIVE_UP)


def sse(*events: dict[str, Any]) -> bytes:
    return b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events)


STREAM_HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
DELTA = {"type": "response.output_text.delta", "delta": "Ex"}
COMPLETED = {"type": "response.completed", "response": {"id": "resp_1", "status": "completed", "output": [
    {"type": "message", "content": [{"type": "output_text", "text": "Exampleton"}]}],
    "usage": {"input_tokens": 10, "output_tokens": 3}}}


def opener(server: Server, client: ssl.SSLContext) -> Callable[..., Any]:
    """The production transport, pointed at the local server instead of api.openai.com / auth.openai.com."""
    def open_(req: urllib.request.Request, timeout: float = 30) -> Any:
        local = urllib.request.Request(server.url(urllib.parse.urlsplit(req.full_url).path), data=req.data,
                                       headers=dict(req.header_items()), method=req.get_method())
        return bounded_http.urlopen(local, timeout, context=client)
    return open_


def provider(open_: Callable[..., Any], token: Callable[[float], str] = lambda timeout: "at-test",
             deadline: float = DEADLINE) -> ChatGPTSubscriptionProvider:
    return ChatGPTSubscriptionProvider("gpt-6.2-sol", token, deadline_seconds=deadline, max_output_chars=10_000,
                                       opener=open_)


def timed(call: Callable[[], Any]) -> tuple[BaseException | None, float]:
    start = time.monotonic()
    try:
        call()
    except BaseException as exc:  # noqa: BLE001
        return exc, time.monotonic() - start
    return None, time.monotonic() - start


def threads_now() -> set[threading.Thread]:
    return set(threading.enumerate())


# --- the transport works end to end -------------------------------------------------------------------------------

def test_a_complete_chunked_stream_succeeds_through_the_bounded_transport(serve: Callable[..., Server],
                                                                           tls: tuple) -> None:
    def ok(conn: Any, stop: threading.Event) -> None:
        body = sse(DELTA, COMPLETED)
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n")
        for i in range(0, len(body), 40):
            piece = body[i:i + 40]
            conn.sendall(f"{len(piece):x}\r\n".encode() + piece + b"\r\n")
        conn.sendall(b"0\r\n\r\n")
        stop.wait(1)
    server = serve(ok)
    before = threads_now()
    reply = provider(opener(server, tls[1])).complete(MESSAGES)
    assert reply.content == "Exampleton" and reply.finish_reason == "stop"
    head = server.requests[0].split(b"\r\n\r\n")[0].lower()
    assert b"authorization: bearer at-test" in head and b"connection: close" in head and b"host: 127.0.0.1" in head
    assert threads_now() - before - set(server.threads) == set()  # the transport starts no threads


def test_an_error_status_is_classified_like_before(serve: Callable[..., Server], tls: tuple) -> None:
    body = json.dumps({"error": {"code": "subscription_sharing_usage_limit_exceeded"}}).encode()
    server = serve(lambda conn, stop: conn.sendall(
        b"HTTP/1.1 429 Too Many Requests\r\nContent-Type: application/json\r\nContent-Length: "
        + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body))
    with pytest.raises(ProviderError) as failed:
        provider(opener(server, tls[1])).complete(MESSAGES)
    assert failed.value.reason == "usage_limit"


def test_certificates_are_verified(serve: Callable[..., Server]) -> None:
    server = serve(idle)
    req = urllib.request.Request(server.url(), data=b"{}", method="POST")
    with pytest.raises(ssl.SSLCertVerificationError):
        bounded_http.urlopen(req, DEADLINE)  # the system CAs don't trust the test certificate


def test_only_https_is_allowed() -> None:
    with pytest.raises(ValueError):
        bounded_http.urlopen(urllib.request.Request("http://127.0.0.1:9/v1/responses"), DEADLINE)


# --- stalled and trickling servers end by the deadline -------------------------------------------------------------

PHASES = {
    # the TLS handshake: silent, or a TLS record that never finishes arriving
    "handshake stalls": (idle, True),
    "handshake trickles": (lambda conn, stop: drip(conn, stop, b"\x16\x03\x03\x40\x00", b"\x00"), True),
    # the response headers: silent, or one header line that grows forever
    "headers stall": (idle, False),
    "headers trickle": (lambda conn, stop: drip(conn, stop, b"HTTP/1.1 200 OK\r\nX-Pad: ", b"a"), False),
    # the stream: silent after the first event, keep-alive comments forever, or small deltas forever
    "stream stalls": (lambda conn, stop: (conn.sendall(STREAM_HEAD + sse(DELTA)), stop.wait(GIVE_UP)), False),
    "stream sends comments forever": (lambda conn, stop: drip(conn, stop, STREAM_HEAD, b": keep-alive\n\n"), False),
    "stream sends small deltas forever": (lambda conn, stop: drip(conn, stop, STREAM_HEAD, sse(DELTA)), False),
}


@pytest.mark.parametrize("phase", PHASES)
def test_every_phase_ends_by_the_deadline(serve: Callable[..., Server], tls: tuple, phase: str) -> None:
    behaviour, raw = PHASES[phase]
    server = serve(behaviour, raw=raw)
    before = threads_now()
    error, elapsed = timed(lambda: provider(opener(server, tls[1])).complete(MESSAGES))
    assert isinstance(error, ProviderError) and error.reason == "deadline", error
    assert DEADLINE - 0.05 <= elapsed < DEADLINE + SLACK
    assert error.diagnostics["cancelled"] == "local" and error.diagnostics["provider_cancellation"] == "unconfirmed"
    assert error.reply is None  # never partial text
    assert threads_now() - before - set(server.threads) == set()


def test_connecting_ends_by_the_deadline(serve: Callable[..., Server], tls: tuple) -> None:
    """A listener whose accept queue is full drops new SYNs, so connect() waits (Linux)."""
    server = serve(idle, raw=True, backlog=0)
    server.stop.set()  # accept nothing: the queue stays full
    fillers = []
    for _ in range(4):
        s = socket.socket()
        s.setblocking(False)
        s.connect_ex(("127.0.0.1", server.port))
        fillers.append(s)
    try:
        error, elapsed = timed(lambda: provider(opener(server, tls[1])).complete(MESSAGES))
    finally:
        for s in fillers:
            s.close()
    assert isinstance(error, ProviderError) and error.reason == "deadline", error
    assert elapsed < DEADLINE + SLACK


def test_a_silent_connection_fails_sooner_than_the_deadline(serve: Callable[..., Server], tls: tuple,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bounded_http, "IDLE_SECONDS", 0.3)
    server = serve(PHASES["stream stalls"][0])
    error, elapsed = timed(lambda: provider(opener(server, tls[1]), deadline=5).complete(MESSAGES))
    assert isinstance(error, ProviderError) and error.reason == "stalled", error
    assert elapsed < 0.3 + SLACK
    assert error.diagnostics["cancelled"] == "local"


# --- the token refresh is part of the same deadline ------------------------------------------------------------------

@pytest.fixture
def expiring(tmp_path: Any) -> Callable[..., chatgpt_account.ChatGPTAccount]:
    """A connected account whose access token needs a refresh, with its requests sent through `open_`."""
    def make(open_: Callable[..., Any]) -> chatgpt_account.ChatGPTAccount:
        settings = ChatGPTSettings(state_dir=str(tmp_path / "chatgpt"))
        account = chatgpt_account.ChatGPTAccount(settings, opener=open_)
        account._write("registration.json", {"client_id": "oaiapp_test", "sub": "user-abc"})
        account._write("credentials.json", {"access_token": "at-old", "refresh_token": "rt-old", "id_token": "x",
                                            "expires_at": time.time() + 10, "scopes": ["chatgpt.tokens.use.direct"]})
        return account
    return make


def test_a_trickling_token_refresh_ends_by_the_request_deadline(serve: Callable[..., Server], tls: tuple,
                                                                expiring: Callable[..., Any]) -> None:
    server = serve(PHASES["headers trickle"][0])
    account = expiring(opener(server, tls[1]))
    sent: list[Any] = []
    error, elapsed = timed(lambda: provider(lambda req, timeout: sent.append(req), token=account.access_token).complete(
        MESSAGES))
    assert isinstance(error, ProviderError) and error.reason == "deadline", error
    assert elapsed < DEADLINE + SLACK and sent == []  # nothing was sent to the Responses API
    assert b"grant_type=refresh_token" in server.requests[0]
    assert account._read("credentials.json")["refresh_token"] == "rt-old"  # a failed refresh changes nothing


def test_waiting_for_another_refresh_ends_by_the_deadline(expiring: Callable[..., Any]) -> None:
    account = expiring(lambda req, timeout: pytest.fail("no request expected"))
    held, release = threading.Event(), threading.Event()

    def other_thread() -> None:  # another worker is refreshing (holds the thread lock)
        with account._exclusive():
            held.set()
            release.wait(10)
    t = threading.Thread(target=other_thread)
    t.start()
    held.wait(5)
    try:
        error, elapsed = timed(lambda: account.access_token(timeout=0.5))
    finally:
        release.set()
        t.join(5)
    assert isinstance(error, chatgpt_account.AccountError) and "in time" in str(error)
    assert elapsed < 0.5 + SLACK

    fd = os.open(os.path.join(account.settings.state_dir, ".lock"), os.O_WRONLY)  # another process holds the file lock
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        error, elapsed = timed(lambda: account.access_token(timeout=0.5))
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    assert isinstance(error, chatgpt_account.AccountError) and elapsed < 0.5 + SLACK
