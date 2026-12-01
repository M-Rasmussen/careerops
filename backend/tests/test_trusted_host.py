"""Every route refuses Host headers other than localhost / 127.0.0.1 (DNS-rebinding protection, app.main)."""

import asyncio

import pytest
from fastapi.testclient import TestClient
from starlette.types import Message, Scope

from app.main import TrustedHostMiddleware

ROUTES = ["/health", "/api/applicant-profile", "/api/applications", "/api/jobs", "/api/documents",
          "/api/discovery/jobs/summary", "/api/companies", "/api/no-such-route"]
UNTRUSTED = [
    "evil.example", "evil.example:8001", "localhost.evil.example", "127.0.0.1.nip.io", "api", "api:8000",
    "0.0.0.0:8000", "localhost.", "[::1]:8000", "",
    # malformed: Starlette's own TrustedHostMiddleware would accept the first three (it only reads up to the first ':')
    "localhost:8000@evil.example", "localhost:evil", "127.0.0.1:8000, evil.example", "localhost:123456",
    "localhost/evil", "local host", "localhost\t",
]


@pytest.mark.parametrize("host", ["localhost", "localhost:8000", "127.0.0.1", "127.0.0.1:8000", "LOCALHOST:8001",
                                  "localhost:5173", "127.0.0.1:5173"])
def test_local_hosts_are_served(client: TestClient, host: str) -> None:
    assert client.get("/health", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("host", UNTRUSTED)
def test_untrusted_and_malformed_hosts_are_refused_on_every_route(client: TestClient, route: str, host: str) -> None:
    r = client.get(route, headers={"Host": host})
    assert (r.status_code, r.json()) == (400, {"detail": "Invalid host header"})


def test_a_rebinding_page_cannot_change_data(client: TestClient) -> None:
    before = client.get("/api/applicant-profile").json()
    evil = {"Host": "evil.example:8001", "Origin": "http://evil.example:8001"}
    assert client.patch("/api/applicant-profile", json={"first_name": "Mallory"}, headers=evil).status_code == 400
    assert client.post("/api/jobs", json={"company": "Evil", "title": "X"}, headers=evil).status_code == 400
    assert client.get("/api/applicant-profile").json() == before and client.get("/api/jobs").json() == []


def test_proxy_healthcheck_and_existing_behaviour(client: TestClient) -> None:
    # Vite proxy (changeOrigin: false) forwards the browser's Host and Origin unchanged.
    proxied = {"Host": "localhost:5173", "Origin": "http://localhost:5173", "Sec-Fetch-Site": "same-origin"}
    created = client.post("/api/jobs", json={"company": "Example Co", "title": "Engineer"}, headers=proxied)
    assert created.status_code == 201
    assert client.get("/api/jobs", headers={"Host": "127.0.0.1:8000"}).json() == [created.json()]  # healthcheck's Host
    assert client.get("/api/jobs/00000000-0000-0000-0000-000000000000").status_code == 404  # errors unchanged


def _call(scope_headers: list[tuple[bytes, bytes]], kind: str = "http") -> list[Message]:
    reached: list[bool] = []
    sent: list[Message] = []

    async def inner(scope: Scope, receive: object, send: object) -> None:
        reached.append(True)

    async def receive() -> Message:
        return {"type": "http.request", "body": b""}

    async def send(message: Message) -> None:
        sent.append(message)

    asyncio.run(TrustedHostMiddleware(inner)({"type": kind, "headers": scope_headers}, receive, send))
    return [{"type": "reached"}] if reached else sent


def test_missing_or_duplicate_host_headers_are_refused() -> None:
    assert _call([(b"host", b"localhost")]) == [{"type": "reached"}]
    assert _call([])[0]["status"] == 400
    assert _call([(b"host", b"localhost"), (b"host", b"evil.example")])[0]["status"] == 400
    assert _call([(b"host", b"evil.example")], "websocket") == [{"type": "websocket.close", "code": 1008}]
    assert _call([], "lifespan") == [{"type": "reached"}]
