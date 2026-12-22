"""Phase 5: the résumé and cover-letter versions recorded as sent with a submitted application. Synthetic documents and
applications, test database only."""

import uuid
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Application, ApplicationSubmittedDocument
from tests.test_application_document_selection import new_draft, pick
from tests.test_document_library import doc, draft, file, version
from tests.test_document_versions import V2, add
from tests.test_documents_api import DOCX_BYTES, PDF_BYTES, URL, up


def submitted(client: TestClient, app_id: str) -> dict[str, Any]:
    r = client.get(f"/api/applications/{app_id}/documents/submitted")
    assert r.status_code == 200, r.text
    return r.json()


def items(client: TestClient, app_id: str) -> dict[str, tuple[Any, ...]]:
    return {i["kind"]: (i["state"], i["basis"], i["recorded"], i["version"] and i["version"]["id"])
            for i in submitted(client, app_id)["items"]}


def apply(client: TestClient, app_id: str, **documents: str | None) -> Any:
    job_id = client.get(f"/api/applications/{app_id}").json()["job_id"]
    body: dict[str, Any] = {"job_id": job_id, "submission_confirmed": True, "applied_date": "2026-12-01"}
    if documents:
        body["documents"] = documents
    return client.post("/api/applications", json=body)


def confirm(client: TestClient, app_id: str, kind: str, version_id: str | None) -> Any:
    return client.put(f"/api/applications/{app_id}/documents/submitted/{kind}", json={"version_id": version_id})


def test_marking_applied_pins_the_versions_sent(client: TestClient) -> None:
    app_id = new_draft(client)
    resume = up(client, PDF_BYTES, title="Resume").json()
    v1 = resume["latest_version"]["id"]
    r = apply(client, app_id, resume=v1, cover_letter=None)
    assert r.status_code == 201, r.text
    assert items(client, app_id) == {"resume": ("confirmed", None, "at_submission", v1),
                                     "cover_letter": ("confirmed", None, "at_submission", None)}  # none was sent
    # A newer version, a new master: the record never moves.
    add(client, resume["id"], V2)
    client.patch(f"{URL}/{resume['id']}", json={"is_master": True})
    assert items(client, app_id)["resume"] == ("confirmed", None, "at_submission", v1)
    # The version sent can't be deleted, nor its document.
    assert client.delete(f"{URL}/versions/{v1}").status_code == 409
    client.patch(f"{URL}/{resume['id']}", json={"is_master": False})
    r = client.delete(f"{URL}/{resume['id']}")
    assert r.status_code == 409 and "records this document as sent" in r.json()["detail"]
    assert client.get(f"{URL}/versions/{v1}/content").content == PDF_BYTES


def test_unconfirmed_documents_propose_the_latest_available_version(client: TestClient, db_session: Session) -> None:
    app_id = new_draft(client)
    assert items(client, app_id) == {"resume": ("unconfirmed", None, None, None),
                                     "cover_letter": ("unconfirmed", None, None, None)}
    master = up(client, PDF_BYTES, title="Master").json()
    client.patch(f"{URL}/{master['id']}", json={"is_master": True})
    master_v2 = add(client, master["id"], V2).json()["latest_version"]["id"]
    assert items(client, app_id)["resume"] == ("unconfirmed", "master", None, master_v2)
    a = db_session.get(Application, uuid.UUID(app_id))
    own = doc(db_session, "resume", a.id, title="Downloaded résumé")
    own_v = version(db_session, own, file(db_session, b"%PDF-1.4 downloaded"))
    db_session.commit()
    assert items(client, app_id)["resume"] == ("unconfirmed", "application_document", None, str(own_v.id))
    assert pick(client, app_id, "resume", master["latest_version"]["id"]).status_code == 200
    body = submitted(client, app_id)
    assert items(client, app_id)["resume"] == ("unconfirmed", "selected", None, master["latest_version"]["id"])
    assert body["submitted"] is False
    assert [c["version"]["id"] for c in body["choices"]["resume"]] == [str(own_v.id), master_v2,
                                                                       master["latest_version"]["id"]]
    assert body["choices"]["cover_letter"] == []
    # Applied without choosing: still unconfirmed (and still proposed); confirming records it.
    assert apply(client, app_id).status_code == 201
    assert items(client, app_id)["resume"][0] == "unconfirmed"
    status_before = client.get(f"/api/applications/{app_id}").json()
    r = confirm(client, app_id, "resume", str(own_v.id))
    assert r.status_code == 200 and items(client, app_id)["resume"] == ("confirmed", None, "later", str(own_v.id))
    assert confirm(client, app_id, "resume", master_v2).status_code == 200  # a correction
    assert items(client, app_id)["resume"] == ("confirmed", None, "later", master_v2)
    assert client.get(f"/api/applications/{app_id}").json() == status_before  # status, dates, notes unchanged


def test_refusals(client: TestClient, db_session: Session) -> None:
    mine, theirs = draft(db_session), draft(db_session, "Other Co")
    foreign = doc(db_session, "resume", theirs.id, title="Theirs")
    foreign_v = version(db_session, foreign, file(db_session, b"%PDF-1.4 theirs"))
    db_session.commit()
    a = str(mine.id)
    letter = up(client, DOCX_BYTES, kind="cover_letter", title="Letter").json()["latest_version"]["id"]
    assert confirm(client, a, "resume", letter).status_code == 409  # not submitted yet: Mark as applied records it
    r = apply(client, a, resume=str(foreign_v.id))
    assert r.status_code == 409 and "another application" in r.json()["detail"]
    assert client.get(f"/api/applications/{a}").json()["status"] == "preparing"  # nothing submitted
    assert apply(client, a, resume=letter).status_code == 422  # a cover letter isn't a résumé
    assert apply(client, a, resume="00000000-0000-0000-0000-000000000000").status_code == 422
    assert client.get(f"/api/applications/{a}").json()["status"] == "preparing"
    assert apply(client, a).status_code == 201
    assert confirm(client, a, "resume", str(foreign_v.id)).status_code == 409
    assert confirm(client, a, "resume", letter).status_code == 422
    assert confirm(client, a, "portfolio", None).status_code == 422
    assert client.get("/api/applications/00000000-0000-0000-0000-000000000000/documents/submitted").status_code == 404
    assert db_session.scalars(select(ApplicationSubmittedDocument)).all() == []


def test_marking_applied_without_documents_works_as_before(client: TestClient) -> None:
    job = client.post("/api/jobs", json={"company": "Example Co", "title": "Engineer"}).json()
    r = client.post("/api/applications", json={"job_id": job["id"], "submission_confirmed": True, "applied_date": "2026-12-01"})
    assert r.status_code == 201
    assert items(client, r.json()["id"]) == {"resume": ("unconfirmed", None, None, None),
                                             "cover_letter": ("unconfirmed", None, None, None)}
