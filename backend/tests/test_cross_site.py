"""Cross-site request (CSRF) protection for every state-changing route (app.main.CrossSiteRequestMiddleware).
Each rejected request below would succeed without the protection (they're valid requests from a legitimate client)."""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.main import app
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
]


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
                                                            "Send `X-CareerOps-Request: 1` with changes.")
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


def test_reads_need_no_header_and_preflight_grants_nothing(bare: TestClient) -> None:
    assert bare.get("/api/jobs", headers={"Origin": "https://evil.example"}).status_code == 200  # CORS blocks the read
    r = bare.options("/api/jobs", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST",
                                           "Access-Control-Request-Headers": "x-careerops-request, content-type"})
    assert r.status_code >= 400 and not any(h.startswith("access-control-") for h in r.headers)
