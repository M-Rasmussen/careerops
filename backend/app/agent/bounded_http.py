"""HTTPS requests that end by one wall-clock deadline, without threads.

Before every socket operation (connecting to each address, the TLS handshake, every send, every read of the response
headers and body) the socket's timeout becomes the time left, so a server that trickles bytes can't extend a request,
and one that goes silent fails after IDLE_SECONDS. (CPython's TLS handshake/read/write honour a timeout as a total for
the whole call, not per wait.) Name resolution (getaddrinfo) can't be interrupted: it is bounded by the system
resolver's own timeouts and checked against the deadline right after it returns.

`urlopen(req, timeout)` keeps urllib.request.urlopen's calling convention and results (non-2xx raises
urllib.error.HTTPError; the response has status, headers, read, read1), with `timeout` meaning the whole request.
https only, certificate and host name verified, no redirects (a bearer token is never re-sent elsewhere), no proxies,
no retries. Closing a response closes the connection; it never tells the server to stop work it has started."""
import http.client
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

IDLE_SECONDS = 30.0  # the longest one socket operation may wait without progress
USER_AGENT = f"Python-urllib/{urllib.request.__version__}"  # what urllib sent before (a generic client name)


class DeadlineExceeded(TimeoutError):
    """The request's own deadline passed (raised here, before or during a socket operation)."""


class Deadline:
    def __init__(self, seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.seconds, self._clock = seconds, clock
        self.end = clock() + seconds

    def remaining(self) -> float:
        """Seconds left; raises DeadlineExceeded when none are."""
        left = self.end - self._clock()
        if left <= 0:
            raise DeadlineExceeded(f"The {self.seconds:g}s deadline passed")
        return left

    @property
    def expired(self) -> bool:
        return self._clock() >= self.end


class _BoundedSocket(ssl.SSLSocket):
    """A TLS socket whose every operation waits at most until `deadline` (and at most IDLE_SECONDS)."""

    deadline: Deadline  # set right after wrapping, before any I/O

    def _arm(self) -> None:
        self.settimeout(min(self.deadline.remaining(), IDLE_SECONDS))

    def do_handshake(self, *args: Any, **kwargs: Any) -> None:
        self._arm()
        super().do_handshake(*args, **kwargs)

    def recv_into(self, *args: Any, **kwargs: Any) -> int:  # http.client reads through this
        self._arm()
        return super().recv_into(*args, **kwargs)

    def recv(self, *args: Any, **kwargs: Any) -> bytes:
        self._arm()
        return super().recv(*args, **kwargs)

    def send(self, *args: Any, **kwargs: Any) -> int:  # sendall loops over send
        self._arm()
        return super().send(*args, **kwargs)


_default: ssl.SSLContext | None = None


def _context() -> ssl.SSLContext:
    global _default
    if _default is None:
        _default = ssl.create_default_context()  # system CAs, CERT_REQUIRED, host name checked
    return _default


def _connect(host: str, port: int, deadline: Deadline) -> socket.socket:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)  # bounded by the resolver, not the deadline
    error: OSError | None = None
    for family, kind, proto, _, address in infos:
        wait = min(deadline.remaining(), IDLE_SECONDS)
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(wait)
            sock.connect(address)
            return sock
        except OSError as exc:
            sock.close()
            error = exc
    deadline.remaining()
    raise error or OSError(f"{host} has no address")


def open_url(req: urllib.request.Request, deadline: Deadline, *,
             context: ssl.SSLContext | None = None) -> http.client.HTTPResponse:
    url = urllib.parse.urlsplit(req.full_url)
    if url.scheme != "https" or not url.hostname:
        raise ValueError("Only https URLs are allowed")
    ctx = context or _context()
    ctx.sslsocket_class = _BoundedSocket  # SSLContext's documented hook for a custom SSLSocket subclass
    raw = _connect(url.hostname, url.port or 443, deadline)
    try:
        sock: Any = ctx.wrap_socket(raw, server_hostname=url.hostname, do_handshake_on_connect=False)
    except BaseException:
        raw.close()
        raise
    try:
        sock.deadline = deadline
        sock.do_handshake()
        conn = http.client.HTTPSConnection(url.hostname, url.port or 443, context=ctx)
        conn.sock = sock  # already connected: http.client only writes the request and parses the response
        headers = {"User-Agent": USER_AGENT, **dict(req.header_items()), "Connection": "close"}
        conn.request(req.get_method(), req.selector, req.data, headers)
        res = conn.getresponse()
        conn.sock = None
    except BaseException:
        sock.close()
        raise
    sock.close()  # the response holds the only other reference: the connection closes with it
    if not 200 <= res.status < 300:
        raise urllib.error.HTTPError(req.full_url, res.status, res.reason, res.headers, res)  # type: ignore[arg-type]
    return res


def urlopen(req: urllib.request.Request, timeout: float = IDLE_SECONDS, *,
            context: ssl.SSLContext | None = None) -> http.client.HTTPResponse:
    """urllib.request.urlopen's convention, with `timeout` as the deadline for the whole request."""
    return open_url(req, Deadline(timeout), context=context)
