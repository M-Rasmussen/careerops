"""Cross-site protection for every route, reads included (app.main.CrossSiteRequestMiddleware).
Each rejected request below would succeed without the protection (they're valid requests from a legitimate client)."""

import asyncio
import os
import subprocess
import sys
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.types import Message

from app.main import PUBLIC_PATHS, CrossSiteRequestMiddleware, app
from app.models import DiscoveredJob, DiscoveryRun
from tests.test_applicant_info import new_draft
from tests.test_discovery_ux import lead

HEADER = {"X-CareerOps-Request": "1"}
# What a hostile page's <form method=post> or no-cors fetch sends: no custom header, its own Origin, cross-site.
FORM = {"Content-Type": "application/x-www-form-urlencoded", "Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"}
REFUSED = [
    {},  # header missing
    {"X-CareerOps-Request": "0"},
    {"X-CareerOps-Request": "true"},
    HEADER | {"Origin": "https://evil.example"},
    HEADER | {"Origin": "null"},  # sandboxed iframes, file:// pages, some redirects
    HEADER | {"Origin": "localhost"},  # malformed
    HEADER | {"Origin": "http://localhost@evil.example"},
    HEADER | {"Origin": "http://localhost:3000"},  # another app on this machine: same-site, not same-origin
    HEADER | {"Sec-Fetch-Site": "cross-site"},
    HEADER | {"Sec-Fetch-Site": "same-site"},
    {"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate"},  # an address opened in the browser
    {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "navigate"},  # a link on a CareerOps page
    HEADER | {"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "cors"},  # an extension's background request
    HEADER | {"Host": "localhost:5173", "Sec-Fetch-Site": "none"},  # the same through the frontend's proxy
    HEADER | {"Sec-Fetch-Site": "same-origin", "Origin": "chrome-extension://abcdefghijklmnop"},
]
DETAILS = ({"detail": "Missing or invalid X-CareerOps-Request header. Send `X-CareerOps-Request: 1` with every request."},
           {"detail": "Cross-site requests are not allowed."})
PAGE = HEADER | {"Host": "localhost:5173", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors"}  # the app's own fetch


@pytest.fixture
def bare(client: TestClient) -> Iterator[TestClient]:
    """Same app and test database as `client`, without its default X-CareerOps-Request header."""
    yield TestClient(app, base_url="http://localhost")


def test_a_cross_site_form_cannot_save_a_job_or_start_discovery(bare: TestClient, client: TestClient, db_session: Session) -> None:
    job = lead(db_session)
    runs = db_session.scalar(select(func.count()).select_from(DiscoveryRun))
    for path in (f"/api/discovery/jobs/{job.id}/save", "/api/discovery/runs"):
        r = bare.post(path, content="x=1", headers=FORM)
        assert (r.status_code, r.json()["detail"]) == (403, "Missing or invalid X-CareerOps-Request header. "
                                                            "Send `X-CareerOps-Request: 1` with every request.")
    db_session.expire_all()
    assert db_session.get(DiscoveredJob, job.id).review_status == "new"
    assert db_session.scalar(select(func.count()).select_from(DiscoveryRun)) == runs
    assert client.post(f"/api/discovery/jobs/{job.id}/save").status_code == 200  # the app itself still can


def test_refused_requests_change_nothing(bare: TestClient, client: TestClient) -> None:
    app_id = new_draft(client)
    before = lambda: [client.get(p).json() for p in (  # noqa: E731
        "/api/applicant-profile", f"/api/applications/{app_id}/applicant-info", "/api/applications", "/api/jobs")]
    state = before()
    attempts: list[tuple[str, str, Any]] = [
        ("PATCH", "/api/applicant-profile", {"first_name": "Mallory"}),
        ("PATCH", f"/api/applications/{app_id}/applicant-info", {"version": 1, "profile": {"city": "Elsewhere"}}),
        ("DELETE", f"/api/applications/{app_id}", None),
        ("POST", "/api/jobs", {"company": "Evil Co", "title": "Planted"}),
    ]
    for headers in REFUSED:
        for method, path, body in attempts:
            r = bare.request(method, path, json=body, headers=headers)
            assert r.status_code == 403, (headers, method, path)
    assert before() == state
    # The same requests with only the header (a local script) or from the CareerOps page through the proxy succeed.
    assert bare.request(*attempts[0][:2], json=attempts[0][2], headers=HEADER).status_code == 200
    proxied = HEADER | {"Host": "localhost:5173", "Origin": "http://localhost:5173", "Sec-Fetch-Site": "same-origin"}
    assert bare.request(*attempts[1][:2], json=attempts[1][2], headers=proxied).status_code == 200
    assert bare.delete(f"/api/applications/{app_id}", headers=HEADER).status_code == 204


def refused(r: Any) -> bool:
    """Refused with one of the two fixed texts and nothing else: no data, no hint whether the thing exists, no CORS."""
    return (r.status_code == 403 and r.json() in DETAILS and set(r.headers) == {"content-length", "content-type"})


def test_every_registered_route_is_refused(bare: TestClient) -> None:
    """Whatever the app has registered, so a new route is covered here without anyone thinking of it."""
    routes = [(method.upper(), path.replace("{", "").replace("}", "")) for path, methods in app.openapi()["paths"].items()
              for method in methods if (method, path) != ("get", "/health")]
    assert len(routes) > 150 and sum(m == "GET" for m, _ in routes) > 50
    for method, path in routes:
        for headers in REFUSED:
            assert refused(bare.request(method, path, headers=headers)), (method, path, headers)


def test_a_new_route_is_protected_wherever_it_is(bare: TestClient) -> None:
    new = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    new.add_middleware(CrossSiteRequestMiddleware)
    for path in ("/api/new", "/ext/new", "/health/details", "/docs/private"):
        new.add_api_route(path, lambda: "SECRET", methods=["GET", "POST"])
    client = TestClient(new, base_url="http://localhost")
    for path in ("/api/new", "/ext/new", "/health/details", "/docs/private"):
        assert refused(client.get(path)) and refused(client.post(path)) and client.get(path, headers=PAGE).json() == "SECRET"
    # unknown addresses, and other spellings of the public ones, are refused before routing
    for path in ("/", "/nothing", "/health/", "//health", "/HEALTH", "/health%2F..%2Fapi/jobs", "/docs/../api/jobs", "/openapi.json/"):
        assert refused(bare.get(path)), path


def test_the_public_exceptions(bare: TestClient, client: TestClient) -> None:
    assert PUBLIC_PATHS == {"/health", "/auth/callback", "/auth/google/callback"}  # a new one is a security decision
    client.patch("/api/applicant-profile", json={"first_name": "Fictional-Secret"})
    client.post("/api/jobs", json={"company": "Fictional-Secret Co", "title": "Engineer"})
    for path in PUBLIC_PATHS:
        for method in ("POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"):
            assert bare.request(method, path).status_code == 403, (method, path)
        r = bare.get(path, headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}, follow_redirects=False)
        assert r.status_code == (400 if "/auth/" in path else 200), path  # a callback without a sign-in's state does nothing
        assert "Fictional-Secret" not in r.text and "access-control-allow-origin" not in r.headers
    assert bare.get("/health").json() == {"status": "ok", "database": "ok"}


DOCS = ("/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json")


def test_the_api_pages_are_off_by_default(bare: TestClient, client: TestClient) -> None:
    for path in DOCS:
        assert refused(bare.get(path)) and client.get(path).status_code == 404, path  # not even there for the app itself
    assert app.openapi()["paths"]  # the description can still be printed locally (docs/development/api.md)


def test_a_developer_can_turn_the_api_pages_on() -> None:
    """In a process of its own, as the setting is read at startup. Nothing else opens with them."""
    code = ("from fastapi.testclient import TestClient; from app.main import app, PUBLIC_PATHS; "
            "c = TestClient(app, base_url='http://localhost'); "
            f"print([c.get(p).status_code for p in {DOCS!r}], c.get('/api/jobs').status_code, c.post('/docs').status_code, len(PUBLIC_PATHS))")
    for value, expected in (("true", "[200, 200, 200, 200] 403 403 7"), ("", "[403, 403, 403, 403] 403 403 3"), ("0", "[403, 403, 403, 403] 403 403 3")):
        done = subprocess.run([sys.executable, "-B", "-c", code], env=os.environ | {"API_DOCS_ENABLED": value}, capture_output=True, text=True, timeout=60)
        assert done.stdout.strip() == expected, done.stderr[-500:]


def test_refused_reads_reveal_nothing(bare: TestClient, client: TestClient) -> None:
    client.patch("/api/applicant-profile", json={"first_name": "Fictional-Secret"})
    job = client.post("/api/jobs", json={"company": "Fictional-Secret Co", "title": "Engineer"}).json()
    client.post("/api/applications", json={"job_id": job["id"], "submission_confirmed": True, "applied_date": "2026-01-05"})
    paths = ["/api/applicant-profile", "/api/jobs", f"/api/jobs/{job['id']}", "/api/applications",
             "/api/applications/export.xlsx", "/api/documents", "/api/gmail/conversations", "/api/ai/chatgpt"]
    for path in paths:
        served = client.get(path, headers=PAGE)
        assert served.status_code == 200, path
        for headers in REFUSED:
            assert refused(bare.get(path, headers=headers)), (path, headers)
        assert bare.head(path).status_code == 403
    assert "Fictional-Secret" in client.get("/api/applicant-profile", headers=PAGE).text  # there was something to reveal


def test_the_app_and_local_tools_can_read(bare: TestClient, client: TestClient) -> None:
    client.post("/api/jobs", json={"company": "Example Co", "title": "Engineer"})
    for headers in (HEADER, PAGE, PAGE | {"Host": "127.0.0.1:5173"}, HEADER | {"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:8000"}):
        assert [j["company"] for j in bare.get("/api/jobs", headers=headers).json()] == ["Example Co"]


def test_no_preflight_is_approved(bare: TestClient) -> None:
    for method in ("GET", "POST"):
        r = bare.options("/api/jobs", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": method,
                                               "Access-Control-Request-Headers": "x-careerops-request, content-type"})
        assert refused(r)


def test_websockets_are_refused() -> None:
    sent: list[Message] = []

    async def reached(*_: Any) -> None:
        raise AssertionError("reached the app")

    async def send(message: Message) -> None:
        sent.append(message)

    asyncio.run(CrossSiteRequestMiddleware(reached)({"type": "websocket", "path": "/health", "headers": []}, reached, send))
    assert sent == [{"type": "websocket.close", "code": 1008}]
